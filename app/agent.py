from __future__ import annotations
import asyncio, re, time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app import render
from app.cache import TTLCache
from app.correlation import CorrelationReport, EvidenceStore, correlate, evidence_sufficiency
from app.integrations.registry import Registry
from app.investigations import InvestigationStore, Record
from app.llm.prompts import SYSTEM_ANALYST, SYSTEM_TOOLS
from app.llm.router import LLMRouter, LLMUnavailable, extract_json
from app.llm.routing import Task
from app.metrics import Metrics
from app.models import Evidence, Step, ToolResult
from app.nlp.entities import extract_entities
from app.nlp.planner import Plan, Planner, SessionCtx, is_followup_question
from app.nlp.timeparse import parse_time
from app.quality import QualityReport, evaluate, is_retryable
from app.rag.hybrid import Hit, HybridRAG
from app.rca import NOT_CONFIRMED, build_report, classify, deterministic_hypotheses
from app.security import AuditLog, Principal, mask

_CONF = {"low", "medium", "high"}
_INV_MODES = ("investigate", "rca", "correlate")


@dataclass
class ChatResponse:
    answer: str
    mode: str
    intent: str
    steps: list[dict] = field(default_factory=list)
    timings: dict = field(default_factory=dict)
    sources: list[dict] = field(default_factory=list)
    model: str | None = None
    warnings: list[str] = field(default_factory=list)
    page: dict = field(default_factory=dict)
    evidence_count: int = 0
    investigation_id: str | None = None
    llm: dict = field(default_factory=dict)          # mode, task, provider, model, degraded, route events (fallbacks)
    quality: list = field(default_factory=list)
    classification: str | None = None
    plan: dict = field(default_factory=dict)

    def dict(self): return asdict(self)


@dataclass
class Reasoning:
    analysis: dict | None = None
    quality: QualityReport | None = None
    model: str | None = None
    provider: str | None = None
    degraded: bool = False
    route: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    attempts: int = 0
    rep: CorrelationReport | None = None
    gate_ok: bool = False
    gate_why: str = ""
    hits: list = field(default_factory=list)
    hyps: list = field(default_factory=list)
    deterministic: bool = True
    judged: bool = False
    llm_ms: float = 0.0


def validate_analysis(raw: dict, valid_e: set[str], valid_r: set[str], allow_hypotheses: bool) -> dict:
    """Drop anything the model could not back with real evidence IDs. This is the anti-fabrication gate."""
    def ids(x, valid): return [i for i in (x or []) if isinstance(i, str) and i in valid]
    out = {"observations": [], "hypotheses": [], "gaps": [], "next_steps": [], "dropped": 0, "gated": 0}
    for o in raw.get("observations", []) or []:
        ev = ids(o.get("evidence"), valid_e) if isinstance(o, dict) else []
        if ev and str(o.get("text", "")).strip(): out["observations"].append({"text": str(o["text"]).strip(), "evidence": ev})
        else: out["dropped"] += 1
    for h in raw.get("hypotheses", []) or []:
        ev = ids(h.get("evidence"), valid_e) if isinstance(h, dict) else []
        if ev and str(h.get("text", "")).strip() and not allow_hypotheses: out["gated"] += 1          # valid, but evidence is insufficient to propose causes
        elif allow_hypotheses and ev and str(h.get("text", "")).strip():
            conf = str(h.get("confidence", "low")).lower(); conf = conf if conf in _CONF else "low"
            conf = "low" if len({*ev}) < 2 or conf == "low" else "medium"      # capped at medium: only a human can confirm a root cause
            out["hypotheses"].append({"text": str(h["text"]).strip(), "evidence": ev, "precedent": ids(h.get("precedent"), valid_r), "confidence": conf})
        else: out["dropped"] += 1
    out["gaps"] = [str(g) for g in raw.get("gaps", []) or [] if str(g).strip()][:8]
    out["next_steps"] = [str(g) for g in raw.get("next_steps", []) or [] if str(g).strip()][:8]
    return out


class Agent:
    def __init__(self, settings, registry: Registry, llm: LLMRouter, rag: HybridRAG | None, audit: AuditLog, cache: TTLCache | None = None,
                 investigations: InvestigationStore | None = None, metrics: Metrics | None = None):
        self.s, self.registry, self.llm, self.rag, self.audit = settings, registry, llm, rag, audit
        self.cache = cache or TTLCache(settings.cache_ttl)
        self.planner = Planner(settings)
        self.invs = investigations or InvestigationStore(settings.data_dir)
        self.metrics = metrics or Metrics()
        self.sessions: OrderedDict[str, SessionCtx] = OrderedDict()
        self._bg: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ helpers
    def _remember(self, sid: str, plan: Plan, inv_id: str | None = None):
        keep = self.sessions.get(sid)
        self.sessions[sid] = SessionCtx(plan.entities.integrations, plan.window, plan.entities.tickets, plan.entities.priorities, inv_id or (keep.inv_id if keep else None))
        self.sessions.move_to_end(sid)
        while len(self.sessions) > 500: self.sessions.popitem(last=False)

    async def _run(self, steps: list[Step], principal: Principal, store: EvidenceStore, rec: Record | None = None, fresh: bool = False) -> list[ToolResult]:
        async def one(st):
            r = await self.registry.execute(st, principal, self.cache, self.audit, fresh=fresh)
            if rec: rec.step(st.tool, f"error: {r.error[:80]}" if r.error else f"{len(r.rows)} rows{' (cached)' if r.cached else ''}, {len(r.evidence)} evidence")
            return r
        results = list(await asyncio.gather(*(one(s) for s in steps)))
        for r, st in zip(results, steps): r.step = st                      # exact step (tool + args) that produced this result
        for r in results: r.evidence = store.add(r.evidence, r.tool)
        return results

    @staticmethod
    def _sources(results): return [{"tool": r.tool, "rows": len(r.rows), "ms": r.elapsed_ms, "cached": r.cached,
                                    "error": r.error, "collection_status": r.collection_status, "query_parameters": r.query_parameters}
                                   for r in results]

    def _spawn(self, coro):
        t = asyncio.create_task(self._safe(coro)); self._bg.add(t); t.add_done_callback(self._bg.discard)
    @staticmethod
    async def _safe(coro):
        try: await coro
        except Exception: pass

    def _llm_info(self, model, route, task, degraded=False, provider=None) -> dict:
        return {"mode": getattr(self.llm.mode, "value", str(self.llm.mode)), "task": task, "provider": provider, "model": model, "degraded": degraded,
                "fallback_events": [e for e in route if e.get("event") not in ("ok", "note")], "route": route}

    # ------------------------------------------------------------------ main entry
    async def handle(self, query: str, principal: Principal, session_id: str = "default", page: int = 1, page_size: int = 25, deep: bool = False,
                     record: Record | None = None) -> ChatResponse:
        t0 = time.perf_counter(); tm: dict[str, float] = {}
        rec = record or await asyncio.to_thread(self.invs.new, principal.user, session_id, query)
        with trace.get_tracer("observeops.agent").start_as_current_span("observeops.investigation") as span:
            span.set_attribute("observeops.investigation.id", rec.id)
            try:
                resp = await self._handle(query, principal, session_id, page, page_size, deep, rec, t0, tm)
            except Exception as e:
                rec.status = "failed"; rec.step("failed", mask(e)[:200])
                span.set_attribute("error.type", type(e).__name__)
                span.set_status(Status(StatusCode.ERROR))
                if getattr(self.invs, "persist_all", False):
                    await asyncio.to_thread(self.invs.persist, rec)
                raise
            rec.status, rec.mode, rec.response = "done", resp.mode, resp.dict()
            rec.step("done", f"{resp.timings.get('total_ms', 0):.0f} ms")
            resp.investigation_id = rec.id
            span.set_attribute("observeops.investigation.mode", resp.mode)
            span.set_attribute("observeops.investigation.status", rec.status)
            span.set_attribute("observeops.investigation.evidence_count", len(rec.evidence))
            self.metrics.record(resp.mode, resp.timings.get("total_ms", 0), resp.timings.get("tools_ms", 0), resp.timings.get("llm_ms", 0), resp.timings.get("plan_ms", 0),
                                sum(1 for s in resp.sources if s["cached"]), len(resp.sources))
            if rec.report_html or rec.evidence or getattr(self.invs, "persist_all", False):
                await asyncio.to_thread(self.invs.persist, rec)
            return resp

    async def _handle(self, query, principal, session_id, page, page_size, deep, rec: Record, t0, tm) -> ChatResponse:
        rec.step("planning")
        avail = set(self.registry.configured_for(principal))
        prev = self.sessions.get(session_id)
        prev_rec = await asyncio.to_thread(self.invs.get, prev.inv_id, principal) if prev and prev.inv_id else None
        ent0 = extract_entities(query, self.s.services())
        if (prev_rec and prev_rec.store and prev_rec.mode in _INV_MODES and is_followup_question(query) and parse_time(query, tz_name=self.s.tz) is None
                and not ent0.tickets and not (set(ent0.integrations) - {r.tool.split(".")[0] for r in prev_rec.results})):
            return await self._followup(query, principal, session_id, prev_rec, rec, t0, tm)

        llm_ok = self.llm.any_available(Task.AGENT)
        plan = self.planner.plan(query, avail, datetime.now(timezone.utc), prev, llm_ok=llm_ok)
        tm["plan_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        self.audit.write(event="query", user=principal.user, session=session_id, query=query, intent=plan.intent, mode=plan.mode, steps=[s.tool for s in plan.steps])
        rec.mode, rec.plan = plan.mode, plan
        base = dict(mode=plan.mode, intent=plan.intent, steps=plan.describe()["steps"], plan=plan.describe(), investigation_id=rec.id)
        if plan.mode in ("clarify", "help"):
            self._remember(session_id, plan)
            tm["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return ChatResponse(plan.clarification or self._help(avail), timings=tm, warnings=plan.notes, **base)

        store = EvidenceStore(); model, llm_info, cls, quality = None, {}, None, []
        t1 = time.perf_counter(); rec.step("collecting evidence", f"{len(plan.steps)} tool call(s) in parallel" if plan.steps else "LLM-guided")
        if plan.mode == "agent":
            answer, results, model, llm_ms, route = await self._tool_loop(query, principal, store, max_steps=4, rec=rec)
            tm["llm_ms"] = llm_ms; tm["tools_ms"] = round((time.perf_counter() - t1) * 1000 - llm_ms, 1); executed = [Step(r.tool, {}) for r in results]
        else:
            results = await self._run(plan.steps, principal, store, rec); executed = list(plan.steps)
            if plan.mode in ("investigate", "rca"):
                extra = self.planner.followups(plan, results, avail)
                if extra:
                    rec.step("follow-up evidence", f"{len(extra)} targeted query(ies) derived from the ticket"); results += await self._run(extra, principal, store, rec); executed += extra
            tm["tools_ms"] = round((time.perf_counter() - t1) * 1000, 1); answer = ""; route = []

        pageinfo: dict = {}
        if plan.mode == "fast":
            blocks = []
            for r in results:
                txt, meta = render.render_result(r, page, page_size, plan.count_only); blocks.append(txt); pageinfo = meta or pageinfo
            answer = "\n\n".join(blocks)
        elif plan.mode == "similar":
            rec.step("searching knowledge base"); answer, tm["rag_ms"] = await self._render_similar(plan, results, page, page_size, principal)
        elif plan.mode == "agent" and not results: pass            # plain conversational reply from the model
        else:
            rec.step("analysing", "correlation, hypotheses, quality checks")
            answer, rs, cls, quality = await self._analyse_and_render(plan, results, executed, store, tm, deep, principal, rec)
            model, llm_info = rs.model or model, self._llm_info(rs.model, rs.route, "rca" if plan.mode == "rca" else "investigate", rs.degraded, rs.provider)
            rec.store, rec.results, rec.collected_at = store, results, time.time()
            rec.executed = [getattr(r, "step", Step(r.tool, {})) for r in results]
        if plan.mode == "agent" and not llm_info: llm_info = self._llm_info(model, route, "agent")
        if plan.mode == "fast": llm_info = {"mode": getattr(self.llm.mode, "value", ""), "task": "lookup", "model": None, "note": "deterministic fast path — no LLM or RAG used"}
        self._remember(session_id, plan, rec.id if rec.store is not None else None)
        tm["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        answer += "\n\n" + render.footer(tm, model, plan.mode)
        warns = plan.notes + [w for r in results for w in r.warnings]
        self.audit.write(event="answer", user=principal.user, session=session_id, mode=plan.mode, ms=tm["total_ms"], evidence=len(store.items), model=model, classification=cls)
        if plan.mode not in ("fast", "agent") and self.rag and self.s.rag_enabled:
            self._spawn(self.rag.add("conversation", query[:100], f"Q: {query}\nSources: {', '.join(r.tool for r in results if not r.error)}\nKey signals: " + "; ".join(e.message.split(chr(10))[0][:100] for e in store.items[:6]),
                                     doc_id=f"conv:{session_id}:{int(time.time())}", meta={"session": session_id, "user": principal.user}, acl=[]))
        return ChatResponse(answer, timings=tm, sources=self._sources(results), model=model, warnings=warns, page=pageinfo, evidence_count=len(store.items),
                            llm=llm_info, quality=quality, classification=cls, **base)

    def _help(self, avail: set[str]) -> str:
        ex = ["Show yesterday's Datadog P1 alerts", "Investigate NOCOPS-11231", "Why did AWS costs spike yesterday?", "Find similar OTA contractor mapping failures",
              "Correlate API Gateway 5xx errors with Lambda and Datadog", "Check Twilio delivery failures in the last 6 hours"]
        return ("I can list/count/check things quickly, investigate tickets and incidents, correlate signals across systems, find similar past incidents, and draft evidence-based RCAs.\n\n"
                f"**Connected:** {', '.join(sorted(avail)) or 'none configured yet'}\n\n**Try:**\n" + "\n".join(f"- {e}" for e in ex))

    # ------------------------------------------------------------------ similar incidents
    async def _render_similar(self, plan: Plan, results: list[ToolResult], page: int, size: int, principal: Principal) -> tuple[str, float]:
        t0 = time.perf_counter(); topic = re.sub(r"\s+", " ", plan.query)
        hits: list[Hit] = await self.rag.search(topic, k=8, principal=principal, boost_services=plan.entities.services) if (self.rag and self.s.rag_enabled) else []
        rag_ms = round((time.perf_counter() - t0) * 1000, 1)
        rows = [{"Where": f"Knowledge base ({h.kind})", "Title": h.title, "Match": f"score {h.score} via {'+'.join(h.via)}", "Detail": h.snippet, "Link": h.url} for h in hits]
        for r in results:
            if r.error: continue
            for x in r.rows:
                rows.append({"Where": "Jira" if r.tool.startswith("jira") else "Confluence", "Title": x.get("Summary") or x.get("Title", ""), "Match": "text search", "Detail": x.get("Key") or x.get("Excerpt", ""), "Link": x.get("Link", "")})
        part, meta = render.paginate(rows, page, size)
        out = [f"**{len(rows)} potentially similar item(s)** for “{topic}” — ranked by keyword + semantic match; historical context only, not evidence about a current incident.", render.md_table(["Where", "Title", "Match", "Detail", "Link"], part)]
        errs = [f"> {r.tool}: {r.error}" for r in results if r.error]
        if not rows and not errs: out.append("Nothing similar found. If this is your first run, load history with `POST /rag/sync` or `scripts/ingest.py`.")
        return "\n\n".join(out + errs), rag_ms

    # ------------------------------------------------------------------ investigation: correlate -> reason -> validate -> report
    async def _analyse_and_render(self, plan: Plan, results, executed, store: EvidenceStore, tm: dict, deep: bool, principal: Principal, rec: Record):
        if deep and self.llm.any_available(Task.AGENT):
            ctx = "\n".join(f"{r.tool}: {r.summary}" for r in results if not r.error)
            _, extra, _, ms, _ = await self._tool_loop(plan.query, principal, store, max_steps=3, context=ctx, rec=rec)
            results += extra; executed += [Step(r.tool, {}) for r in extra]; tm["llm_ms"] = tm.get("llm_ms", 0) + ms
        rs = await self._reason(plan, results, executed, store, principal, tm, rec)
        rec.step("classifying", "evidence-based conclusion level")
        analysis = rs.analysis or {"observations": [], "hypotheses": [], "gaps": [], "next_steps": [], "dropped": 0, "gated": 0}
        hyps = list(analysis["hypotheses"]) or deterministic_hypotheses(rs.rep, store, rs.gate_ok)
        qok = rs.quality.ok if rs.quality else True
        cls, why = classify(hyps, rs.rep, store, rs.gate_ok, qok, rs.gate_why)
        rs.hyps = hyps
        warns = plan.notes + [w for r in results for w in r.warnings] + rs.notes
        report = build_report(inv_id=rec.id, query=plan.query, mode=plan.mode, window_label=getattr(plan.window, "label", None), results=results, store=store, rep=rs.rep, hyps=hyps, analysis=analysis,
                              classification=cls, reason=why, quality=rs.quality, hits=rs.hits, model=rs.model, route=rs.route, warnings=warns, tz=self.s.tz,
                              service_map=self.s.parsed_service_map(), steps_planned=[s.tool for s in plan.steps], deterministic=rs.deterministic)
        rec.evidence = [e.to_schema() for e in store.items]
        rec.timeline = [{"time": e.ts.isoformat(), "source": e.source, "id": e.id, "text": e.message.splitlines()[0][:160]} for e in sorted((x for x in store.items if x.ts), key=lambda x: x.ts)]
        rec.classification, rec.quality, rec.report_md, rec.report_html = cls, (rs.quality.summary() if rs.quality else []), report.markdown(), report.html()
        if plan.mode == "rca": answer = report.markdown()
        else: answer = self._render_investigation(plan, results, store, rs, analysis, hyps, cls, why, warns)
        return answer, rs, cls, rec.quality

    async def _reason(self, plan: Plan, results, executed, store: EvidenceStore, principal: Principal, tm: dict, rec: Record) -> Reasoning:
        rs = Reasoning(); task = Task.RCA if plan.mode == "rca" else Task.INVESTIGATE
        if self.rag and self.s.rag_enabled and plan.use_rag:
            t0 = time.perf_counter()
            seed = next((e.message.split("\n")[0] for e in store.items if e.kind == "ticket"), plan.query)
            rs.hits = await self.rag.search(seed, k=5, principal=principal, boost_services=plan.entities.services); tm["rag_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        def correlate_now():
            rs.rep = correlate(store.items, self.s.parsed_service_map())
            srcs = {r.tool.split(".")[0] for r in results if not r.error and r.evidence}
            rs.gate_ok, rs.gate_why = evidence_sufficiency(rs.rep, len(srcs))
        correlate_now()
        if not store.items: rs.notes.append("No evidence was returned by any source."); return rs
        planned = [s.tool for s in plan.steps]
        if not self.llm.any_available(task):
            rs.notes.append("No generative model is available or permitted in LLM_MODE=%s; analysis is rule-based." % getattr(self.llm.mode, "value", self.llm.mode))
            rs.quality = evaluate(mode=plan.mode, planned=planned, results=results, store=store, rep=rs.rep, raw=None, analysis={"observations": [], "hypotheses": [], "gaps": [], "next_steps": [], "dropped": 0}, gate_ok=rs.gate_ok, service_map=self.s.parsed_service_map(), valid_r=set())
            return rs
        sources = {e.source for e in store.items} | {h.meta.get("source_system") for h in rs.hits if h.meta.get("source_system")}
        exclude, corrections, budget, refreshed = set(), [], self.llm.token_budget(task, sources), False
        best: tuple[dict, QualityReport] | None = None
        for attempt in range(1, self.s.quality_max_attempts + 1):
            rs.attempts = attempt; rec.step("reasoning", f"attempt {attempt}" + (f" (excluding {sorted(m for _, m in exclude)})" if exclude else ""))
            prompt = self._prompt(plan, store, rs, budget, corrections)
            t0 = time.perf_counter()
            try: res = await self.llm.generate_task(task, SYSTEM_ANALYST, prompt, sources=sources, exclude=exclude)
            except LLMUnavailable as e:
                rs.route += list(e.route)
                if e.context_exceeded and budget > 1200: budget //= 2; corrections.append("(evidence list was shortened to fit the model's context window)"); rs.notes.append("context window exceeded; evidence compressed and retried"); continue
                rs.notes.append(f"LLM unavailable: {mask(e)[:160]}"); break
            finally: rs.llm_ms += (time.perf_counter() - t0) * 1000
            rs.model, rs.provider, rs.degraded, rs.deterministic = res.model, res.provider, res.degraded, False; rs.route += res.route
            if res.degraded: rs.notes.append(f"{res.model} is below the preferred capability for {task.value}; its output was validated strictly")
            try: raw = extract_json(res.text)
            except ValueError:
                self.llm.record_quality(res.provider, res.model, False); exclude.add((res.provider, res.model)); rs.notes.append(f"{res.model} returned invalid structured output; trying another model"); continue
            valid_r = {f"R{i + 1}" for i in range(len(rs.hits))}
            analysis = validate_analysis(raw if isinstance(raw, dict) else {}, set(store.by_id), valid_r, rs.gate_ok)
            q = evaluate(mode=plan.mode, planned=planned, results=results, store=store, rep=rs.rep, raw=raw, analysis=analysis, gate_ok=rs.gate_ok, service_map=self.s.parsed_service_map(), valid_r=valid_r)
            if best is None or len(q.blocking_failed) <= len(best[1].blocking_failed): best = (analysis, q)
            if q.ok: break
            self.llm.record_quality(res.provider, res.model, False)
            names = ", ".join(c.id for c in q.blocking_failed); rs.notes.append(f"quality check(s) failed on attempt {attempt}: {names}")
            if q.retryable_steps and not refreshed:                       # missing evidence -> re-query the failed tools once
                refreshed = True; rec.step("retrying failed integrations", ", ".join(q.retryable_steps))
                retry = [s for s in executed if s.tool in q.retryable_steps]
                new = await self._run(retry, principal, store, rec)
                for old in [r for r in results if r.tool in q.retryable_steps and r.error]: results.remove(old)
                results += new; correlate_now(); corrections.append("(additional evidence was retrieved)")
            corrections.append(q.correction_text())
            if attempt >= 2: exclude.add((res.provider, res.model))       # same failure twice -> switch model
        if best:
            rs.analysis, rs.quality = best
            if not rs.quality.ok: rs.notes.append("Quality checks did not fully pass after retries; this is a partial result — validated statements only.")
            if rs.quality.ok and plan.mode == "rca" and self.s.quality_judge and rs.analysis["hypotheses"] and rs.model:
                await self._judge(rs, store, task)
        return rs

    async def _judge(self, rs: Reasoning, store: EvidenceStore, task: Task):
        """Optional second opinion from a DIFFERENT model. It can only withdraw hypotheses, never add or approve beyond the deterministic checks."""
        lines = "\n".join(f"H{i}: {h['text']}\n  cited: " + " | ".join(f"{e}: {store.by_id[e].message.splitlines()[0][:160]}" for e in h["evidence"] if e in store.by_id) for i, h in enumerate(rs.analysis["hypotheses"]))
        try:
            res = await self.llm.generate_task(Task.JUDGE, 'You verify claims against evidence. For each hypothesis answer whether the cited evidence directly supports it. Reply JSON: {"verdicts":[{"index":0,"supported":true}]}', lines, exclude={(rs.provider, rs.model)})
            v = {int(x["index"]): bool(x.get("supported")) for x in extract_json(res.text).get("verdicts", []) if isinstance(x, dict)}
        except Exception as e:
            rs.notes.append(f"quality judge skipped ({mask(e)[:80]})"); return
        keep = [h for i, h in enumerate(rs.analysis["hypotheses"]) if v.get(i, True)]
        if len(keep) < len(rs.analysis["hypotheses"]): rs.notes.append(f"judge model {res.model} withdrew {len(rs.analysis['hypotheses']) - len(keep)} hypothesis(es) as unsupported by their cited evidence")
        rs.analysis["hypotheses"], rs.judged = keep, True

    def _prompt(self, plan: Plan, store: EvidenceStore, rs: Reasoning, budget: int, corrections: list[str], question: str | None = None) -> str:
        items = sorted(store.items, key=lambda e: ({"critical": 0, "error": 1, "warning": 2}.get(e.severity, 3), e.ts or datetime.max.replace(tzinfo=timezone.utc)))
        lines, used, omitted, cap = [], 0, 0, max(1, int(budget * 0.7))
        for e in items:
            msg = mask(e.message.splitlines()[0][:220 if budget > 3000 else 110])
            ln = f"{e.id} | {e.ts.isoformat() if e.ts else 'no-time'} | {e.source}/{e.kind} | svc={e.service or '-'} | {e.severity} | {msg}"
            if used + len(ln) // 4 > cap: omitted += 1; continue
            lines.append(ln); used += len(ln) // 4
        cf = "\n".join(f"- {f.text} [{', '.join(f.evidence_ids)}]" for f in rs.rep.findings[:10]) or "(none)"
        rg = "\n".join(f"R{i + 1} | {h.kind} | {h.title} | {h.snippet[:160]}" for i, h in enumerate(rs.hits)) or "(none)"
        return (f"USER REQUEST: {question or plan.query}\nMODE: {plan.mode}\nHYPOTHESES ALLOWED: {'yes' if rs.gate_ok and not question else 'NO — return an empty hypotheses list'}\n\n"
                f"EVIDENCE:\n" + "\n".join(lines) + (f"\n({omitted} lower-priority evidence item(s) omitted for length)" if omitted else "") +
                f"\n\nCORRELATION FINDINGS (deterministic):\n{cf}\n\nRETRIEVED DOCUMENTS:\n{rg}" + ("\n\nCORRECTIONS:\n" + "\n".join(corrections[-2:]) if corrections else ""))

    def _render_investigation(self, plan: Plan, results, store: EvidenceStore, rs: Reasoning, analysis: dict, hyps: list, cls: str, why: str, warns) -> str:
        tz, rep = self.s.tz, rs.rep
        main = [r for r in results if not r.error and r.rows and r.tool in ("jira.get_issue", "aws.cost_spike", "aws.cost_drilldown", "azure.cost_spike")]
        o = [f"## {'Cross-source correlation' if plan.mode == 'correlate' else 'Investigation'}: {plan.query.strip()}",
             f"> **Assessment: {cls}** — {why}." + ("" if cls != "UNKNOWN" else f" {NOT_CONFIRMED}"),
             "### Sources checked\n" + render.source_status(results)]
        for r in main: o.append(f"### {r.summary}\n" + render.md_table(r.columns, r.rows[:15]))
        o.append(f"### Evidence ({len(store.items)} items)\n" + (render.evidence_table(store.items, tz) if store.items else "_No evidence was returned by any source._"))
        if store.items: o.append("### Timeline\n" + render.timeline(store.items, tz))
        o.append("### Correlations (observed, not causal)\n" + (self._fmt_findings(rep) if rep.findings else "_No cross-source correlation found in the retrieved evidence._"))
        if rep.patterns: o.append("**Repeated error patterns**\n\n" + render.md_table(["Count", "Sources", "Pattern"], [{"Count": p["count"], "Sources": ", ".join(p["sources"]), "Pattern": p["signature"]} for p in rep.patterns[:6]]))
        if rs.hits:
            o.append("### Similar past incidents / runbooks (retrieved context, not evidence of this incident)\n" +
                     render.md_table(["Ref", "Type", "Title", "Snippet", "Link"], [{"Ref": f"R{i + 1}", "Type": h.kind, "Title": h.title, "Snippet": h.snippet[:160], "Link": h.url} for i, h in enumerate(rs.hits)]))
        if analysis["observations"]: o.append("### Findings (each backed by cited evidence)\n" + "\n".join(f"- {x['text']} _[{', '.join(x['evidence'])}]_" for x in analysis["observations"]))
        o.append(("### Probable cause hypotheses (unconfirmed)\n" + "\n".join(f"- **{h['confidence'].title()} confidence**{' (rule-based)' if h.get('deterministic') else ''} — {h['text']} _[{', '.join(h['evidence'])}" + (f"; precedent {', '.join(h['precedent'])}" if h.get("precedent") else "") + "]_" for h in hyps))
                 if hyps else ("### Probable cause\nNo hypothesis is proposed: " + rs.gate_why + "." if not rs.gate_ok else "### Probable cause\nNo hypothesis could be tied to the evidence."))
        if analysis["gaps"]: o.append("### Gaps / how to verify\n" + "\n".join(f"- {g}" for g in analysis["gaps"]))
        if analysis["next_steps"]: o.append("### Suggested next steps (read-only checks)\n" + "\n".join(f"- {g}" for g in analysis["next_steps"]))
        if analysis.get("dropped"): o.append(f"_{analysis['dropped']} model statement(s) were discarded because they lacked valid evidence citations._")
        if rep.conflicts: o.append("### Conflicting evidence\n" + "\n".join(f"- {c['text']} _[{', '.join(c['evidence_ids'])}]_" for c in rep.conflicts))
        if rs.quality and rs.quality.failed: o.append("### Quality checks\n" + "\n".join(f"- {'✗' if not c.passed else '✓'} **{c.id}** {c.detail}" for c in rs.quality.checks if not c.passed))
        failed = [r for r in results if r.error]
        if failed: o.append("### Not verified\n" + "\n".join(f"- {r.tool}: {r.error}" for r in failed) + "\nConclusions above exclude these sources.")
        if rs.notes: o.append("\n".join(f"> {n}" for n in rs.notes))
        return "\n\n".join(o)

    @staticmethod
    def _fmt_findings(rep: CorrelationReport) -> str:
        return "\n".join(f"- {f.text} _[{', '.join(f.evidence_ids)}]_ · basis: {f.basis}" for f in rep.findings[:12])

    # ------------------------------------------------------------------ follow-up: reuse stored evidence, re-query only what is stale or failed
    async def _followup(self, query, principal, session_id, prev: Record, rec: Record, t0, tm) -> ChatResponse:
        rec.step("follow-up", f"reusing investigation {prev.id}")
        age = time.time() - prev.collected_at; stale = age > self.s.followup_max_age
        idx = list(range(len(prev.results))) if stale else [i for i, r in enumerate(prev.results) if is_retryable(r.error)]       # permanent errors are never re-queried
        note = []
        t1 = time.perf_counter()
        if idx:
            note.append(f"re-queried {len(idx)} source call(s) because the earlier evidence was {'stale (%.0f min old)' % (age / 60) if stale else 'incomplete'}")
            new = await self._run([getattr(prev.results[i], "step", Step(prev.results[i].tool, {})) for i in idx], principal, prev.store, rec, fresh=True)
            for i, r in zip(idx, new): prev.results[i] = r                      # replace in place so results stay aligned with their steps
            prev.collected_at = time.time()
        else: note.append(f"reused {len(prev.results)} stored tool result(s) collected {age:.0f}s ago — no integration was queried again")
        tm["tools_ms"] = round((time.perf_counter() - t1) * 1000, 1)
        store, kw = prev.store, {w for w in re.findall(r"[a-z0-9]{3,}", query.lower())} - {"why", "what", "that", "this", "the", "and", "about", "which", "does", "mean"}
        rel = sorted(store.items, key=lambda e: (-len(kw & set(re.findall(r"[a-z0-9]{3,}", (e.message + " " + (e.service or "")).lower()))), {"critical": 0, "error": 1, "warning": 2}.get(e.severity, 3)))[:15]
        rs, analysis, model, route = Reasoning(), None, None, []
        rs.rep = correlate(store.items, self.s.parsed_service_map())
        task = Task.FOLLOWUP
        if self.llm.any_available(task) and store.items:
            sub = EvidenceStore(); sub.items, sub.by_id = rel, {e.id: e for e in rel}
            t2 = time.perf_counter()
            try:
                res = await self.llm.generate_task(task, SYSTEM_ANALYST, self._prompt(Plan(query, "CHAT", "followup", extract_entities(query), None), sub, rs, self.llm.token_budget(task, {e.source for e in rel}), [], question=query), sources={e.source for e in rel})
                analysis = validate_analysis(extract_json(res.text), set(sub.by_id), set(), False); model, route = res.model, res.route; tm["llm_ms"] = round((time.perf_counter() - t2) * 1000, 1)
            except Exception as e: note.append(f"model unavailable for this follow-up ({mask(e)[:80]}); showing the relevant stored evidence instead")
        o = [f"## Follow-up on investigation `{prev.id}`", f"> {'; '.join(note)}."]
        if prev.classification: o.append(f"Current assessment of that investigation: **{prev.classification}**.")
        if analysis and analysis["observations"]: o.append("### Answer (grounded in stored evidence)\n" + "\n".join(f"- {x['text']} _[{', '.join(x['evidence'])}]_" for x in analysis["observations"]))
        elif analysis: o.append("The stored evidence does not contain enough to answer that; see the gaps below.")
        if analysis and analysis["gaps"]: o.append("### Gaps\n" + "\n".join(f"- {g}" for g in analysis["gaps"]))
        o.append("### Most relevant evidence\n" + render.evidence_table(rel, self.s.tz, 10))
        if rs.rep.findings: o.append("### Correlations\n" + self._fmt_findings(rs.rep))
        tm["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        o.append(render.footer(tm, model, "followup"))
        if session_id in self.sessions: self.sessions[session_id].inv_id = prev.id          # keep the session's entities/window for later turns
        return ChatResponse("\n\n".join(o), "followup", "FOLLOWUP", timings=tm, sources=self._sources(prev.results), model=model, evidence_count=len(store.items), investigation_id=prev.id,
                            llm=self._llm_info(model, route, "followup"), classification=prev.classification, warnings=note)

    # ------------------------------------------------------------------ dynamic LLM tool calling
    async def _tool_loop(self, query: str, principal: Principal, store: EvidenceStore, max_steps: int, context: str = "", rec: Record | None = None):
        allowed = self.registry.tool_names(principal)
        system = SYSTEM_TOOLS.format(catalog=self.registry.catalog(principal) or "(no integrations configured)", max_steps=max_steps)
        transcript, results, model, llm_ms, final, route = (f"Known so far:\n{context}\n" if context else ""), [], None, 0.0, "", []
        for i in range(max_steps + 1):
            t0 = time.perf_counter()
            try:
                res = await self.llm.generate_task(Task.AGENT, system, f"User request: {query}\n\n{transcript}\nNext JSON action:", sources={t.split('.')[0] for t in allowed})
                act = extract_json(res.text); model = res.model; route += res.route
            except (LLMUnavailable, ValueError) as e:
                route += list(getattr(e, "route", [])); final = final or f"(LLM unavailable: {mask(e)[:120]})"; break
            finally: llm_ms += (time.perf_counter() - t0) * 1000
            if act.get("action") == "final" or i == max_steps:
                final = str(act.get("answer", "")); break
            tool, args = act.get("tool", ""), act.get("args") or {}
            if tool not in allowed or not isinstance(args, dict):
                transcript += f"\nObservation: tool {tool!r} is not available or args invalid. Choose from the catalog.\n"; continue
            r = (await self._run([Step(tool, args)], principal, store, rec))[0]; results.append(r)
            transcript += f"\nCalled {tool}({mask(args)}) -> " + (f"ERROR {r.error}" if r.error else f"{r.summary}; first rows: {mask(r.rows[:5])}")[:1200] + "\n"
        return final, results, model, round(llm_ms, 1), route


def entities_int(rec: Record) -> list[str]: return sorted({s.tool.split(".")[0] for s in rec.executed})
