import json
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from app.agent import Agent, validate_analysis
from app.integrations.registry import Registry
from app.main import create_app
from app.models import Evidence, Step, ToolResult
from app.rag.hybrid import HybridRAG
from app.rag.store import DocStore
from app.security import AuditLog, Principal
from tests.helpers import Boom, Fake, StubLLM, mk_settings

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ADMIN = Principal("tester", ["*"], True)


def alert_rows(n): return [{"Alert": f"[P1] Full alert name {i}", "Priority": "P1", "Triggered": "t", "Recovered": "-", "Duration": "-", "Status": "Triggered (no recovery seen)", "Link": f"https://app.datadoghq.com/monitors/{i}"} for i in range(n)]
DD_COLS = ["Alert", "Priority", "Triggered", "Recovered", "Duration", "Status", "Link"]


def dd_alerts(**kw):
    ev = [Evidence("datadog", "alert", "orders 5xx alarm", NOW - timedelta(minutes=50), "orders", "critical", url="https://dd/1")]
    return ToolResult("datadog.alerts", DD_COLS, alert_rows(3), "3 alert(s)", ev)


def jira_issue(key="NOCOPS-1"):
    ev = [Evidence("jira", "ticket", f"{key}: OTA mapping failing", NOW - timedelta(minutes=60), None, "error", url=f"https://j/{key}", ids={"request_id": "3f2b8c1e-aaaa-bbbb-cccc-1234567890ab"}, data={"description": "orders service errors request id 3f2b8c1e-aaaa-bbbb-cccc-1234567890ab", "key": key})]
    return ToolResult("jira.get_issue", ["Field", "Value"], [{"Field": "Status", "Value": "Open"}], f"{key} — OTA mapping failing", ev)


def make(tmp_path, integrations, llm=None, rag=None):
    s = mk_settings(tmp_path, service_map=json.dumps({"api-gateway": ["orders"]}))
    reg = Registry(s, {i.name: i for i in integrations})
    return Agent(s, reg, llm or StubLLM(available=False), rag, AuditLog(tmp_path / "audit.jsonl"))


async def test_fast_path_bypasses_llm_and_rag_and_renders_table(tmp_path):
    dd = Fake("datadog", {"alerts": dd_alerts})
    a = make(tmp_path, [dd], llm=Boom(), rag=Boom())
    r = await a.handle("Show yesterday's Datadog P1 alerts", ADMIN)
    assert r.mode == "fast" and r.model is None
    assert "| Alert | Priority | Triggered | Recovered | Duration | Status | Link |" in r.answer and "Full alert name 2" in r.answer and "[open](https://app.datadoghq.com/monitors/1)" in r.answer
    assert "fast path" in r.answer and r.timings["total_ms"] >= 0 and "{" not in r.answer.split("\n")[0]
    assert dd.calls[0][1]["priority"] == "P1" and dd.calls[0][1]["window"].label == "yesterday"


async def test_evidence_records_query_and_cached_collection_provenance(tmp_path):
    evidence = Evidence("datadog", "alert", "orders 5xx alarm", NOW, "orders", "critical")
    dd = Fake("datadog", {"alerts": ToolResult("datadog.alerts", evidence=[evidence])})
    a = make(tmp_path, [dd])
    step = Step("datadog.alerts", {"window": {"hours": 1}})

    first = await a.registry.execute(step, ADMIN, a.cache, a.audit)
    second = await a.registry.execute(step, ADMIN, a.cache, a.audit)

    assert first.collection_status == "success"
    assert first.evidence[0].to_schema()["query_parameters"] == {"window": {"hours": 1}}
    assert first.evidence[0].to_schema()["collection_status"] == "success"
    assert second.cached and second.collection_status == "cached"
    assert second.evidence[0].collection_status == "cached"
    assert first.evidence[0].collection_status == "success"
    assert dd.calls and len(dd.calls) == 1


async def test_fast_path_pagination_and_cache(tmp_path):
    dd = Fake("datadog", {"alerts": lambda **k: ToolResult("datadog.alerts", DD_COLS, alert_rows(60), "60 alert(s)")})
    a = make(tmp_path, [dd], llm=Boom(), rag=Boom())
    r = await a.handle("show datadog alerts today", ADMIN, page=3, page_size=25)
    assert "page 3/3" in r.answer and "Full alert name 59" in r.answer and "Full alert name 0 " not in r.answer and r.page["total_rows"] == 60
    await a.handle("show datadog alerts today", ADMIN, page=1)
    assert len(dd.calls) == 1                                          # second page request served from cache


async def test_count_query(tmp_path):
    a = make(tmp_path, [Fake("datadog", {"alerts": dd_alerts})], llm=Boom(), rag=Boom())
    r = await a.handle("how many datadog alerts today", ADMIN); assert r.answer.startswith("### 3")


async def test_permissions_enforced(tmp_path):
    dd = Fake("datadog", {"alerts": dd_alerts}); a = make(tmp_path, [dd])
    r = await a.handle("show datadog alerts", Principal("viewer", ["jira"]))
    assert r.mode == "clarify" and "not configured or your API key is not permitted" in r.answer and dd.calls == []


async def test_tool_errors_are_reported_not_hidden(tmp_path):
    def bad(**k): raise RuntimeError("HTTP 500 token=abcdef123456")
    a = make(tmp_path, [Fake("datadog", {"alerts": bad})])
    r = await a.handle("show datadog alerts", ADMIN)
    assert "could not complete" in r.answer and "abcdef123456" not in r.answer and r.sources[0]["error"]


def analysis_reply(prompt):
    return json.dumps({"observations": [{"text": "Orders alarm fired shortly after the ticket was raised window", "evidence": ["E1"]}, {"text": "Database was saturated", "evidence": ["E99"]}, {"text": "No cite at all", "evidence": []}],
                       "hypotheses": [{"text": "Orders service degradation is consistent with the ticket", "evidence": ["E1", "E2"], "confidence": "high"}, {"text": "Fabricated cause", "evidence": ["E77"], "confidence": "high"}],
                       "gaps": ["No application logs retrieved"], "next_steps": ["Check orders service logs"]})


async def test_investigation_drops_uncited_claims_and_labels_hypotheses(tmp_path):
    jira, dd = Fake("jira", {"get_issue": lambda **k: jira_issue()}), Fake("datadog", {"alerts": dd_alerts, "logs_search": lambda **k: ToolResult("datadog.logs_search", ["Message"], [{"Message": "orders error"}], "1 log", [Evidence("datadog", "log", "orders error 500", NOW - timedelta(minutes=55), "orders", "error", {"request_id": "3f2b8c1e-aaaa-bbbb-cccc-1234567890ab"})])})
    llm = StubLLM(analysis_reply)
    a = make(tmp_path, [jira, dd], llm=llm, rag=HybridRAG(DocStore(tmp_path / "r.db")))
    r = await a.handle("Investigate NOCOPS-1", ADMIN)
    assert r.mode == "investigate" and r.model == "stub-model"
    assert "Database was saturated" not in r.answer and "Fabricated cause" not in r.answer and "No cite at all" not in r.answer
    assert "3 model statement(s) were discarded" in r.answer
    assert "Probable cause hypotheses (unconfirmed)" in r.answer and "[E1, E2]" in r.answer
    assert "Medium confidence" in r.answer and "High confidence" not in r.answer           # model 'high' is capped: only a human can confirm
    assert "request_id 3f2b8c1e" in r.answer or "3f2b8c1e-aaaa" in r.answer                # the shared request ID linked jira <-> datadog
    assert "### Timeline" in r.answer and "### Evidence" in r.answer and "https://dd/1" in r.answer
    assert any(c[0] == "alerts" for c in dd.calls)                               # follow-up steps planned from ticket creation time
    assert "E1" in llm.prompts[0] and "HYPOTHESES ALLOWED" in llm.prompts[0]


async def test_rca_gate_blocks_hypotheses_with_single_source(tmp_path):
    a = make(tmp_path, [Fake("jira", {"get_issue": lambda **k: jira_issue()})], llm=StubLLM(analysis_reply))
    r = await a.handle("RCA for NOCOPS-1", ADMIN)
    assert "Root cause not confirmed with available evidence." in r.answer and "UNKNOWN" in r.answer and "Probable cause hypotheses" not in r.answer and "fewer than 2 independent sources" in r.answer
    assert r.classification == "UNKNOWN" and r.mode == "rca" and "## 14. Investigation Limitations" in r.answer
    assert "Fabricated cause" not in r.answer and "HYPOTHESES ALLOWED: NO" in a.llm.prompts[0]


async def test_investigation_without_llm_still_returns_deterministic_evidence(tmp_path):
    a = make(tmp_path, [Fake("jira", {"get_issue": lambda **k: jira_issue()}), Fake("datadog", {"alerts": dd_alerts, "logs_search": lambda **k: ToolResult("datadog.logs_search")})])
    r = await a.handle("Investigate NOCOPS-1", ADMIN)
    assert r.model is None and "analysis is rule-based" in r.answer and "### Evidence" in r.answer and r.classification == "UNKNOWN"


async def test_cost_spike_triggers_drilldown(tmp_path):
    spike = ToolResult("aws.cost_spike", ["Service", "Day cost", "7-day avg", "Delta", "Change"], [{"Service": "AWS Lambda", "Day cost": 95, "7-day avg": 10, "Delta": 85, "Change": "+850%"}], "total up",
                       [Evidence("aws", "cost", "AWS Lambda +85 USD", severity="warning")])
    aws = Fake("aws", {"cost_spike": spike, "cost_drilldown": ToolResult("aws.cost_drilldown", ["Usage type", "Delta"], [{"Usage type": "Lambda-GB-Second", "Delta": 80}], "drill")})
    a = make(tmp_path, [aws]); r = await a.handle("Why did AWS costs spike yesterday?", ADMIN)
    assert [c[0] for c in aws.calls] == ["cost_spike", "cost_drilldown"] and aws.calls[1][1]["service"] == "AWS Lambda" and "Lambda-GB-Second" in r.answer


async def test_similar_incidents_uses_rag_and_jira(tmp_path):
    rag = HybridRAG(DocStore(tmp_path / "r.db")); await rag.add("rca", "OTA contractor mapping failure", "supplier id null after migration")
    jira = Fake("jira", {"search": ToolResult("jira.search", ["Key", "Summary", "Link"], [{"Key": "NOCOPS-9", "Summary": "OTA contractor mapping broken", "Link": "https://j/NOCOPS-9"}], "1 issue")})
    r = await make(tmp_path, [jira], rag=rag).handle("Find similar OTA contractor mapping failures", ADMIN)
    assert "Knowledge base (rca)" in r.answer and "NOCOPS-9" in r.answer and r.mode == "similar"


async def test_llm_tool_loop_validates_tool_names(tmp_path):
    seq = iter([{"action": "tool", "tool": "evil.drop_db", "args": {}}, {"action": "tool", "tool": "datadog.alerts", "args": {"window": {"hours": 6}}}, {"action": "final", "answer": "done"}])
    dd = Fake("datadog", {"alerts": dd_alerts})
    a = make(tmp_path, [dd], llm=StubLLM(lambda p: analysis_reply(p) if "EVIDENCE:" in p else json.dumps(next(seq))))
    r = await a.handle("what is going on with payments", ADMIN)
    assert r.mode == "agent" and len(dd.calls) == 1 and dd.calls[0][1]["window"].label.startswith("last")   # unknown tool rejected, valid one executed with parsed window
    assert r.evidence_count == 1 and "### Evidence" in r.answer
    chat = await make(tmp_path, [dd], llm=StubLLM(lambda p: json.dumps({"action": "final", "answer": "I can help with alerts."}))).handle("hello there", ADMIN)
    assert "I can help with alerts." in chat.answer


async def test_audit_log_records_without_secrets(tmp_path):
    a = make(tmp_path, [Fake("datadog", {"alerts": dd_alerts})], llm=Boom(), rag=Boom())
    await a.handle("show datadog alerts", ADMIN)
    lines = [json.loads(l) for l in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert {l["event"] for l in lines} >= {"query", "tool_call", "answer"} and next(l for l in lines if l["event"] == "tool_call")["tool"] == "datadog.alerts"


def test_validate_analysis_unit():
    out = validate_analysis({"observations": [{"text": "x", "evidence": ["E1", "E9"]}], "hypotheses": [{"text": "h", "evidence": ["E1"], "confidence": "high"}]}, {"E1"}, set(), True)
    assert out["observations"][0]["evidence"] == ["E1"] and out["hypotheses"][0]["confidence"] == "low"          # one citation => low, whatever the model claims
    two = validate_analysis({"hypotheses": [{"text": "h", "evidence": ["E1", "E2"], "confidence": "high"}]}, {"E1", "E2"}, set(), True)
    assert two["hypotheses"][0]["confidence"] == "medium"
    assert validate_analysis({"hypotheses": [{"text": "h", "evidence": ["E1"]}]}, {"E1"}, set(), False)["hypotheses"] == []


# ---------------- API
def client(tmp_path, auth=True):
    s = mk_settings(tmp_path, auth_disabled=not auth, api_keys=json.dumps({"adm": {"user": "a", "integrations": ["*"], "admin": True}, "view": {"user": "v", "integrations": ["jira"]}}))
    reg = Registry(s, {"datadog": Fake("datadog", {"alerts": dd_alerts}, s)})
    return TestClient(create_app(s, reg, StubLLM(available=False), rag=None))


def test_api_auth_chat_and_permissions(tmp_path):
    with client(tmp_path) as c:
        assert c.get("/health").json() == {"status": "ok"}
        assert c.post("/chat", json={"query": "show datadog alerts"}).status_code == 401
        assert c.post("/chat", json={"query": "show datadog alerts"}, headers={"X-API-Key": "bad"}).status_code == 401
        r = c.post("/chat", json={"query": "show datadog alerts today", "session_id": "s1"}, headers={"X-API-Key": "adm"}); assert r.status_code == 200
        j = r.json(); assert j["mode"] == "fast" and "Full alert name" in j["answer"] and j["session_id"] == "s1" and j["timings"]["total_ms"] >= 0
        assert "not configured or your API key is not permitted" in c.post("/chat", json={"query": "show datadog alerts"}, headers={"X-API-Key": "view"}).json()["answer"]
        assert c.post("/chat", json={"query": ""}, headers={"X-API-Key": "adm"}).status_code == 422
        assert c.post("/ingest", json={"kind": "rca", "title": "abc", "body": "x" * 20}, headers={"X-API-Key": "view"}).status_code == 403
        assert c.post("/ingest", json={"kind": "rca", "title": "abc", "body": "x" * 20}, headers={"X-API-Key": "adm"}).status_code == 503   # rag disabled in this fixture
        h = c.get("/health/integrations", headers={"X-API-Key": "adm"}).json(); assert h[0]["ok"] is True
        assert any("datadog.alerts" in t for t in c.get("/tools", headers={"X-API-Key": "adm"}).json()["tools"])
def test_integration_config_requires_admin_and_saves_without_exposing_secrets(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with client(tmp_path) as c:
        saved = c.post("/integrations/datadog/save", json={"values": {"DD_API_KEY": "api-secret", "DD_APP_KEY": "app-secret"}},
                       headers={"X-API-Key": "adm"})
        assert saved.status_code == 200
        assert saved.json() == {"integration": "datadog", "configured": True, "saved_fields": ["DD_API_KEY", "DD_APP_KEY"]}
        from dotenv import dotenv_values
        saved_env = dotenv_values(tmp_path / ".env")
        assert saved_env["DD_API_KEY"] == "api-secret" and saved_env["DD_APP_KEY"] == "app-secret"
        assert "api-secret" not in saved.text and "app-secret" not in saved.text
        assert c.post("/integrations/datadog/save", json={"values": {"DD_API_KEY": "ignored"}},
                      headers={"X-API-Key": "view"}).status_code == 403
        assert c.post("/integrations/datadog/test", json={"values": {"AWS_PROFILE": "wrong"}},
                      headers={"X-API-Key": "adm"}).status_code == 422


def test_integration_test_validates_temporary_settings_without_saving(tmp_path, monkeypatch):
    from app.integrations.datadog import Datadog

    async def ping(_):
        return "test connection ok"

    monkeypatch.setattr(Datadog, "_ping", ping)
    monkeypatch.chdir(tmp_path)
    with client(tmp_path) as c:
        tested = c.post("/integrations/datadog/test", json={"values": {"DD_API_KEY": "temporary", "DD_APP_KEY": "temporary"}},
                        headers={"X-API-Key": "adm"})
        assert tested.status_code == 200
        assert tested.json()["integration"] == "datadog"
        assert not (tmp_path / ".env").exists()
