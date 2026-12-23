import json, httpx, pytest
from qdrant_client import QdrantClient
from app.config import Settings
from app.integrations.confluence import Confluence
from app.integrations.registry import Registry
from app.models import Evidence, ToolResult
from app.rag.hybrid import HybridRAG, allowed
from app.rag.store import DocStore
from app.rag.sync import sync_confluence, sync_jira
from app.rag.vectors import CachedEmbedder, EmbeddingError, HashingEmbedder, OllamaEmbedder, VectorIndex, make_embedder
from app.security import AuditLog, Principal
from tests.helpers import Fake, mk_settings, transport


def ollama_transport(dim=8, digest="abc123def456xyz", embed_calls=None, models=("nomic-embed-text:latest",)):
    def embed(req):
        inputs = json.loads(req.content)["input"]
        if embed_calls is not None: embed_calls.append(len(inputs))
        return {"embeddings": [[(hash((t, i)) % 97) / 97 for i in range(dim)] for t in inputs]}
    return transport({"/api/tags": {"models": [{"name": m, "digest": digest} for m in models]}, "/api/embed": embed})


def test_ollama_embedder_validates_batches_and_versions():
    calls = []; e = OllamaEmbedder("http://o", "nomic-embed-text", ollama_transport(embed_calls=calls))
    assert e.dim == 8 and e.id == "ollama:nomic-embed-text@abc123def456" and e.provider == "ollama"
    calls.clear(); assert len(e.embed([f"t{i}" for i in range(70)])) == 70 and calls == [32, 32, 6]          # batched
    with pytest.raises(EmbeddingError, match="not pulled"): OllamaEmbedder("http://o", "other-model", ollama_transport())
    with pytest.raises(EmbeddingError, match="unreachable"): OllamaEmbedder("http://o", "m", transport({"/api/tags": httpx.Response(500)}))
    changed = ollama_transport(digest="zzz999000111"); assert OllamaEmbedder("http://o", "nomic-embed-text", changed).id.endswith("@zzz999000111")   # re-pulled model => new id


def test_cache_avoids_recomputation_and_checks_dimension():
    calls = []; c = CachedEmbedder(OllamaEmbedder("http://o", "nomic-embed-text", ollama_transport(embed_calls=calls)))
    calls.clear(); c.embed(["a", "b"]); c.embed(["a", "b", "c"])
    assert calls == [2, 1] and c.hits == 2
    class Bad(HashingEmbedder):
        def embed(self, texts): return [[0.0] * 3 for _ in texts]
    with pytest.raises(EmbeddingError): CachedEmbedder(Bad()).embed(["x"])


def test_make_embedder_provider_selection_and_fallback(tmp_path):
    s = mk_settings(tmp_path, EMBED_PROVIDER="ollama")
    assert make_embedder(s, ollama_transport()).provider == "ollama"
    assert make_embedder(s, transport({"/api/tags": httpx.Response(500)})).provider == "hashing"           # flagged fallback
    with pytest.raises(EmbeddingError): make_embedder(mk_settings(tmp_path, EMBED_PROVIDER="ollama", embed_allow_hash_fallback=False), transport({"/api/tags": httpx.Response(500)}))
    with pytest.raises(EmbeddingError): make_embedder(mk_settings(tmp_path, EMBED_PROVIDER="nope", embed_allow_hash_fallback=False))
    fb = make_embedder(mk_settings(tmp_path, EMBED_PROVIDER="fastembed")); assert fb.degraded is True or fb.provider == "fastembed"


async def test_switching_embed_provider_never_mixes_vectors(tmp_path):
    st, qc = DocStore(tmp_path / "d.db"), QdrantClient(path=str(tmp_path / "q"))
    A, B = HashingEmbedder(), CachedEmbedder(OllamaEmbedder("http://o", "nomic-embed-text", ollama_transport(dim=8)))
    ia = VectorIndex(qc, A, st); rag = HybridRAG(st, ia)
    await rag.add("rca", "Lambda timeout RCA", "Lambda timed out because the downstream DB pool was exhausted")
    ib = VectorIndex(qc, B, st); rag.index = ib                                           # switch EMBED_PROVIDER: new collection, backfilled from SQLite
    names = {c["name"]: c for c in ib.collections()}
    assert len(names) == 2 and ia.coll != ib.coll and all(c["points"] == 1 for c in names.values())
    assert qc.get_collection(ia.coll).config.params.vectors.size == 384 and qc.get_collection(ib.coll).config.params.vectors.size == 8   # no mixing possible
    await rag.add("runbook", "Restart pool", "Increase DB pool size and restart workers")                # indexed only into the ACTIVE collection
    assert {c["name"]: c["points"] for c in ib.collections()} == {ia.coll: 1, ib.coll: 2}
    assert (await rag.search("lambda timeout db pool"))[0].title == "Lambda timeout RCA" and "semantic" in (await rag.search("lambda timeout db pool"))[0].via
    ia2 = VectorIndex(qc, A, st)                                                         # switch back: only the missing doc is backfilled
    assert {c["name"]: c["points"] for c in ia2.collections()} == {ia.coll: 2, ib.coll: 2}
    assert ia2.purge_inactive() == [ib.coll] and [c["name"] for c in ia2.collections()] == [ia.coll]
    assert rag.status()["provider"] in ("ollama", "hashing")


async def test_incremental_indexing_skips_unchanged(tmp_path):
    calls = []; emb = CachedEmbedder(OllamaEmbedder("http://o", "nomic-embed-text", ollama_transport(embed_calls=calls)))
    st = DocStore(tmp_path / "d.db"); rag = HybridRAG(st, VectorIndex(QdrantClient(path=str(tmp_path / "q")), emb, st)); calls.clear()
    a = await rag.add("runbook", "Runbook A", "step one restart the worker", doc_id="rb:a"); assert (a.changed, a.skipped) == (1, 0) and sum(calls) == 1
    b = await rag.add("runbook", "Runbook A", "step one restart the worker", doc_id="rb:a"); assert (b.changed, b.skipped) == (0, 1) and sum(calls) == 1      # no re-embedding
    c = await rag.add("runbook", "Runbook A", "step one restart the worker then verify", doc_id="rb:a"); assert c.changed == 1 and sum(calls) == 2


async def test_document_level_permissions_and_filters(tmp_path):
    rag = HybridRAG(DocStore(tmp_path / "d.db"))
    await rag.add("incident", "NOCOPS-1 payments timeout", "payments timeout incident details", source="jira", acl=["jira"], scopes=["project:NOCOPS"], service="payments")
    await rag.add("runbook", "Payments timeout runbook", "payments timeout restart procedure", source="confluence", acl=["confluence"], scopes=["space:OPS"], service="payments")
    await rag.add("incident", "SEC-9 payments timeout secret", "payments timeout in security project", source="jira", acl=["jira"], scopes=["project:SEC"], service="payments")
    await rag.add("conversation", "my chat payments timeout", "payments timeout private chat", meta={"user": "alice"}, acl=[])
    titles = lambda hs: {h.title for h in hs}
    admin = Principal("root", ["*"], True)
    assert titles(await rag.search("payments timeout", k=10, principal=admin)) == {"NOCOPS-1 payments timeout", "Payments timeout runbook", "SEC-9 payments timeout secret"}   # admin: all but others' private chats
    ops = Principal("bob", ["jira", "confluence"], False, ["project:NOCOPS", "space:OPS"])
    assert titles(await rag.search("payments timeout", k=10, principal=ops)) == {"NOCOPS-1 payments timeout", "Payments timeout runbook"}      # SEC project + alice's chat hidden
    assert titles(await rag.search("payments timeout", k=10, principal=Principal("c", ["datadog"], False))) == set()                           # no jira/confluence access
    assert titles(await rag.search("payments timeout", k=10, principal=Principal("alice", ["*"], False))) >= {"my chat payments timeout"}
    assert titles(await rag.search("payments timeout", k=10, principal=ops, source="confluence")) == {"Payments timeout runbook"}
    assert titles(await rag.search("payments timeout", k=10, principal=ops, service="billing")) == set()
    assert allowed({}, None) and not allowed({"acl": ["jira"]}, Principal("x", ["aws"]))


async def test_reranker_prefers_exact_error_tokens_and_runbooks(tmp_path):
    rag = HybridRAG(DocStore(tmp_path / "d.db"))
    await rag.add("incident", "Gateway issue", "api gateway errors seen with elevated latency across regions")
    await rag.add("rca", "API Gateway 502 spike", "api gateway returned 502 because the lambda authorizer timed out")
    top = (await rag.search("api gateway 502 errors", k=2))[0]; assert top.title == "API Gateway 502 spike" and "rerank" in top.via
    plain = HybridRAG(rag.store, None, rerank_enabled=False); assert "rerank" not in (await plain.search("api gateway 502 errors", k=1))[0].via


def issue(key, status="Done", desc="payments timeouts", comments=("Root cause was pool exhaustion; fixed by resize",)):
    ev = [Evidence("jira", "ticket", f"{key}: {desc}", url=f"https://j/browse/{key}", data={"status": status, "key": key})] + [Evidence("jira", "message", c) for c in comments]
    return ToolResult("jira.get_issue", ["Field", "Value"], [], key, ev)


async def test_jira_incremental_sync_with_permissions(tmp_path):
    s = mk_settings(tmp_path); st = DocStore(tmp_path / "d.db"); rag = HybridRAG(st)
    listing = lambda **k: ToolResult("jira.search", ["Key", "Summary", "Link"], [{"Key": "NOCOPS-5", "Summary": "payments timeout", "Link": "https://j/browse/NOCOPS-5"}, {"Key": "NOCOPS-6", "Summary": "other", "Link": "x"}], "2")
    jira = Fake("jira", {"search": listing, "get_issue": lambda key, **k: issue(key)}, s)
    reg = Registry(s, {"jira": jira}); adm = Principal("root", ["*"], True)
    r1 = await sync_jira(reg, rag, adm, s, AuditLog(tmp_path / "a.jsonl")); assert (r1["seen"], r1["indexed"], r1["unchanged"]) == (2, 2, 0) and st.get_meta("sync:jira:last")
    r2 = await sync_jira(reg, rag, adm, s); assert (r2["indexed"], r2["unchanged"]) == (0, 2)                  # nothing re-embedded
    searches = [c[1]["jql"] for c in jira.calls if c[0] == "search"]
    assert "updated >=" not in searches[0] and "updated >=" in searches[1] and searches[1].endswith("ORDER BY updated DESC")      # 2nd run is incremental
    h = (await rag.search("payments timeout pool exhaustion", principal=Principal("p", ["jira"], False, ["project:NOCOPS"])))[0]
    assert h.url == "https://j/browse/NOCOPS-5" and h.doc_id.startswith("jira:NOCOPS-5") and h.kind == "incident"
    assert "pool exhaustion" in " ".join(x.snippet.lower() for x in await rag.search("pool exhaustion", k=5))                    # resolution comment was indexed
    assert await rag.search("payments", principal=Principal("p", ["jira"], False, ["project:OTHER"])) == []


async def test_confluence_get_page_and_sync(tmp_path):
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
    s = mk_settings(tmp_path, JIRA_BASE_URL="https://x.atlassian.net", JIRA_EMAIL="e", JIRA_API_TOKEN="t")
=======
    s = mk_settings(tmp_path, CONFLUENCE_BASE_URL="https://x.atlassian.net/wiki", CONFLUENCE_EMAIL="e", CONFLUENCE_API_TOKEN="t")
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    s = mk_settings(tmp_path, JIRA_BASE_URL="https://x.atlassian.net", JIRA_EMAIL="e", JIRA_API_TOKEN="t")
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    s = mk_settings(tmp_path, CONFLUENCE_BASE_URL="https://x.atlassian.net/wiki", CONFLUENCE_EMAIL="e", CONFLUENCE_API_TOKEN="t")
=======
    s = mk_settings(tmp_path, JIRA_BASE_URL="https://x.atlassian.net", JIRA_EMAIL="e", JIRA_API_TOKEN="t")
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    t = transport({"/wiki/rest/api/search": {"results": [{"content": {"id": "42"}, "title": "API Gateway 5xx runbook", "url": "/spaces/OPS/pages/42/rb", "excerpt": "x", "lastModified": "2026-12-01T00:00:00Z"}]},
                   "/wiki/rest/api/content/42": {"title": "API Gateway 5xx runbook", "body": {"storage": {"value": "<h1>Steps</h1><p>Check the <b>Lambda</b> authorizer &amp; restart.</p>"}}, "version": {"number": 3}, "space": {"key": "OPS"}, "_links": {"webui": "/spaces/OPS/pages/42/rb"}}})
    reg = Registry(s, {"confluence": Confluence(s, t)}); rag = HybridRAG(DocStore(tmp_path / "d.db"))
    out = await sync_confluence(reg, rag, Principal("root", ["*"], True), s); assert out["indexed"] == 1
    assert (await sync_confluence(reg, rag, Principal("root", ["*"], True), s))["unchanged"] == 1
    h = (await rag.search("api gateway 5xx runbook", principal=Principal("u", ["confluence"], False, ["space:OPS"])))[0]
    assert h.kind == "runbook" and h.url.endswith("/wiki/spaces/OPS/pages/42/rb") and "authorizer & restart" in (await rag.search("authorizer"))[0].snippet
