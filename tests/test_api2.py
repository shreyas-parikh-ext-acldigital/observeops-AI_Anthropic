import json, time
import pytest
from fastapi.testclient import TestClient
from app.integrations.registry import Registry
from app.llm.router import LLMRouter
from app.main import create_app
from app.models import ToolResult
from app.rag.hybrid import HybridRAG
from app.rag.store import DocStore
from tests.helpers import Fake, StubLLM, mk_settings
from tests.test_agent2 import AWS_TOOLS, dd_tools, good_reply, ticket

KEYS = {"adm": {"user": "root", "integrations": ["*"], "admin": True}, "alice": {"user": "alice", "integrations": ["jira", "datadog", "aws"]}, "bob": {"user": "bob", "integrations": ["jira"], "scopes": ["project:OTHER"]}}
H = lambda k: {"X-API-Key": k}


def client(tmp_path, rag=True, llm=None):
    s = mk_settings(tmp_path, auth_disabled=False, api_keys=json.dumps(KEYS), service_map=json.dumps({"api-gateway": ["orders-lambda"]}))
    reg = Registry(s, {"datadog": Fake("datadog", dd_tools(), s), "aws": Fake("aws", AWS_TOOLS, s), "jira": Fake("jira", {"get_issue": lambda **k: ticket(), "search": lambda **k: ToolResult("jira.search")}, s)})
    return TestClient(create_app(s, reg, llm or StubLLM(good_reply), rag=HybridRAG(DocStore(tmp_path / "r.db")) if rag else None))


def wait_done(c, inv, key, timeout=5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = c.get(f"/investigations/{inv}", headers=H(key)).json()
        if d["status"] != "running": return d
        time.sleep(0.05)
    raise AssertionError("investigation did not finish")


def test_async_investigation_progress_evidence_timeline_and_report(tmp_path):
    with client(tmp_path) as c:
        r = c.post("/investigate", json={"query": "RCA for NOCOPS-1"}, headers=H("alice")); assert r.status_code == 202
        inv = r.json()["investigation_id"]; d = wait_done(c, inv, "alice")
        assert d["status"] == "done" and d["classification"] == "STRONGLY_SUPPORTED" and d["has_report"] and d["response"]["mode"] == "rca"
        stages = [p["stage"] for p in d["progress"]]; assert stages[0] == "queued" and "collecting evidence" in stages and "analysing" in stages and "done" == stages[-1]
        assert any(s.startswith("jira.get_issue") for s in stages) and all(p["t"] >= 0 for p in d["progress"])
        ev = c.get(f"/investigations/{inv}/evidence", headers=H("alice")).json(); assert len(ev) == d["evidence_count"] and ev[0]["evidence_id"] == "E1" and {"environment", "raw_reference", "collection_time"} <= set(ev[0])
        assert {e["source"] for e in c.get(f"/investigations/{inv}/evidence?source=aws", headers=H("alice")).json()} == {"aws"}
        assert c.get(f"/investigations/{inv}/timeline", headers=H("alice")).json()[0]["id"].startswith("E")
        rep = c.get(f"/investigations/{inv}/report.html", headers=H("alice"))
        assert rep.status_code == 200 and "attachment" in rep.headers["content-disposition"] and "default-src 'none'" in rep.headers["content-security-policy"] and rep.text.count("<section>") == 14
        assert c.get(f"/investigations/{inv}/report.md", headers=H("alice")).text.startswith("# Root Cause Analysis")
        assert c.get(f"/investigations/{inv}/report.pdf", headers=H("alice")).status_code == 404
        assert [x["id"] for x in c.get("/investigations", headers=H("alice")).json()] == [inv]


def test_investigations_are_private_to_their_owner_but_visible_to_admin(tmp_path):
    with client(tmp_path) as c:
        inv = c.post("/investigate", json={"query": "show datadog alerts"}, headers=H("alice")).json()["investigation_id"]; wait_done(c, inv, "alice")
        for path in ("", "/evidence", "/timeline", "/report.html"): assert c.get(f"/investigations/{inv}{path}", headers=H("bob")).status_code == 404
        assert c.get(f"/investigations/{inv}", headers=H("adm")).status_code == 200 and c.get("/investigations", headers=H("bob")).json() == []
        assert c.get(f"/investigations/{inv}", headers={}).status_code == 401
        assert c.get(f"/investigations/{inv}/report.html", headers=H("alice")).status_code == 404          # fast queries produce no report


def test_chat_returns_routing_quality_and_plan_metadata_and_metrics(tmp_path):
    with client(tmp_path) as c:
        j = c.post("/chat", json={"query": "Investigate NOCOPS-1"}, headers=H("alice")).json()
        assert j["investigation_id"] and j["llm"]["model"] == "stub-model" and j["llm"]["mode"] == "hybrid" and j["plan"]["depth"] == "standard" and any(q["check"] == "schema" for q in j["quality"])
        f = c.post("/chat", json={"query": "show datadog alerts today"}, headers=H("alice")).json(); assert f["llm"]["task"] == "lookup" and f["llm"]["model"] is None
        m = c.get("/metrics", headers=H("alice")).json(); assert m["fast"]["count"] == 1 and m["investigate"]["count"] == 1 and m["fast"]["total_ms"]["p95"] >= 0
        r = c.get("/routing", headers=H("alice")).json(); assert r["policy"]["llm_mode"] == "hybrid" and r["policy"]["cloud_data_policy"] == "redacted" and "rag" in r and "stub:stub-model" in r["usable"]


def test_versioned_chat_and_connector_capabilities_contract(tmp_path):
    with client(tmp_path) as c:
        response = c.post("/api/v1/chat", json={"query": "show datadog alerts today"}, headers=H("alice"))
        assert response.status_code == 200
        answer = response.json()
        assert answer["answer"] and answer["mode"] == "fast" and answer["intent"] == "LIST"
        assert answer["investigation_id"] and answer["evidence_count"] >= 0
        assert answer["provider"] is None and answer["model"] is None
        assert all({"name", "url", "details"} == set(source) for source in answer["sources"])
        assert "datadog.alerts" in answer["tools_used"]

        response = c.get("/api/v1/integrations", headers=H("alice"))
        assert response.status_code == 200
        integrations = response.json()["integrations"]
        assert {item["name"] for item in integrations} == {"datadog", "aws", "jira"}
        assert all({"name", "configured", "authentication", "operations"} == set(item) for item in integrations)
        datadog = next(item for item in integrations if item["name"] == "datadog")
        assert any(operation["name"] == "alerts" and operation["read_only"] for operation in datadog["operations"])
        assert c.get("/api/v1/integrations").status_code == 401


def test_rag_endpoints_enforce_document_permissions_and_admin_only_writes(tmp_path):
    with client(tmp_path) as c:
        body = {"kind": "rca", "title": "Payments timeout RCA", "body": "payments timeout caused by pool exhaustion", "acl": ["jira"], "scopes": ["project:NOCOPS"], "service": "payments"}
        assert c.post("/ingest", json=body, headers=H("alice")).status_code == 403
        i = c.post("/ingest", json=body, headers=H("adm")).json(); assert i["changed"] == 1
        assert c.post("/ingest", json=body, headers=H("adm")).json()["unchanged"] == 1                                   # incremental
        q = {"query": "payments timeout"}
        assert [h["title"] for h in c.post("/rag/search", json=q, headers=H("alice")).json()] == ["Payments timeout RCA"]
        assert c.post("/rag/search", json=q, headers=H("bob")).json() == []                                              # bob has jira but not project:NOCOPS
        assert c.post("/rag/search", json={**q, "service": "billing"}, headers=H("alice")).json() == []
        assert c.post("/rag/sync", json={}, headers=H("alice")).status_code == 403


def test_rag_disabled_is_reported_cleanly(tmp_path):
    with client(tmp_path, rag=False) as c:
        assert c.post("/rag/search", json={"query": "anything"}, headers=H("adm")).status_code == 503
        assert c.get("/routing", headers=H("adm")).json()["rag"] == {"enabled": False}


def test_invalid_llm_mode_fails_fast_with_clear_message(tmp_path):
    with pytest.raises(ValueError, match="LLM_MODE must be one of"): LLMRouter(mk_settings(tmp_path, llm_mode="turbo"))
