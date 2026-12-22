"""Cross-source correlation. Pure functions over Evidence; never calls an LLM and never asserts causation.
Everything it reports is an observed co-occurrence, shared identifier, repeated pattern, or ordering."""
from __future__ import annotations
import dataclasses, re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from app.models import Evidence


class EvidenceStore:
    """Assigns stable IDs (E1, E2…). Copies evidence so cached tool results are never mutated."""
    def __init__(self): self.items: list[Evidence] = []; self.by_id: dict[str, Evidence] = {}; self._init()
    def _init(self):
        self._seen: dict[tuple, Evidence] = {}; self.duplicates = 0
    def add(self, evs: list[Evidence], tool: str | None = None) -> list[Evidence]:
        """Adds evidence, de-duplicating identical observations (same source/kind/service/message/timestamp) that overlapping tool calls return twice."""
        out = []
        for e in evs:
            key = (e.source, e.kind, e.service or "", e.ts.isoformat() if e.ts else "", " ".join(e.message.lower().split())[:300])
            if key in self._seen:
                dup = self._seen[key]; dup.data["duplicates"] = dup.data.get("duplicates", 0) + 1; self.duplicates += 1; out.append(dup); continue
            e = dataclasses.replace(e, id=f"E{len(self.items) + 1}", raw_reference=e.raw_reference or (f"{tool}#{len(self.items) + 1}" if tool else None))
            self.items.append(e); self.by_id[e.id] = e; self._seen[key] = e; out.append(e)
        return out


@dataclass
class Finding:
    text: str
    evidence_ids: list[str]
    basis: str            # observed | temporal | identifier | dependency | pattern


@dataclass
class Cluster:
    start: datetime
    end: datetime
    evidence_ids: list[str]
    sources: list[str]
    services: list[str]


@dataclass
class CorrelationReport:
    timeline: list[Evidence] = field(default_factory=list)
    clusters: list[Cluster] = field(default_factory=list)
    id_links: list[dict] = field(default_factory=list)
    patterns: list[dict] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)

    def has_cross_source_signal(self) -> bool:
        return bool(self.clusters or self.id_links or self.dependencies)


_SIG = [(re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"), (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
        (re.compile(r"\b[0-9a-f]{12,}\b", re.I), "<hex>"), (re.compile(r"\b\d+(?:\.\d+)?\b"), "<n>"), (re.compile(r"\s+"), " ")]


def signature(msg: str) -> str:
    s = msg.lower()
    for rx, rep in _SIG: s = rx.sub(rep, s)
    return s.strip()[:140]


def _svc_of(e: Evidence, names: list[str]) -> str | None:
    if e.service:
        for n in names:
            if n.lower() == e.service.lower() or n.lower() in e.service.lower(): return n
        return e.service
    low = e.message.lower()
    return next((n for n in names if n.lower() in low), None)


def correlate(evidence: list[Evidence], service_map: dict[str, list[str]] | None = None, window_s: int = 300) -> CorrelationReport:
    rep = CorrelationReport()
    timed = sorted((e for e in evidence if e.ts), key=lambda e: e.ts)
    rep.timeline = timed
    errs = [e for e in timed if e.is_error_like() and e.kind not in ("ticket", "message", "doc")]

    # 1) temporal clusters across sources
    cur: list[Evidence] = []
    def flush():
        if len({e.source for e in cur}) >= 2:
            rep.clusters.append(Cluster(cur[0].ts, cur[-1].ts, [e.id for e in cur], sorted({e.source for e in cur}), sorted({e.service for e in cur if e.service})))
    for e in errs:
        if cur and (e.ts - cur[-1].ts).total_seconds() > window_s: flush(); cur = []
        cur.append(e)
    if cur: flush()
    for c in rep.clusters:
        first = next(e for e in errs if e.id == c.evidence_ids[0])
        rep.findings.append(Finding(f"{len(c.evidence_ids)} error-like signals from {', '.join(c.sources)} occurred within {window_s // 60} min of each other "
                                    f"({c.start:%H:%M:%S}–{c.end:%H:%M:%S} UTC). Earliest: {first.source} — “{first.message[:90]}”. Co-occurrence only; this does not by itself establish cause.",
                            c.evidence_ids[:12], "temporal"))

    # 2) shared identifiers
    groups: dict[tuple[str, str], list[Evidence]] = defaultdict(list)
    for e in evidence:
        for k, v in e.ids.items(): groups[(k, v)].append(e)
    for (k, v), es in groups.items():
        if len({e.source for e in es}) >= 2:
            rep.id_links.append({"kind": k, "value": v, "sources": sorted({e.source for e in es}), "evidence_ids": [e.id for e in es]})
            rep.findings.append(Finding(f"{k} {v} appears in {', '.join(sorted({e.source for e in es}))}: the same request/trace is visible in multiple systems.", [e.id for e in es][:12], "identifier"))

    # 3) repeated error signatures
    sigs: dict[str, list[Evidence]] = defaultdict(list)
    for e in errs:
        if e.kind in ("log", "alert", "event"): sigs[signature(e.message)].append(e)
    for sg, es in sorted(sigs.items(), key=lambda x: -len(x[1]))[:10]:
        if len(es) >= 2:
            rep.patterns.append({"signature": sg, "count": len(es), "sources": sorted({e.source for e in es}), "first": es[0].ts, "last": es[-1].ts, "evidence_ids": [e.id for e in es][:8]})
    for p in rep.patterns[:3]:
        rep.findings.append(Finding(f"Error pattern repeated {p['count']}× ({', '.join(p['sources'])}): “{p['signature'][:100]}”.", p["evidence_ids"], "pattern"))

    # 4) service dependency ordering
    smap = service_map or {}
    names = sorted({s for u, ds in smap.items() for s in [u, *ds]})
    first_err: dict[str, Evidence] = {}
    for e in errs:
        s = _svc_of(e, names)
        if s and s not in first_err: first_err[s] = e
    for up, downs in smap.items():
        for dn in downs:
            if up in first_err and dn in first_err:
                u, d = first_err[up], first_err[dn]; lag = (d.ts - u.ts).total_seconds()
                note = (f"{dn} (downstream) first showed errors {abs(lag):.0f}s {'after' if lag >= 0 else 'before'} {up} (upstream)."
                        + ("" if lag >= 0 else " Downstream erroring first does not fit an upstream-originated failure."))
                rep.dependencies.append({"upstream": up, "downstream": dn, "lag_s": lag, "evidence_ids": [u.id, d.id], "note": note})
                rep.findings.append(Finding(note + " Ordering observed from timestamps; not proof of causation.", [u.id, d.id], "dependency"))
    rep.conflicts = find_conflicts(evidence, rep)
    for c in rep.conflicts: rep.findings.append(Finding("CONFLICT: " + c["text"], c["evidence_ids"], "conflict"))
    return rep


_RESOLVED = {"done", "closed", "resolved", "fixed", "complete", "completed"}


def find_conflicts(evidence: list[Evidence], rep: CorrelationReport) -> list[dict]:
    out = []
    for a in evidence:
        if a.kind == "alert" and a.data.get("recovered_at") and a.service:
            rt = datetime.fromisoformat(a.data["recovered_at"])
            late = [e for e in evidence if e.ts and e.service == a.service and e.kind in ("log", "metric_anomaly") and e.is_error_like() and (e.ts - rt).total_seconds() > 60]
            if late: out.append({"kind": "errors_after_recovery", "text": f"alert {a.id} recovered at {rt:%H:%M:%S} UTC but {a.service} still logged errors afterwards ({late[0].id}); the recovery may be premature.", "evidence_ids": [a.id, late[0].id]})
    for t in (e for e in evidence if e.kind == "ticket" and str(e.data.get("status", "")).lower() in _RESOLVED):
        live = [a for a in evidence if a.kind == "alert" and (a.data.get("recovered") is False or a.data.get("condition") == "Fired")]
        if live: out.append({"kind": "ticket_closed_alert_open", "text": f"ticket {t.data.get('key', t.id)} is {t.data.get('status')} but alert {live[0].id} shows no recovery.", "evidence_ids": [t.id, live[0].id]})
    for d in rep.dependencies:
        if d["lag_s"] < 0: out.append({"kind": "dependency_order", "text": d["note"], "evidence_ids": d["evidence_ids"]})
    return out


def evidence_sufficiency(rep: CorrelationReport, n_sources_with_data: int) -> tuple[bool, str]:
    """Gate for RCA: a root cause may be *proposed* only when independent sources agree. It is never asserted as confirmed."""
    if n_sources_with_data < 2: return False, "evidence comes from fewer than 2 independent sources"
    if not rep.has_cross_source_signal(): return False, "no cross-source correlation (shared IDs, clustered timing, or dependency ordering) was found"
    return True, "cross-source correlation present"
