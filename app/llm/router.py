from __future__ import annotations
import asyncio, hashlib, json, re, time
from collections import deque
from dataclasses import dataclass, field
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
from pathlib import Path
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
from pathlib import Path
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
import httpx
from app.llm.routing import Mode, ModelInfo, ModelStats, PROFILES, Task, build_catalog, rank
from app.security import mask, redact_for_cloud


class LLMUnavailable(Exception):
    def __init__(self, msg, route=None, context_exceeded=False):
        super().__init__(msg); self.route, self.context_exceeded = route or [], context_exceeded


class AuthError(Exception): ...
class ModelUnavailable(Exception): ...
class ContextExceeded(Exception): ...
class Transient(Exception): ...
class QuotaError(Exception):
    def __init__(self, msg, retry_after=None): super().__init__(msg); self.retry_after = retry_after
class RateLimit(Exception):
    def __init__(self, msg, retry_after=None): super().__init__(msg); self.retry_after = retry_after


@dataclass
class LLMResult:
    text: str; model: str; provider: str; latency_ms: float
    attempts: list[str] = field(default_factory=list)
    route: list[dict] = field(default_factory=list)          # every fallback/skip event in this call
    degraded: bool = False; task: str = ""; mode: str = ""; notes: list[str] = field(default_factory=list)


@dataclass
class ModelState:
    available: bool | None = None      # None = not verified yet
    reason: str = ""
    fails: int = 0
    down_until: float = 0.0            # circuit breaker
    quota_until: float = 0.0


@dataclass
class ProviderState:
    fails: int = 0
    down_until: float = 0.0
    quota_until: float = 0.0
    auth_failed_fp: str | None = None  # credential fingerprint that failed; provider stays blocked until it changes
    quota_models: set = field(default_factory=set)


def extract_json(text: str):
    """Pull the first JSON object out of model output (handles ```json fences and chatter)."""
    t = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try: return json.loads(t)
    except json.JSONDecodeError: pass
    start = t.find("{")
    while start != -1:
        depth = 0; in_s = esc = False
        for i in range(start, len(t)):
            c = t[i]
            if in_s:
                if esc: esc = False
                elif c == "\\": esc = True
                elif c == '"': in_s = False
                continue
            if c == '"': in_s = True
            elif c == "{": depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try: return json.loads(t[start:i + 1])
                    except json.JSONDecodeError: break
        start = t.find("{", start + 1)
    raise ValueError("no JSON object found in model output")


def _retry_after(r: httpx.Response) -> float | None:
    v = r.headers.get("Retry-After")
    if v and v.replace(".", "").isdigit(): return float(v)
    m = re.search(r'retryDelay"?\s*[:=]\s*"?(\d+(?:\.\d+)?)s', r.text)
    return float(m.group(1)) if m else None


class LLMRouter:
    """Mode-aware, task-aware, health-aware routing with a classified fallback engine.
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
    Providers: ollama (local), gemini (free or paid tier per GEMINI_TIER), paid (any OpenAI-compatible API)."""
=======
    Providers: ollama (local), gemini (free or paid tier per GEMINI_TIER), copilot, paid (any OpenAI-compatible API)."""
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    Providers: ollama (local), gemini (free or paid tier per GEMINI_TIER), paid (any OpenAI-compatible API)."""
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    Providers: ollama (local), gemini (free or paid tier per GEMINI_TIER), copilot, paid (any OpenAI-compatible API)."""
=======
    Providers: ollama (local), gemini (free or paid tier per GEMINI_TIER), paid (any OpenAI-compatible API)."""
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df

    def __init__(self, settings, transport: httpx.AsyncBaseTransport | None = None, sleep=asyncio.sleep, clock=time.monotonic):
        self.s, self._sleep, self._now = settings, sleep, clock
        self.mode = Mode.parse(settings.llm_mode)
        self.catalog: list[ModelInfo] = build_catalog(settings)
        self.stats: dict[tuple, ModelStats] = {m.key: ModelStats() for m in self.catalog}
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
        self.prov: dict[str, ProviderState] = {p: ProviderState() for p in ("gemini", "ollama", "paid")}
=======
        self.prov: dict[str, ProviderState] = {p: ProviderState() for p in ("gemini", "ollama", "copilot", "paid")}
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
        self.prov: dict[str, ProviderState] = {p: ProviderState() for p in ("gemini", "ollama", "paid")}
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
        self.prov: dict[str, ProviderState] = {p: ProviderState() for p in ("gemini", "ollama", "copilot", "paid")}
=======
        self.prov: dict[str, ProviderState] = {p: ProviderState() for p in ("gemini", "ollama", "paid")}
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        self.state: dict[tuple[str, str], ModelState] = {}
        for m in self.catalog:
            ok = self._configured(m.provider)
            self.state[m.key] = ModelState() if ok else ModelState(False, "credentials/endpoint not configured")
        self.events: deque = deque(maxlen=100)
        self.g = httpx.AsyncClient(base_url=settings.gemini_base_url, timeout=settings.llm_timeout, transport=transport,
                                   headers={"x-goog-api-key": settings.gemini_api_key.get_secret_value()} if settings.gemini_api_key else {})
        self.o = httpx.AsyncClient(base_url=settings.ollama_url, timeout=settings.llm_timeout, transport=transport)
        self.p = httpx.AsyncClient(base_url=(settings.paid_base_url or "http://paid.invalid").rstrip("/"), timeout=settings.llm_timeout, transport=transport,
                                   headers={"Authorization": f"Bearer {settings.paid_api_key.get_secret_value()}"} if settings.paid_api_key else {})
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
        self.last_verify: dict = {}

    async def aclose(self): await asyncio.gather(self.g.aclose(), self.o.aclose(), self.p.aclose())

    def _configured(self, provider: str) -> bool:
        return {"gemini": bool(self.s.gemini_api_key), "ollama": True, "paid": bool(self.s.paid_api_key and self.s.paid_base_url)}[provider]

    def _fp(self, provider: str) -> str:
        secret = {"gemini": self.s.gemini_api_key, "paid": self.s.paid_api_key}.get(provider)
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        self._copilot_runtime = None
        self._copilot_lock = asyncio.Lock()
        self.last_verify: dict = {}

    async def aclose(self):
        await asyncio.gather(self.g.aclose(), self.o.aclose(), self.p.aclose())
        if self._copilot_runtime is not None: await self._copilot_runtime.stop()

    def _configured(self, provider: str) -> bool:
        return {"gemini": bool(self.s.gemini_api_key), "ollama": True, "copilot": bool(self.s.copilot_github_token),
                "paid": bool(self.s.paid_api_key and self.s.paid_base_url)}[provider]

    def _fp(self, provider: str) -> str:
        secret = {"gemini": self.s.gemini_api_key, "copilot": self.s.copilot_github_token, "paid": self.s.paid_api_key}.get(provider)
<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
        self.last_verify: dict = {}

    async def aclose(self): await asyncio.gather(self.g.aclose(), self.o.aclose(), self.p.aclose())

    def _configured(self, provider: str) -> bool:
        return {"gemini": bool(self.s.gemini_api_key), "ollama": True, "paid": bool(self.s.paid_api_key and self.s.paid_base_url)}[provider]

    def _fp(self, provider: str) -> str:
        secret = {"gemini": self.s.gemini_api_key, "paid": self.s.paid_api_key}.get(provider)
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        return hashlib.sha256((secret.get_secret_value() if secret else "").encode()).hexdigest()[:12]

    # ------------------------------------------------------------------ verification / health
    async def verify(self) -> dict:
        rep = {"mode": self.mode.value, "gemini": {"configured": bool(self.s.gemini_api_key), "tier": self.s.gemini_tier, "models": {}},
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
               "ollama": {"reachable": False, "models": {}}, "paid": {"configured": self._configured("paid"), "models": {}}}
=======
               "ollama": {"reachable": False, "models": {}}, "copilot": {"configured": self._configured("copilot"), "models": {}},
               "paid": {"configured": self._configured("paid"), "models": {}}}
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
               "ollama": {"reachable": False, "models": {}}, "paid": {"configured": self._configured("paid"), "models": {}}}
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
               "ollama": {"reachable": False, "models": {}}, "copilot": {"configured": self._configured("copilot"), "models": {}},
               "paid": {"configured": self._configured("paid"), "models": {}}}
=======
               "ollama": {"reachable": False, "models": {}}, "paid": {"configured": self._configured("paid"), "models": {}}}
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        if self.s.gemini_api_key:
            try:
                names, tok = set(), None
                while True:
                    r = await self.g.get("/v1beta/models", params={"pageSize": 1000, **({"pageToken": tok} if tok else {})})
                    if r.status_code in (400, 401, 403): self._auth_failed("gemini", f"HTTP {r.status_code} listing models")
                    r.raise_for_status(); d = r.json()
                    names |= {m["name"].removeprefix("models/") for m in d.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])}
                    tok = d.get("nextPageToken")
                    if not tok: break
                for m in self.s.gemini_model_list():
                    st = self.state[("gemini", m)]; st.available = m in names
                    st.reason = "" if st.available else "not listed for this API key (renamed, retired, or not enabled)"
                    rep["gemini"]["models"][m] = {"available": st.available, "reason": st.reason}
                rep["gemini"]["note"] = "Listing does not guarantee generation access; a model is demoted automatically if generation returns 403/404."
            except Exception as e: rep["gemini"]["error"] = mask(e)
        else:
            for m in self.s.gemini_model_list(): rep["gemini"]["models"][m] = {"available": False, "reason": "GEMINI_API_KEY not set"}
        try:
            r = await self.o.get("/api/tags"); r.raise_for_status()
            have = {m["name"] for m in r.json().get("models", [])}; rep["ollama"]["reachable"] = True
            for m in self.s.ollama_model_list():
                st = self.state[("ollama", m)]; st.available = m in have or f"{m}:latest" in have
                st.reason = "" if st.available else f"not pulled (run: ollama pull {m})"
                rep["ollama"]["models"][m] = {"available": st.available, "reason": st.reason}
        except Exception as e:
            rep["ollama"]["error"] = mask(e)
            for m in self.s.ollama_model_list(): self.state[("ollama", m)].available = False; self.state[("ollama", m)].reason = "Ollama unreachable"
        for m in self.s.paid_model_list():
            rep["paid"]["models"][m] = {"available": self._configured("paid"), "reason": "" if self._configured("paid") else "PAID_LLM_BASE_URL/PAID_LLM_API_KEY not set"}
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        if self._configured("copilot"):
            try:
                available = {m.id for m in await (await self._get_copilot_runtime()).list_models()}
                for m in self.s.copilot_model_list():
                    st = self.state[("copilot", m)]; st.available = m in available
                    st.reason = "" if st.available else "not listed for this Copilot account or subscription"
                    rep["copilot"]["models"][m] = {"available": st.available, "reason": st.reason}
            except Exception as e:
                rep["copilot"]["error"] = mask(e)
                reason = "Copilot model verification failed"
                if "personal access tokens are not supported" in str(e).lower():
                    reason = "Personal Access Tokens are not accepted; configure a GitHub OAuth access token"
                for m in self.s.copilot_model_list():
                    self.state[("copilot", m)].available = None
                    self.state[("copilot", m)].reason = reason
                    rep["copilot"]["models"][m] = {"available": None, "reason": reason}
        else:
            for m in self.s.copilot_model_list():
                rep["copilot"]["models"][m] = {"available": False, "reason": "COPILOT_GITHUB_TOKEN not set"}
<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
        self.last_verify = rep
        return rep

    def provider_usable(self, p: str) -> tuple[bool, str]:
        ps, now = self.prov[p], self._now()
        if not self._configured(p): return False, "not configured"
        if ps.auth_failed_fp is not None and ps.auth_failed_fp == self._fp(p): return False, "authentication failed (credentials unchanged; fix the key and restart or call reset)"
        if ps.quota_until > now: return False, f"quota exhausted; retry in {round(ps.quota_until - now)}s"
        if ps.down_until > now: return False, f"circuit open for {round(ps.down_until - now)}s"
        return True, ""

    def usable(self, m: ModelInfo) -> bool:
        st, now = self.state[m.key], self._now()
        return st.available is not False and st.down_until <= now and st.quota_until <= now and self.provider_usable(m.provider)[0]

    def health(self) -> dict:
        now = self._now()
        return {"mode": self.mode.value, "usable": [f"{m.provider}:{m.model}" for m in self._rank(Task.INVESTIGATE, degrade="all")[0]],
                "providers": {p: {"usable": self.provider_usable(p)[0], "reason": self.provider_usable(p)[1], "consecutive_failures": s.fails} for p, s in self.prov.items()},
                "models": {f"{p}:{m}": {"available": st.available, "reason": st.reason, "consecutive_failures": st.fails, "cooling_down_s": max(0, round(max(st.down_until, st.quota_until) - now)),
                                        "billing": next(x.billing for x in self.catalog if x.key == (p, m)), "capability": next(x.capability for x in self.catalog if x.key == (p, m)),
                                        "success_rate": round(self.stats[(p, m)].success_rate(), 2), "avg_latency_ms": round(self.stats[(p, m)].ema_ms)} for (p, m), st in self.state.items()},
                "recent_events": list(self.events)[-20:], "verification": self.last_verify}

    # ------------------------------------------------------------------ selection
    def _rank(self, task: Task, *, est_tokens=0, exclude=(), degrade="best", allow_cloud=True):
        cat = self.catalog if allow_cloud else [m for m in self.catalog if not m.is_cloud]
        return rank(cat, self.mode, task, allow_paid=self.s.allow_paid, stats=self.stats, usable=self.usable, est_tokens=est_tokens, exclude=exclude, degrade=degrade)

    def chain(self, complexity: str = "complex") -> list[tuple[str, str]]:           # legacy view
        return [m.key for m in self._rank(Task.INVESTIGATE if complexity == "complex" else Task.CLASSIFY, degrade="all")[0]]

    def any_available(self, task: Task = Task.INVESTIGATE) -> bool:
        return self.mode != Mode.BUILTIN and bool(self._rank(task, degrade="best")[0])

    def token_budget(self, task: Task, sources=()) -> int:
        cands, _ = self._rank(task, allow_cloud=self._cloud_ok(sources)[0])
        ctx = cands[0].ctx_window if cands else 8192
        return max(1500, int(ctx * 0.6) - PROFILES[task].out_tokens)

    def _cloud_ok(self, sources) -> tuple[bool, str]:
        src = {x.lower() for x in sources}
        if src and self.s.cloud_data_policy == "none": return False, "LLM_CLOUD_DATA_POLICY=none"
        blocked = src & self.s.blocked_sources()
        return (False, f"evidence from {sorted(blocked)} may not be sent to cloud models") if blocked else (True, "")

    def _event(self, route, model, kind, detail=""):
        e = {"t": time.strftime("%H:%M:%S"), "model": model, "event": kind, "detail": mask(detail)[:160]}
        route.append(e); self.events.append(e)

    # ------------------------------------------------------------------ generation
    async def generate(self, system: str, prompt: str, *, complexity: str = "complex", json_mode: bool = False, temperature: float = 0.1) -> LLMResult:
        return await self.generate_task(Task.INVESTIGATE if complexity == "complex" else Task.CLASSIFY, system, prompt, json_mode=json_mode, temperature=temperature, degrade="all")

    async def generate_task(self, task: Task, system: str, prompt: str, *, sources=(), json_mode: bool = True, temperature: float = 0.1,
                            exclude=(), degrade: str = "best") -> LLMResult:
        route: list[dict] = []
        if self.mode == Mode.BUILTIN: raise LLMUnavailable("LLM_MODE=builtin: generative models are disabled", route)
        cloud_ok, why = self._cloud_ok(sources)
        est = (len(system) + len(prompt)) // 4
        cands, notes = self._rank(task, est_tokens=est, exclude=exclude, degrade=degrade, allow_cloud=cloud_ok)
        if not cloud_ok: notes.append(f"cloud models skipped: {why}")
        for n in notes: self._event(route, "-", "note", n)
        if not cands:
            raise LLMUnavailable(f"No eligible model for task '{task.value}' in LLM_MODE={self.mode.value}: " + "; ".join(notes + [f"{p}: {self.provider_usable(p)[1]}" for p in self.prov if not self.provider_usable(p)[0]]), route,
                                 context_exceeded=any("context window" in n for n in notes))
        ctx_hit = False; weak = PROFILES[task].min_capability
        for m in cands:
            if not self.usable(m):          # may have flipped during this call (e.g. provider auth failed on an earlier candidate)
                continue
            sys_, pr_ = (system, redact_for_cloud(prompt)) if m.is_cloud and self.s.cloud_data_policy != "full" else (system, prompt)
            res = await self._try(m, task, sys_, pr_, json_mode, temperature, route, est)
            if res == "ctx": ctx_hit = True; continue
            if res:
                res.route, res.task, res.mode, res.notes = route, task.value, self.mode.value, notes
                res.degraded = m.capability < weak
                return res
        raise LLMUnavailable(f"All eligible models failed for task '{task.value}'", route, context_exceeded=ctx_hit)

    async def _try(self, m: ModelInfo, task: Task, system, prompt, json_mode, temperature, route, est):
        st, ps, stats, t0 = self.state[m.key], self.prov[m.provider], self.stats[m.key], time.perf_counter()
        name = f"{m.provider}:{m.model}"
        for n in range(self.s.llm_retries + 1):
            try:
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
                text = await {"gemini": self._gemini, "ollama": self._ollama, "paid": self._paid}[m.provider](m, system, prompt, json_mode, temperature, est)
=======
                text = await {"gemini": self._gemini, "ollama": self._ollama, "copilot": self._copilot, "paid": self._paid}[m.provider](m, system, prompt, json_mode, temperature, est)
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
                text = await {"gemini": self._gemini, "ollama": self._ollama, "paid": self._paid}[m.provider](m, system, prompt, json_mode, temperature, est)
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
                text = await {"gemini": self._gemini, "ollama": self._ollama, "copilot": self._copilot, "paid": self._paid}[m.provider](m, system, prompt, json_mode, temperature, est)
=======
                text = await {"gemini": self._gemini, "ollama": self._ollama, "paid": self._paid}[m.provider](m, system, prompt, json_mode, temperature, est)
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
                ms = (time.perf_counter() - t0) * 1000
                st.fails = ps.fails = 0; stats.record(True, ms)
                self._event(route, name, "ok", f"{ms:.0f} ms")
                return LLMResult(text, m.model, m.provider, round(ms, 1), [f"{name} ok"])
            except AuthError as e:                       # never retried with unchanged credentials
                self._auth_failed(m.provider, str(e)); self._event(route, name, "auth_failed", str(e)); stats.record(False); return None
            except QuotaError as e:                      # never retried; remembered so we stop calling a dry provider
                until = self._now() + (e.retry_after if e.retry_after and e.retry_after > 60 else self.s.quota_cooldown)
                st.quota_until = until; ps.quota_models.add(m.model)
                if len(ps.quota_models) >= 2 or m.provider == "paid": ps.quota_until = until
                self._event(route, name, "quota_exhausted", f"cooling down {round(until - self._now())}s"); stats.record(False); return None
            except RateLimit as e:
                if n < self.s.llm_retries and (e.retry_after or 1) <= 10:
                    self._event(route, name, "rate_limited", f"retrying after {e.retry_after or 1:g}s"); await self._sleep(e.retry_after or 1); continue
                st.down_until = self._now() + min(e.retry_after or 30, 120); self._event(route, name, "rate_limited", "giving up on this model for now"); stats.record(False); return None
            except ModelUnavailable as e:
                st.available, st.reason = False, str(e); self._event(route, name, "model_unavailable", str(e)); stats.record(False); return None
            except ContextExceeded as e:
                self._event(route, name, "context_exceeded", str(e)); return "ctx"
            except (httpx.TimeoutException, httpx.TransportError, Transient) as e:
                if n < self.s.llm_retries:
                    d = 0.5 * 2 ** n; self._event(route, name, "retry", f"{type(e).__name__}; backoff {d:g}s"); await self._sleep(d); continue
                self._fail(m, st, ps, stats, route, name, f"{type(e).__name__}: {mask(e)}"); return None
            except Exception as e:
                self._fail(m, st, ps, stats, route, name, f"{type(e).__name__}: {mask(e)}"); return None

    def _fail(self, m, st, ps, stats, route, name, detail):
        st.fails += 1; ps.fails += 1; stats.record(False)
        if st.fails >= 3: st.down_until = self._now() + self.s.llm_cooldown
        if ps.fails >= 3: ps.down_until = self._now() + self.s.llm_cooldown          # provider circuit breaker
        self._event(route, name, "failed", detail)

    def _auth_failed(self, provider: str, detail: str):
        self.prov[provider].auth_failed_fp = self._fp(provider)

    def reset_provider(self, provider: str):
        self.prov[provider] = ProviderState()
        for m in self.catalog:
            if m.provider == provider and self._configured(provider): self.state[m.key] = ModelState()

    def record_quality(self, provider: str, model: str, ok: bool):
        if (provider, model) in self.stats and not ok: self.stats[(provider, model)].quality_fail += 1

    # ------------------------------------------------------------------ providers
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    async def _get_copilot_runtime(self):
        if self._copilot_runtime is not None: return self._copilot_runtime
        async with self._copilot_lock:
            if self._copilot_runtime is None:
                try:
                    from copilot import CopilotClient, InProcessRuntimeConnection
                except ImportError as e:
                    raise RuntimeError("Install microsoft-copilot-sdk to use the GitHub Copilot provider") from e
                runtime = InProcessRuntimeConnection(base_directory=str((Path(self.s.data_dir) / "copilot").resolve()))
                client = CopilotClient(mode="empty", runtime=runtime,
                                       github={"token": self.s.copilot_github_token.get_secret_value(),
                                               "use_logged_in_user": False})
                await client.start()
                self._copilot_runtime = client
        return self._copilot_runtime

    async def _copilot(self, m, system, prompt, json_mode, temperature, est) -> str:
        session = None
        try:
            client = await self._get_copilot_runtime()
            from copilot.session_events import AssistantMessageData

            session = await client.create_session(model=m.model, system_message={"mode": "append", "content": system},
                                                  tools={"available_tools": []})
            response = await session.send_and_wait(prompt, timeout=self.s.llm_timeout,
                                                   response_schema={"type": "object"} if json_mode else None)
            if response is None or not isinstance(response.data, AssistantMessageData):
                raise RuntimeError("GitHub Copilot returned no assistant message")
            text = response.data.content
            if not text.strip(): raise RuntimeError("GitHub Copilot returned an empty response")
            return text
        except Exception as e:
            message = str(e).lower()
            if any(x in message for x in ("unauthorized", "not authenticated", "invalid token", "authentication failed", "http 401", "status 401")):
                raise AuthError("GitHub Copilot authentication failed; check COPILOT_GITHUB_TOKEN and Copilot access") from e
            if "quota" in message or "premium request" in message:
                raise QuotaError("GitHub Copilot quota exhausted") from e
            if "429" in message or "rate limit" in message:
                raise RateLimit("GitHub Copilot rate limited") from e
            if "context" in message and any(x in message for x in ("limit", "exceed", "too long")):
                raise ContextExceeded("GitHub Copilot context limit exceeded") from e
            if any(x in message for x in ("model unavailable", "model not found", "model not supported", "http 404", "status 404")):
                raise ModelUnavailable("GitHub Copilot model is unavailable for this account") from e
            raise
        finally:
            if session is not None: await session.disconnect()

<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    @staticmethod
    def _classify(r: httpx.Response):
        if r.status_code < 400: return
        t = r.text
        if r.status_code == 401 or re.search(r"API_KEY_INVALID|API key (not valid|expired)|invalid_api_key|expired", t, re.I) and r.status_code in (400, 403): raise AuthError(f"HTTP {r.status_code}: credentials rejected or expired")
        if r.status_code == 429:
            ra = _retry_after(r)
            if re.search(r"insufficient_quota|PerDay|per day|billing|exceeded your current quota", t, re.I) and not re.search(r"PerMinute|per minute", t, re.I): raise QuotaError("quota exhausted", ra)
            raise RateLimit("rate limited", ra)
        if r.status_code in (403, 404): raise ModelUnavailable(f"HTTP {r.status_code} — model not accessible with this key/host")
        if r.status_code == 413 or re.search(r"context[_ ]length|maximum (number of )?tokens|too long|exceeds the (maximum|limit)", t, re.I): raise ContextExceeded(mask(t[:120]))
        if r.status_code >= 500: raise Transient(f"HTTP {r.status_code}")
        raise RuntimeError(f"HTTP {r.status_code}: {mask(t[:160])}")

    async def _gemini(self, m, system, prompt, json_mode, temperature, est) -> str:
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "systemInstruction": {"parts": [{"text": system}]},
                "generationConfig": {"temperature": temperature, **({"responseMimeType": "application/json"} if json_mode else {})}}
        r = await self.g.post(f"/v1beta/models/{m.model}:generateContent", json=body); self._classify(r)
        d = r.json(); cands = d.get("candidates") or []
        if not cands: raise RuntimeError(f"no candidates (feedback: {d.get('promptFeedback')})")
        text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
        if not text.strip(): raise RuntimeError(f"empty response (finishReason={cands[0].get('finishReason')})")
        return text

    async def _ollama(self, m, system, prompt, json_mode, temperature, est) -> str:
        body = {"model": m.model, "stream": False, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "options": {"temperature": temperature, "num_ctx": min(m.ctx_window, max(4096, est + 2048))}, **({"format": "json"} if json_mode else {})}
        r = await self.o.post("/api/chat", json=body); self._classify(r)
        text = r.json().get("message", {}).get("content", "")
        if not text.strip(): raise RuntimeError("empty response")
        return text

    async def _paid(self, m, system, prompt, json_mode, temperature, est) -> str:
        body = {"model": m.model, "temperature": temperature, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                **({"response_format": {"type": "json_object"}} if json_mode else {})}
        r = await self.p.post("/chat/completions", json=body); self._classify(r)
        text = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        if not (text or "").strip(): raise RuntimeError("empty response")
        return text
