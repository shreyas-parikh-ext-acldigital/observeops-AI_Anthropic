from __future__ import annotations
import asyncio, re
from datetime import datetime, timezone
from app.integrations.base import Integration, ToolSpec, extract_ids, fmt_ts, fmt_dur
from app.models import Evidence, IntegrationError, TimeRange, ToolResult
from app.security import mask

_BAD = re.compile(r"error|exception|fatal|panic|traceback|timeout|refused|oom", re.I)


class Kubernetes(Integration):
    """Read-only: list pods / events / logs. Only list_* and read_* client calls are used."""
    name = "kubernetes"
    def configured(self): return bool(self.s.k8s_enabled)
    def _api(self):
        if not hasattr(self, "_v1"):
            if self.transport: self._v1 = self.transport; return self._v1
            try:
                from kubernetes import client, config
            except ImportError as e: raise IntegrationError("kubernetes package is not installed") from e
            try: config.load_incluster_config()
            except Exception: config.load_kube_config()
            self._v1 = client.CoreV1Api()
        return self._v1
    def _ns_ok(self, ns):
        allow = [x.strip() for x in self.s.k8s_namespaces.split(",") if x.strip()]
        if ns and allow and ns not in allow: raise IntegrationError(f"Namespace {ns!r} is not allow-listed")
        if not ns and allow: raise IntegrationError("A namespace is required (allow-list is configured)")
    async def _ping(self):
        await asyncio.to_thread(self._api().get_api_resources); return "cluster API reachable"
    def specs(self):
        return [ToolSpec("pods", "Pod health: phase, restarts, waiting/terminated reasons", {"namespace": "namespace (optional)", "unhealthy_only": "bool", "limit": "max rows"}, self.pods),
                ToolSpec("events", "Warning events in a window", {"namespace": "namespace (optional)", "window": "time range", "limit": "max rows"}, self.events),
                ToolSpec("pod_logs", "Tail of a pod's logs (credential-masked)", {"namespace": "namespace", "pod": "pod name", "tail": "lines (<=500)", "container": "optional"}, self.pod_logs)]

    async def pods(self, namespace: str | None = None, unhealthy_only: bool = False, limit: int = 200) -> ToolResult:
        self._ns_ok(namespace); v1 = self._api()
        items = (await asyncio.to_thread(v1.list_namespaced_pod, namespace) if namespace else await asyncio.to_thread(v1.list_pod_for_all_namespaces)).items
        now, rows, ev = datetime.now(timezone.utc), [], []
        for p in items:
            cs = p.status.container_statuses or []
            restarts = sum(c.restart_count for c in cs); ready = f"{sum(1 for c in cs if c.ready)}/{len(cs)}"
            reason, at = "", None
            for c in cs:
                if c.state and c.state.waiting and c.state.waiting.reason: reason = c.state.waiting.reason
                lt = c.last_state.terminated if c.last_state else None
                if lt and not reason: reason, at = f"last exit: {lt.reason}", lt.finished_at
            bad = p.status.phase not in ("Running", "Succeeded") or reason or (cs and not all(c.ready for c in cs) and p.status.phase == "Running")
            if unhealthy_only and not bad: continue
            age = (now - p.metadata.creation_timestamp).total_seconds()
            rows.append({"Namespace": p.metadata.namespace, "Pod": p.metadata.name, "Phase": p.status.phase, "Ready": ready, "Restarts": restarts, "Reason": reason or "-", "Age": fmt_dur(age)})
            if bad: ev.append(Evidence("kubernetes", "event", f"Pod {p.metadata.namespace}/{p.metadata.name}: {p.status.phase} {reason}", at, p.metadata.name, "error"))
        return ToolResult("kubernetes.pods", ["Namespace", "Pod", "Phase", "Ready", "Restarts", "Reason", "Age"], rows[:limit], f"{len(rows)} pod(s)", ev[:limit])

    async def events(self, window: TimeRange, namespace: str | None = None, limit: int = 200) -> ToolResult:
        self._ns_ok(namespace); v1 = self._api()
        items = (await asyncio.to_thread(v1.list_namespaced_event, namespace) if namespace else await asyncio.to_thread(v1.list_event_for_all_namespaces)).items
        rows, ev = [], []
        for e in items:
            t = e.last_timestamp or e.event_time or e.metadata.creation_timestamp
            if e.type != "Warning" or not t or not (window.start <= t.astimezone(timezone.utc) <= window.end): continue
            obj = f"{e.involved_object.kind}/{e.involved_object.name}"
            rows.append({"Time": fmt_ts(t, self.s.tz), "Namespace": e.metadata.namespace, "Object": obj, "Reason": e.reason, "Message": mask(e.message or "")[:250], "Count": e.count or 1})
            ev.append(Evidence("kubernetes", "event", f"{obj} {e.reason}: {mask(e.message or '')[:300]}", t, e.involved_object.name, "error"))
        rows.sort(key=lambda r: r["Time"], reverse=True)
        return ToolResult("kubernetes.events", ["Time", "Namespace", "Object", "Reason", "Message", "Count"], rows[:limit], f"{len(rows)} warning event(s) in {window.label}", ev[:limit])

    async def pod_logs(self, namespace: str, pod: str, tail: int = 100, container: str | None = None) -> ToolResult:
        self._ns_ok(namespace)
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", pod): raise IntegrationError("Invalid pod name")
        kw = {"tail_lines": min(int(tail), 500), "timestamps": True}
        if container: kw["container"] = container
        text = await asyncio.to_thread(self._api().read_namespaced_pod_log, pod, namespace, **kw)
        rows, ev = [], []
        for ln in text.splitlines():
            ts_s, _, msg = ln.partition(" "); msg = mask(msg)
            try: ts = datetime.fromisoformat(ts_s.replace("Z", "+00:00"))
            except ValueError: ts, msg = None, mask(ln)
            rows.append({"Time": fmt_ts(ts, self.s.tz), "Message": msg[:300]})
            if _BAD.search(msg): ev.append(Evidence("kubernetes", "log", msg[:500], ts, pod, "error", extract_ids(msg)))
        return ToolResult("kubernetes.pod_logs", ["Time", "Message"], rows, f"last {len(rows)} line(s) of {namespace}/{pod}; {len(ev)} error-like", ev)
