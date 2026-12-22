from __future__ import annotations
import asyncio, uuid
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.agent import Agent
from app.cache import TTLCache
from app.config import Settings, get_settings
from app.integrations.registry import Registry
from app.investigations import InvestigationStore
from app.metrics import Metrics
from app.llm.router import LLMRouter
from app.rag.hybrid import HybridRAG
from app.rag.store import DocStore
from app.rag.sync import sync_confluence, sync_jira
from app.security import AuditLog, Principal, current_principal, mask


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(default_factory=lambda: uuid.uuid4().hex, max_length=64)
    page: int = Field(1, ge=1, le=1000)
    page_size: int = Field(25, ge=5, le=200)
    deep: bool = False          # allow the LLM to request up to 3 extra read-only tool calls during investigations


class IngestRequest(BaseModel):
    kind: str = Field(pattern="^(incident|rca|runbook)$")
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=10, max_length=200_000)
    url: str = ""
    source: str = ""
    acl: list[str] | None = None            # integrations a user must be permitted to use to see this document (default: public to authenticated users)
    scopes: list[str] | None = None         # e.g. ["project:NOCOPS"]
    service: str | None = None


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    k: int = Field(8, ge=1, le=30)
    kinds: list[str] | None = None
    service: str | None = None
    source: str | None = None


class SyncRequest(BaseModel):
    sources: list[str] = ["jira", "confluence"]
    limit: int = Field(50, ge=1, le=200)


def build_rag(settings: Settings) -> HybridRAG | None:
    if not settings.rag_enabled: return None
    from pathlib import Path
    store = DocStore(Path(settings.data_dir) / "observeops.db")
    try:
        from app.rag.vectors import VectorIndex, make_client, make_embedder
        return HybridRAG(store, VectorIndex(make_client(settings), make_embedder(settings), store), settings.rag_rerank)
    except Exception as e:                       # vector layer failed -> keyword-only, reported by /health/rag
        rag = HybridRAG(store, None, settings.rag_rerank); rag.vector_error = f"{type(e).__name__}: {mask(e)}"; return rag


def create_app(settings: Settings | None = None, registry: Registry | None = None, llm: LLMRouter | None = None, rag: HybridRAG | None | str = "auto") -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.audit = AuditLog(f"{settings.data_dir}/audit.jsonl")
        app.state.registry = registry or Registry(settings)
        app.state.llm = llm or LLMRouter(settings)
        app.state.rag = (await asyncio.to_thread(build_rag, settings)) if rag == "auto" else rag
        app.state.invs, app.state.metrics, app.state.jobs = InvestigationStore(settings.data_dir), Metrics(), set()
        app.state.agent = Agent(settings, app.state.registry, app.state.llm, app.state.rag, app.state.audit, TTLCache(settings.cache_ttl), app.state.invs, app.state.metrics)
        verify = asyncio.create_task(app.state.llm.verify())      # don't block startup on model discovery
        yield
        verify.cancel()
        await app.state.registry.aclose(); await app.state.llm.aclose()

    app = FastAPI(title="ObserveOps AI", version="2.0.0", lifespan=lifespan)

    @app.exception_handler(Exception)
    async def _err(_: Request, exc: Exception):
        return JSONResponse({"detail": mask(f"{type(exc).__name__}: {exc}")}, status_code=500)

    @app.get("/health")
    async def health(): return {"status": "ok"}

    @app.get("/health/integrations")
    async def health_integrations(request: Request, p: Principal = Depends(current_principal)):
        res = await request.app.state.registry.validate_all()
        return [r for r in res if p.allows(r["integration"])]

    @app.get("/health/llm")
    async def health_llm(request: Request, refresh: bool = False, p: Principal = Depends(current_principal)):
        if refresh: await request.app.state.llm.verify()
        return request.app.state.llm.health()

    @app.get("/health/rag")
    async def health_rag(request: Request, p: Principal = Depends(current_principal)):
        r = request.app.state.rag
        return r.status() if r else {"enabled": False}

    @app.get("/tools")
    async def tools(request: Request, p: Principal = Depends(current_principal)):
        return {"tools": request.app.state.registry.catalog(p).splitlines()}

    @app.post("/chat")
    async def chat(body: ChatRequest, request: Request, p: Principal = Depends(current_principal)):
        r = await request.app.state.agent.handle(body.query, p, body.session_id, body.page, body.page_size, body.deep)
        return {**r.dict(), "session_id": body.session_id}

    @app.post("/investigate", status_code=202)
    async def investigate(body: ChatRequest, request: Request, p: Principal = Depends(current_principal)):
        """Starts the request in the background and returns immediately; poll GET /investigations/{id} for live progress."""
        st = request.app.state; rec = st.invs.new(p.user, body.session_id, body.query); rec.step("queued")
        async def job():
            try: await st.agent.handle(body.query, p, body.session_id, body.page, body.page_size, body.deep, record=rec)
            except Exception as e: rec.status = "failed"; rec.response = {"answer": f"Investigation failed: {mask(e)[:300]}", "mode": "error"}
        t = asyncio.create_task(job()); st.jobs.add(t); t.add_done_callback(st.jobs.discard)
        return {"investigation_id": rec.id, "session_id": body.session_id}

    def _rec(request: Request, inv_id: str, p: Principal):
        r = request.app.state.invs.get(inv_id, p)
        if not r: raise HTTPException(404, "Investigation not found")           # also returned for other users' investigations
        return r

    @app.get("/investigations")
    async def list_investigations(request: Request, p: Principal = Depends(current_principal)):
        return [{k: v for k, v in r.public().items() if k not in ("response", "progress")} for r in request.app.state.invs.list_for(p)]

    @app.get("/investigations/{inv_id}")
    async def get_investigation(inv_id: str, request: Request, p: Principal = Depends(current_principal)):
        return _rec(request, inv_id, p).public()

    @app.get("/investigations/{inv_id}/evidence")
    async def get_evidence(inv_id: str, request: Request, source: str | None = None, severity: str | None = None, p: Principal = Depends(current_principal)):
        ev = _rec(request, inv_id, p).evidence
        return [e for e in ev if (not source or e["source"] == source) and (not severity or e["severity"] == severity)]

    @app.get("/investigations/{inv_id}/timeline")
    async def get_timeline(inv_id: str, request: Request, p: Principal = Depends(current_principal)):
        return _rec(request, inv_id, p).timeline

    @app.get("/investigations/{inv_id}/report.{fmt}")
    async def get_report(inv_id: str, fmt: str, request: Request, p: Principal = Depends(current_principal)):
        r = _rec(request, inv_id, p)
        body = {"html": r.report_html, "md": r.report_md}.get(fmt)
        if not body: raise HTTPException(404, "No report for this investigation (reports are produced for investigation/RCA requests)")
        return Response(body, media_type="text/html" if fmt == "html" else "text/markdown", headers={
            "Content-Disposition": f'attachment; filename="observeops-{r.id}.{fmt}"', "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"})

    @app.get("/routing")
    async def routing(request: Request, p: Principal = Depends(current_principal)):
        st = request.app.state; h = st.llm.health()
        return {**h, "policy": {"llm_mode": h["mode"], "allow_paid": settings.allow_paid, "gemini_tier": settings.gemini_tier, "cloud_data_policy": settings.cloud_data_policy,
                                "cloud_blocked_sources": sorted(settings.blocked_sources()), "quality_judge": settings.quality_judge}, "rag": st.rag.status() if st.rag else {"enabled": False}}

    @app.get("/metrics")
    async def metrics(request: Request, p: Principal = Depends(current_principal)):
        return request.app.state.metrics.summary()

    @app.post("/rag/search")
    async def rag_search(body: SearchRequest, request: Request, p: Principal = Depends(current_principal)):
        rag = request.app.state.rag
        if not rag: raise HTTPException(503, "RAG is disabled")
        hits = await rag.search(body.query, body.kinds, body.k, principal=p, service=body.service, source=body.source)
        return [{"id": h.doc_id, "kind": h.kind, "title": h.title, "snippet": h.snippet, "url": h.url, "score": h.score, "via": h.via, **h.meta} for h in hits]

    @app.post("/rag/sync")
    async def rag_sync(body: SyncRequest, request: Request, p: Principal = Depends(current_principal)):
        if not p.admin: raise HTTPException(403, "Sync requires an admin API key")
        st = request.app.state
        if not st.rag: raise HTTPException(503, "RAG is disabled")
        out = []
        if "jira" in body.sources: out.append(await sync_jira(st.registry, st.rag, p, settings, st.audit, body.limit))
        if "confluence" in body.sources: out.append(await sync_confluence(st.registry, st.rag, p, settings, st.audit, body.limit))
        st.audit.write(event="rag_sync", user=p.user, result=out)
        return out

    @app.post("/ingest")
    async def ingest(body: IngestRequest, request: Request, p: Principal = Depends(current_principal)):
        if not p.admin: raise HTTPException(403, "Ingest requires an admin API key")
        rag = request.app.state.rag
        if not rag: raise HTTPException(503, "RAG is disabled")
        ids = await rag.add(body.kind, body.title, body.body, body.source, body.url, acl=body.acl, scopes=body.scopes, service=body.service)
        request.app.state.audit.write(event="ingest", user=p.user, kind=body.kind, title=body.title, chunks=len(ids), changed=ids.changed)
        return {"chunks": len(ids), "ids": list(ids), "changed": ids.changed, "unchanged": ids.skipped}

    return app


def app_factory() -> FastAPI:         # uvicorn app.main:app_factory --factory
    return create_app()
