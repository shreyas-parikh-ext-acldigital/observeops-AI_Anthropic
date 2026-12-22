from __future__ import annotations
import json
from datetime import datetime, timedelta, timezone
import httpx
from app.config import Settings
from app.integrations.base import Integration, ToolSpec
from app.models import Evidence, ToolResult, TimeRange


def mk_settings(tmp_path, **kw) -> Settings:
    base = dict(tz="UTC", data_dir=str(tmp_path), auth_disabled=True, http_retries=1, cache_ttl=60)
    base.update(kw)
    return Settings(_env_file=None, **base)


def window(hours_ago_start=26, hours_ago_end=2) -> TimeRange:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    return TimeRange(now - timedelta(hours=hours_ago_start), now - timedelta(hours=hours_ago_end), "test window")


class Fake(Integration):
    """Integration whose tools are plain callables returning ToolResult; records calls."""
    def __init__(self, name, tools: dict, settings=None):
        self.name, self._tools, self.calls = name, tools, []
        self.s = settings or mk_settings("/tmp/observeops-fake")
    def configured(self): return True
    async def _ping(self): return "fake ok"
    def specs(self):
        return [ToolSpec(t, "fake", {"window": "w", "key": "k", "service": "s", "priority": "p", "query": "q", "limit": "l", "text": "t", "state": "s", "namespace": "n", "metric": "m",
                                     "status": "s", "open_only": "o", "unhealthy_only": "u", "top": "t", "database": "d", "collection": "c", "jql": "j", "name": "n", "cql": "c", "page_id": "p", "resource_id": "r", "severity": "s", "aggregation": "a", "interval": "i"}, self._wrap(t, fn)) for t, fn in self._tools.items()]
    def _wrap(self, t, fn):
        async def run(**kw):
            self.calls.append((t, kw)); return fn(**kw) if callable(fn) else fn
        return run


def transport(routes: dict):
    """routes: {path_prefix: json | callable(request)->httpx.Response|json}. Records requests in .seen"""
    seen = []
    def handler(req: httpx.Request):
        seen.append(req)
        for prefix, v in routes.items():
            if req.url.path.startswith(prefix):
                out = v(req) if callable(v) else v
                return out if isinstance(out, httpx.Response) else httpx.Response(200, json=out)
        return httpx.Response(404, json={"error": f"no route {req.url.path}"})
    t = httpx.MockTransport(handler); t.seen = seen
    return t


class StubLLM:
    """Router double. reply: dict/str/callable(prompt)->str. `models`: optional list of model names to rotate through when exclude= is used."""
    mode = "hybrid"
    def __init__(self, reply=None, available=True, models=("stub-model",), by_model=None):
        self.reply, self.available, self.prompts, self.models, self.calls, self.by_model = reply, available, [], list(models), [], by_model
        from app.llm.routing import Mode; self.mode = Mode.HYBRID
    def any_available(self, task=None): return self.available
    def token_budget(self, task, sources=()): return 6000
    def record_quality(self, provider, model, ok): self.calls.append(("quality", model, ok))
    async def generate_task(self, task, system, prompt, *, sources=(), json_mode=True, temperature=0.1, exclude=(), degrade="best"):
        from app.llm.router import LLMResult, LLMUnavailable
        left = [m for m in self.models if ("stub", m) not in exclude]
        if not self.available or not left: raise LLMUnavailable("stub unavailable", [{"model": "stub", "event": "failed", "detail": "unavailable"}])
        self.prompts.append(prompt); self.calls.append((task.value, left[0], tuple(sorted(sources))))
        rep = self.by_model[left[0]] if self.by_model else self.reply
        text = rep(prompt) if callable(rep) else json.dumps(rep)
        return LLMResult(text, left[0], "stub", 1.0, route=[{"model": f"stub:{left[0]}", "event": "ok", "detail": ""}], task=task.value, mode="hybrid")
    async def generate(self, system, prompt, **kw):
        from app.llm.routing import Task
        return await self.generate_task(Task.INVESTIGATE, system, prompt)
    async def verify(self): return {}
    def health(self): return {"mode": "hybrid", "usable": ["stub:stub-model"], "models": {}, "providers": {}, "recent_events": []}
    async def aclose(self): ...


class Boom:
    """Raises if touched — proves the fast path bypasses LLM / RAG."""
    mode = "hybrid"
    def any_available(self, task=None): return True
    async def generate_task(self, *a, **k): raise AssertionError("LLM must not be called on the fast path")
    async def generate(self, *a, **k): raise AssertionError("LLM must not be called on the fast path")
    async def search(self, *a, **k): raise AssertionError("RAG must not be called on the fast path")
    async def add(self, *a, **k): raise AssertionError("RAG must not be written on the fast path")
