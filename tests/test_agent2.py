import json, re
from datetime import datetime, timedelta, timezone
import httpx, pytest
from app.agent import Agent
from app.correlation import EvidenceStore, correlate
from app.integrations.registry import Registry
from app.llm.router import LLMRouter
from app.models import Evidence, ToolResult
from app.quality import evaluate
from app.rag.hybrid import HybridRAG
from app.rag.store import DocStore
from app.rca import classify, deterministic_hypotheses, human_stated_cause
from app.security import AuditLog, Principal
from tests.helpers import Boom, Fake, StubLLM, mk_settings, transport

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ADMIN = Principal("tester", ["*"], True)
RID = "3f2b8c1e-aaaa-bbbb-cccc-1234567890ab"
T = lambda m: NOW - timedelta(minutes=m)


def ticket(key="NOCOPS-1", comments=(), status="Open"):
    ev = [Evidence("jira", "ticket", f"{key}: orders-lambda failing", T(60), None, "error", {"request_id": RID}, url=f"https://j/{key}", data={"key": key, "status": status,
          "description": f"orders-lambda errors on AWS Lambda, request id {RID}"})] + [Evidence("jira", "message", c, T(30)) for c in comments]
    return ToolResult("jira.get_issue", ["Field", "Value"], [{"Field": "Status", "Value": status}, {"Field": "Key", "Value": key}], f"{key} — orders-lambda failing", ev)


def dd_tools(fail_first=False):
    n = {"c": 0}
    def alerts(**k):
        n["c"] += 1
        if fail_first and n["c"] == 1: raise RuntimeError("HTTP 503 upstream unavailable")
        return ToolResult("datadog.alerts", ["Alert"], [{"Alert": "orders 5xx"}], "1", [Evidence("datadog", "alert", "orders 5xx alarm", T(58), "orders-lambda", "critical", url="https://dd/1", data={"recovered": False})])
    logs = lambda **k: ToolResult("datadog.logs_search", ["Message"], [{"Message": "x"}], "1", [Evidence("datadog", "log", "orders-lambda timeout error", T(59), "orders-lambda", "error", {"request_id": RID})])
    empty = lambda name: (lambda **k: ToolResult(f"datadog.{name}"))
    return {"alerts": alerts, "logs_search": logs, "monitors": empty("monitors"), "traces_search": empty("traces_search")}


AWS_TOOLS = {"cw_alarms": lambda **k: ToolResult("aws.cw_alarms", ["Alarm"], [{"Alarm": "orders-errors"}], "1", [Evidence("aws", "alert", "orders-errors ALARM", T(57), "orders-lambda", "error")]),
             "cw_metric": lambda **k: ToolResult("aws.cw_metric")}


def make(tmp_path, integ, llm=None, rag=None, **kw):
    s = mk_settings(tmp_path, service_map=json.dumps({"api-gateway": ["orders-lambda"]}), **kw)
    return Agent(s, Registry(s, {i.name: i for i in integ}), llm or StubLLM(available=False), rag, AuditLog(tmp_path / "audit.jsonl"))


def full(tmp_path, llm, **kw):
    dd = Fake("datadog", dd_tools(kw.pop("fail_first", False))); aws = Fake("aws", AWS_TOOLS); jira = Fake("jira", {"get_issue": lambda **k: ticket(comments=kw.pop("comments", ()))})
    return make(tmp_path, [jira, dd, aws], llm=llm, **kw), dd, aws, jira


def good_reply(prompt):
    ids = lambda pat: re.findall(rf"^(E\d+) \| [^|]+\| {pat}", prompt, re.M)
    j, dl, aw = ids("jira/ticket")[0], ids("datadog/log")[0], ids("aws/alert")[0]
    return json.dumps({"observations": [{"text": "The ticket and a Datadog error log share the same request ID", "evidence": [j, dl]}],
                       "hypotheses": [{"text": "orders-lambda timeouts triggered the 5xx alarms seen in Datadog and CloudWatch", "evidence": [j, dl, aw], "confidence": "high"}],
                       "gaps": ["No Lambda configuration or deployment history was retrieved"], "next_steps": ["Review recent orders-lambda deployments"]})


async def test_complex_rca_end_to_end_is_evidence_backed(tmp_path):
    a, dd, aws, _ = full(tmp_path, StubLLM(good_reply), rag=HybridRAG(DocStore(tmp_path / "r.db")))
    r = await a.handle("RCA for NOCOPS-1", ADMIN)
    assert r.mode == "rca" and r.classification == "STRONGLY_SUPPORTED" and r.llm["model"] == "stub-model" and r.llm["task"] == "rca"
    names = re.findall(r"^## (\d+)\. (.+)$", r.answer, re.M)
    assert [n for n, _ in names] == [str(i) for i in range(1, 15)] and names[7][1] == "Root Cause" and names[13][1] == "Investigation Limitations"
    assert all(c["passed"] for c in r.quality if c["blocking"]) and "Confidence: medium." in r.answer
    assert "orders-lambda timeouts triggered" in r.answer and "[E" in r.answer and "api-gateway" in r.answer                # dependency section lists the configured map context
    rec = a.invs.get(r.investigation_id, ADMIN); assert rec.report_html.count("<section>") == 14 and "STRONGLY_SUPPORTED" in rec.report_html and len(rec.evidence) == r.evidence_count
    assert {"evidence_id", "environment", "resource_id", "raw_reference", "collection_time", "timestamp_utc", "request_id", "source_url"} <= set(rec.evidence[0])
    assert any(l == "aws" for _, _, srcs in [c for c in a.llm.calls if c[0] == "rca"] for l in srcs)                         # data-policy input: sources are declared to the router
    assert {c[0] for c in aws.calls} >= {"cw_alarms"} and any(c[0] == "logs_search" for c in dd.calls)                       # follow-ups derived from the ticket text


async def test_human_confirmed_cause_upgrades_to_confirmed_but_placeholder_does_not(tmp_path):
    a, *_ = full(tmp_path, StubLLM(good_reply), comments=("Root cause: connection pool exhaustion in orders-lambda; fixed by resize",))
    assert (await a.handle("RCA for NOCOPS-1", ADMIN)).classification == "CONFIRMED"
    b, *_ = full(tmp_path, StubLLM(good_reply), comments=("Root cause: TBD",))
    assert (await b.handle("RCA for NOCOPS-1", ADMIN)).classification == "STRONGLY_SUPPORTED"


async def test_insufficient_evidence_reports_unknown(tmp_path):
    single = lambda p: json.dumps({"observations": [{"text": "ticket exists", "evidence": ["E1"]}], "hypotheses": [{"text": "unsupported guess", "evidence": ["E1"], "confidence": "high"}], "gaps": ["only the ticket was available"], "next_steps": []})
    a = make(tmp_path, [Fake("jira", {"get_issue": lambda **k: ticket()})], llm=StubLLM(single))
    r = await a.handle("RCA for NOCOPS-1", ADMIN)
    assert "unsupported guess" not in r.answer and r.classification == "UNKNOWN" and "Root cause not confirmed with available evidence." in r.answer
    html = a.invs.get(r.investigation_id, ADMIN).report_html; assert "Root cause not confirmed with available evidence." in html and "UNKNOWN" in html


async def test_remediation_corrects_prompt_then_passes(tmp_path):
    bad = lambda p: json.dumps({"observations": [{"text": "invented", "evidence": ["E99"]}], "hypotheses": [], "gaps": ["x"], "next_steps": []})
    llm = StubLLM(lambda p: good_reply(p) if "CORRECTIONS" in p else bad(p))
    a, *_ = full(tmp_path, llm); r = await a.handle("Investigate NOCOPS-1", ADMIN)
    inv_calls = [c for c in llm.calls if c[0] == "investigate"]
    assert len(inv_calls) == 2 and "failed these checks" in llm.prompts[1] and "evidence_ids_valid" in llm.prompts[1]
    assert "invented" not in r.answer and all(c["passed"] for c in r.quality if c["blocking"]) and "orders-lambda timeouts triggered" in r.answer


async def test_same_failure_twice_switches_model(tmp_path):
    bad = lambda p: json.dumps({"observations": [{"text": "invented", "evidence": ["E99"]}], "hypotheses": [], "gaps": ["x"], "next_steps": []})
    llm = StubLLM(models=("small", "big"), by_model={"small": bad, "big": good_reply})
    a, *_ = full(tmp_path, llm); r = await a.handle("Investigate NOCOPS-1", ADMIN)
    assert [c[1] for c in llm.calls if c[0] == "investigate"] == ["small", "small", "big"] and r.model == "big" and r.classification == "STRONGLY_SUPPORTED"
    assert any(q[0] == "quality" and q[1] == "small" and q[2] is False for q in llm.calls)                                  # health scoring learns the model failed validation


async def test_failed_integration_is_requeried_when_validation_fails(tmp_path):
    bad = lambda p: json.dumps({"observations": [{"text": "invented", "evidence": ["E99"]}], "hypotheses": [], "gaps": [], "next_steps": []})
    llm = StubLLM(lambda p: good_reply(p) if "CORRECTIONS" in p else bad(p))
    a, dd, *_ = full(tmp_path, llm, fail_first=True); r = await a.handle("Investigate NOCOPS-1", ADMIN)
    assert sum(1 for c in dd.calls if c[0] == "alerts") == 2 and "datadog.alerts" in [s["tool"] for s in r.sources] and "additional evidence was retrieved" in llm.prompts[1]
    assert not any(s["error"] for s in r.sources if s["tool"] == "datadog.alerts" and s is r.sources[-1])


async def test_partial_result_is_transparent_when_quality_never_passes(tmp_path):
    bad = lambda p: json.dumps({"observations": [{"text": "invented", "evidence": ["E99"]}], "hypotheses": [{"text": "x is definitely the root cause", "evidence": ["E1", "E2"], "confidence": "high"}], "gaps": [], "next_steps": []})
    a, *_ = full(tmp_path, StubLLM(bad)); r = await a.handle("RCA for NOCOPS-1", ADMIN)
    assert "partial result" in r.answer and "invented" not in r.answer and r.classification in ("POSSIBLE", "UNKNOWN") and r.classification != "STRONGLY_SUPPORTED"


async def test_builtin_mode_end_to_end_without_any_generative_call(tmp_path):
    t = transport({}); s = mk_settings(tmp_path, llm_mode="builtin", service_map=json.dumps({"api-gateway": ["orders-lambda"]}))
    router = LLMRouter(s, t)
    dd = Fake("datadog", dd_tools()); a = Agent(s, Registry(s, {"datadog": dd, "aws": Fake("aws", AWS_TOOLS), "jira": Fake("jira", {"get_issue": lambda **k: ticket()})}), router, None, AuditLog(tmp_path / "a.jsonl"))
    r1 = await a.handle("show datadog alerts yesterday", ADMIN); assert r1.mode == "fast" and "orders 5xx" in r1.answer
    r2 = await a.handle("RCA for NOCOPS-1", ADMIN)
    assert r2.model is None and r2.classification in ("POSSIBLE", "STRONGLY_SUPPORTED") and "rule-based" in r2.answer and "LLM_MODE=builtin" in r2.answer
    assert t.seen == [] and router.mode.value == "builtin"                                                                 # nothing was sent to any model endpoint


async def test_all_providers_down_everything_deterministic_still_works(tmp_path):
    def down(req): raise httpx.ConnectError("refused")
    s = mk_settings(tmp_path, llm_mode="hybrid", llm_retries=0, ollama_models="qwen2.5:7b")
    router = LLMRouter(s, transport({"/api/chat": down}))
    a = Agent(s, Registry(s, {"datadog": Fake("datadog", dd_tools()), "aws": Fake("aws", AWS_TOOLS), "jira": Fake("jira", {"get_issue": lambda **k: ticket()})}), router, None, AuditLog(tmp_path / "a.jsonl"))
    assert (await a.handle("show datadog alerts yesterday", ADMIN)).mode == "fast"
    r = await a.handle("Investigate NOCOPS-1", ADMIN)
    assert r.model is None and "### Evidence" in r.answer and r.classification in ("POSSIBLE", "STRONGLY_SUPPORTED") and any(e["event"] == "failed" for e in r.llm["route"])
    assert router.health()["recent_events"]                                                                                # fallback events are surfaced for the UI


async def test_simple_question_launches_no_investigation_machinery(tmp_path):
    llm = StubLLM(good_reply); a, dd, aws, jira = full(tmp_path, llm)
    r = await a.handle("show datadog alerts yesterday", ADMIN)
    assert r.mode == "fast" and llm.calls == [] and jira.calls == [] and aws.calls == [] and r.plan["depth"] == "shallow" and a.invs.get(r.investigation_id, ADMIN).report_html is None


async def test_followup_reuses_stored_evidence_and_requeries_only_what_is_needed(tmp_path):
    llm = StubLLM(good_reply); a, dd, aws, jira = full(tmp_path, llm, fail_first=True)
    await a.handle("Investigate NOCOPS-1", ADMIN, session_id="s")
    n = {t: len(f.calls) for t, f in (("dd", dd), ("aws", aws), ("jira", jira))}
    fu = lambda p: json.dumps({"observations": [{"text": "orders-lambda errors are the strongest signal", "evidence": [re.findall(r"^(E\d+) \|", p, re.M)[0]]}], "gaps": [], "hypotheses": [], "next_steps": []})
    llm.reply = lambda p: fu(p) if "HYPOTHESES ALLOWED: NO" in p else good_reply(p)
    r = await a.handle("why did that happen?", ADMIN, session_id="s")
    assert r.mode == "followup" and "orders-lambda errors are the strongest signal" in r.answer
    assert len(jira.calls) == n["jira"] and len(aws.calls) == n["aws"] and sum(c[0] == "alerts" for c in dd.calls) >= 1       # only the earlier-failed datadog.alerts call was re-run
    assert "incomplete" in r.answer or "reused" in r.answer
    before = {t: len(f.calls) for t, f in (("dd", dd), ("aws", aws), ("jira", jira))}
    r2 = await a.handle("explain more about that", ADMIN, session_id="s"); assert "no integration was queried again" in r2.answer and {t: len(f.calls) for t, f in (("dd", dd), ("aws", aws), ("jira", jira))} == before
    a.s.followup_max_age = 0; r3 = await a.handle("and why does that matter", ADMIN, session_id="s")
    assert "stale" in r3.answer and len(jira.calls) > before["jira"]
    r4 = await a.handle("what about the last 2 hours", ADMIN, session_id="s"); assert r4.mode != "followup"                  # a new time window is a new query


async def test_quality_judge_can_only_withdraw_and_never_self_approves(tmp_path):
    verdict = lambda p: json.dumps({"verdicts": [{"index": 0, "supported": False}]})
    llm = StubLLM(models=("gen", "judge"), by_model={"gen": good_reply, "judge": verdict})
    a, *_ = full(tmp_path, llm, quality_judge=True); r = await a.handle("RCA for NOCOPS-1", ADMIN)
    assert "withdrew 1 hypothesis" in r.answer or "withdrew 1 hypothesis" in " ".join(r.warnings) or "judge model" in r.answer
    one = StubLLM(models=("only",), by_model={"only": good_reply}); b, *_ = full(tmp_path, one, quality_judge=True); rb = await b.handle("RCA for NOCOPS-1", ADMIN)
    assert [c[0] for c in one.calls].count("judge") == 0 and "judge skipped" in rb.answer                                      # no second model => no self-approval


async def test_report_html_escapes_untrusted_text(tmp_path):
    xss = ToolResult("datadog.alerts", ["Alert"], [], "1", [Evidence("datadog", "alert", "<script>alert(1)</script> & 5xx", T(5), "svc", "critical", url="javascript:alert(1)"),
                                                          Evidence("aws", "alert", "x", T(4), "svc", "error")])
    a = make(tmp_path, [Fake("datadog", {"alerts": lambda **k: xss}), Fake("aws", {"cw_alarms": lambda **k: ToolResult("aws.cw_alarms")})])
    r = await a.handle("RCA for the last 6 hours on datadog and aws", ADMIN); h = a.invs.get(r.investigation_id, ADMIN).report_html
    assert "<script>alert(1)" not in h and "&lt;script&gt;" in h and 'href="javascript' not in h


# ---------------- unit: classification, quality, dedupe/conflicts
def store_of(*evs): s = EvidenceStore(); s.add(list(evs)); return s
def ev(src, m, msg, svc="orders", sev="error", kind="log", **kw): return Evidence(src, kind, msg, T(m), svc, sev, kw.pop("ids", {}), **kw)


def test_classification_levels():
    s = store_of(ev("aws", 10, "orders errors", kind="alert"), ev("datadog", 9, "orders 5xx", kind="alert"), ev("jira", 8, "ticket", kind="ticket", sev="error"))
    rep = correlate(s.items); h = [{"text": "t", "evidence": ["E1", "E2"], "confidence": "medium", "precedent": []}]
    assert classify([], rep, s, True, True)[0] == "UNKNOWN" and classify(h, rep, s, False, True, "why not")[1] == "why not"
    assert classify(h, rep, s, True, True)[0] == "STRONGLY_SUPPORTED" and classify(h, rep, s, True, False)[0] == "POSSIBLE"
    assert classify([{"text": "t", "evidence": ["E1"], "confidence": "low", "precedent": []}], rep, s, True, True)[0] == "POSSIBLE"            # single source
    rep.conflicts = [{"kind": "x", "text": "conflict", "evidence_ids": ["E1"]}]; assert classify(h, rep, s, True, True)[0] == "POSSIBLE"
    s2 = store_of(Evidence("jira", "message", "Root cause: TBD", T(1)), Evidence("jira", "message", "Root cause was a bad deploy of orders", T(1)))
    assert human_stated_cause(s2)[0] == "E2"


def test_quality_checks_catch_each_failure_mode():
    s = store_of(ev("datadog", 30, "first error", kind="alert", ids={}), ev("aws", 5, "later error", kind="alert"))
    rep = correlate(s.items, {"a": ["b"]}); base = dict(mode="rca", planned=[], results=[], store=s, rep=rep, gate_ok=True, service_map={"a": ["b"], "c": []}, valid_r=set())
    clean = {"observations": [{"text": "ok", "evidence": ["E1"]}], "hypotheses": [], "gaps": ["g"], "next_steps": [], "dropped": 0}
    assert evaluate(**base, raw={"observations": [], "hypotheses": [], "gaps": [], "next_steps": []}, analysis=clean).ok
    failed = lambda raw, an, **kw: {c.id for c in evaluate(**{**base, **kw}, raw=raw, analysis=an).blocking_failed}
    assert "schema" in failed("not a dict", clean)
    assert "evidence_ids_valid" in failed({"observations": [{"evidence": ["E77"]}], "hypotheses": [], "gaps": [], "next_steps": []}, clean)
    assert "supported_conclusions" in failed(None, {**clean, "dropped": 2})
    over = {**clean, "hypotheses": [{"text": "b is definitely the root cause", "evidence": ["E1", "E2"], "confidence": "low", "precedent": []}]}
    assert "root_cause_justified" in failed(None, over) and "root_cause_justified" in failed(None, {**over, "hypotheses": [{**over["hypotheses"][0], "text": "fine"}]}, gate_ok=False)
    rel = {**clean, "hypotheses": [{"text": "a is upstream of c", "evidence": ["E1", "E2"], "confidence": "low", "precedent": []}]}
    assert "service_relationships_supported" in failed(None, rel)
    late = {**clean, "hypotheses": [{"text": "late cause", "evidence": ["E2"], "confidence": "low", "precedent": []}]}
    assert "timestamps_consistent" in failed(None, late)                                                                       # only cites evidence >15 min after first error
    assert "answers_question" in failed(None, {"observations": [], "hypotheses": [], "gaps": [], "next_steps": [], "dropped": 0})


def test_dedupe_and_conflicts():
    s = EvidenceStore(); a = s.add([ev("datadog", 5, "same"), ev("datadog", 5, "same"), ev("datadog", 6, "other")], "datadog.logs_search")
    assert len(s.items) == 2 and s.duplicates == 1 and a[0] is a[1] and a[0].data["duplicates"] == 1 and a[0].raw_reference.startswith("datadog.logs_search#")
    rec_at = (T(20)).isoformat()
    s2 = store_of(Evidence("datadog", "alert", "orders alarm", T(30), "orders", "critical", data={"recovered": True, "recovered_at": rec_at}), ev("datadog", 5, "orders still failing"),
                  Evidence("jira", "ticket", "t", T(40), None, "error", data={"key": "K-1", "status": "Done"}), Evidence("azure", "alert", "db down", T(25), "db", "critical", data={"condition": "Fired"}))
    kinds = {c["kind"] for c in correlate(s2.items).conflicts}; assert {"errors_after_recovery", "ticket_closed_alert_open"} <= kinds


def test_deterministic_hypotheses_are_ordering_statements_only():
    s = store_of(ev("aws", 10, "gw 5xx", svc="api-gateway", kind="alert"), ev("datadog", 9, "orders timeout", svc="orders-lambda", kind="alert"))
    rep = correlate(s.items, {"api-gateway": ["orders-lambda"]})
    hs = deterministic_hypotheses(rep, s, True); assert hs and all(h["deterministic"] for h in hs) and deterministic_hypotheses(rep, s, False) == []
