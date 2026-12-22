import json
from datetime import datetime, timedelta, timezone
import httpx, pytest
from qdrant_client import QdrantClient
from app.config import Settings
from app.correlation import EvidenceStore, correlate, evidence_sufficiency, signature
from app.llm.router import LLMRouter, LLMUnavailable
from app.models import Evidence
from app.rag.hybrid import HybridRAG, chunk
from app.rag.store import DocStore
from app.rag.vectors import HashingEmbedder, VectorIndex
from tests.helpers import mk_settings, transport

T0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
def ev(src, secs, msg, svc=None, sev="error", kind="alert", **ids): return Evidence(src, kind, msg, T0 + timedelta(seconds=secs), svc, sev, ids)


def test_correlation_clusters_ids_patterns_dependencies():
    s = EvidenceStore()
    items = s.add([ev("aws", 0, "apigw 5XXError=14", "api-gateway", kind="metric_anomaly"), ev("datadog", 40, "Orders error 500 id 1234", "orders-lambda", kind="log", request_id="r-9"),
                   ev("datadog", 60, "Orders error 500 id 9999", "orders-lambda", kind="log"), ev("aws", 90, "orders lambda errors", "orders-lambda", kind="log", request_id="r-9"),
                   ev("grafana", 5000, "unrelated alert", "other"), ev("jira", 10, "ticket", kind="ticket", sev="error")])
    rep = correlate(items, {"api-gateway": ["orders-lambda"]}, window_s=300)
    assert len(rep.clusters) == 1 and set(rep.clusters[0].sources) == {"aws", "datadog"} and "grafana" not in rep.clusters[0].sources
    assert rep.id_links[0]["value"] == "r-9" and set(rep.id_links[0]["sources"]) == {"aws", "datadog"}
    assert rep.patterns[0]["count"] >= 2 and signature("Orders error 500 id 1234") == signature("Orders error 500 id 9999")
    d = rep.dependencies[0]; assert (d["upstream"], d["downstream"], d["lag_s"]) == ("api-gateway", "orders-lambda", 40.0)
    assert all("cause" not in f.text.lower() or "not" in f.text.lower() for f in rep.findings)       # never asserts causation
    ok, _ = evidence_sufficiency(rep, 3); assert ok
    assert evidence_sufficiency(rep, 1)[0] is False
    assert evidence_sufficiency(correlate(items[:1]), 2)[0] is False


def test_dependency_order_reversed_is_flagged():
    items = EvidenceStore().add([ev("aws", 0, "lambda err", "orders-lambda"), ev("datadog", 30, "gw 5xx", "api-gateway")])
    assert "does not fit" in correlate(items, {"api-gateway": ["orders-lambda"]}).dependencies[0]["note"]


class OtherEmb(HashingEmbedder):
    def __init__(self): super().__init__(); self.id = "other-v2"


async def test_hybrid_rag_and_reindex_on_embedder_change(tmp_path):
    st = DocStore(tmp_path / "d.db"); qc = QdrantClient(path=str(tmp_path / "q"))
    rag = HybridRAG(st, VectorIndex(qc, HashingEmbedder(), st))
    await rag.add("rca", "OTA contractor mapping failure", "Mapping job failed: supplier ID was null after schema migration.\n\nFix: backfill supplier IDs.")
    await rag.add("runbook", "Lambda throttling", "Raise reserved concurrency when throttles exceed the threshold.")
    await rag.add("rca", "Payment gateway timeout", "Upstream PSP timeouts caused checkout failures.")
    hits = await rag.search("similar OTA contractor mapping failures", k=3)
    assert hits[0].title == "OTA contractor mapping failure" and "keyword" in hits[0].via and "semantic" in hits[0].via
    assert [h.title for h in await rag.search("lambda throttles", kinds=["rca"])] == []          # kind filter applies to both indexes
    assert await rag.search("!!! ???") == []
    # embedder changes -> vectors rebuilt from SQLite, nothing lost
    idx2 = VectorIndex(qc, OtherEmb(), st); rag2 = HybridRAG(st, idx2)
    assert st.get_meta("embedder").startswith("other-v2") and (await rag2.search("payment timeout", k=1))[0].title == "Payment gateway timeout"
    assert rag2.status()["documents"] >= 3 and chunk("a\n\n" + "b" * 3000)[0] == "a"


async def test_rag_degrades_to_keyword_only(tmp_path):
    class BrokenIdx:
        def search(self, *a): raise RuntimeError("qdrant down")
        def upsert_many(self, *a): raise RuntimeError("qdrant down")
    rag = HybridRAG(DocStore(tmp_path / "d.db"), BrokenIdx())
    await rag.add("runbook", "Restart mapper", "restart the mapper service safely")
    h = (await rag.search("mapper restart"))[0]; assert "keyword" in h.via and "semantic" not in h.via and rag.status()["degraded"] is True


# ---------------- LLM router
def gem_models(*names): return {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]} for n in names]}
def gem_ok(text="hi"): return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


async def test_router_verify_demotes_missing_and_falls_back_on_404(tmp_path):
    s = mk_settings(tmp_path, GEMINI_API_KEY="k", gemini_models="g-missing,g-404,g-good", ollama_models="qwen2.5:3b")
    t = transport({"/v1beta/models/g-404:generateContent": httpx.Response(404, json={}), "/v1beta/models/g-good:generateContent": gem_ok("answer"),
                   "/v1beta/models": gem_models("g-404", "g-good"), "/api/tags": {"models": []}})
    r = LLMRouter(s, t); rep = await r.verify()
    assert rep["gemini"]["models"]["g-missing"]["available"] is False and rep["gemini"]["models"]["g-good"]["available"] is True
    assert rep["ollama"]["models"]["qwen2.5:3b"]["reason"].startswith("not pulled")
    out = await r.generate("sys", "p")
    assert (out.provider, out.model, out.text) == ("gemini", "g-good", "answer") and r.state[("gemini", "g-404")].available is False   # runtime demotion
    assert [m for _, m in r.chain()] == ["g-good"]
    assert "gemini:g-good" in r.health()["usable"] and "x-goog-api-key" in t.seen[0].headers and "k" not in str(t.seen[0].url)


async def test_router_ollama_fallback_order_and_retry(tmp_path):
    calls = []
    def chat(req):
        m = json.loads(req.content)["model"]; calls.append(m)
        if m == "llama3.1:8b" and calls.count(m) == 1: return httpx.Response(503)       # transient -> retried
        return httpx.Response(200, json={"message": {"content": f"from {m}"}})
    s = mk_settings(tmp_path, llm_retries=1)
    async def nosleep(_): ...
    r = LLMRouter(s, transport({"/api/chat": chat}), sleep=nosleep)
    assert [m for _, m in r.chain("complex")] == ["llama3.1:8b", "qwen2.5:7b", "qwen2.5:3b"]       # no Gemini key configured => local only; largest first
    assert [m for _, m in r.chain("simple")][0] == "qwen2.5:3b"
    assert (await r.generate("s", "p")).text == "from llama3.1:8b" and calls == ["llama3.1:8b", "llama3.1:8b"]


async def test_router_all_fail_and_circuit_breaker(tmp_path):
    s = mk_settings(tmp_path, ollama_models="qwen2.5:3b", llm_retries=0, llm_cooldown=30)
    r = LLMRouter(s, transport({"/api/chat": httpx.Response(400, json={"error": "bad"})}))
    for _ in range(3):
        with pytest.raises(LLMUnavailable): await r.generate("s", "p")
    assert r.chain() == [] and r.any_available() is False                      # 3 consecutive failures -> cooling down
