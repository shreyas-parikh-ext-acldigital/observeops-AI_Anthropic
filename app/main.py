from __future__ import annotations

import asyncio, json, uuid
from contextlib import asynccontextmanager
from pathlib import Path
from dotenv import set_key
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, SecretStr

from app.agent import Agent
from app.cache import TTLCache
from app.config import Settings, get_settings
from app.integrations.registry import ALL, Registry
from app.investigations import InvestigationStore, PostgresInvestigationStore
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


class CompatibleChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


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



class IntegrationConfigRequest(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)


INTEGRATION_CONFIG_FIELDS = {
    "datadog": {"DD_API_KEY": "dd_api_key", "DD_APP_KEY": "dd_app_key", "DD_SITE": "dd_site"},
    "jira": {"JIRA_BASE_URL": "jira_base_url", "JIRA_EMAIL": "jira_email", "JIRA_API_TOKEN": "jira_api_token"},
    "confluence": {"CONFLUENCE_BASE_URL": "confluence_base_url", "CONFLUENCE_EMAIL": "confluence_email",
                   "CONFLUENCE_API_TOKEN": "confluence_api_token"},
    "grafana": {"GRAFANA_URL": "grafana_url", "GRAFANA_TOKEN": "grafana_token"},
    "twilio": {"TWILIO_ACCOUNT_SID": "twilio_account_sid", "TWILIO_AUTH_TOKEN": "twilio_auth_token"},
    "aws": {"AWS_AUTH_METHOD": "aws_auth_method", "AWS_PROFILE": "aws_profile",
            "AWS_DEFAULT_REGION": "aws_region", "AWS_ACCESS_KEY_ID": "aws_access_key_id",
            "AWS_SECRET_ACCESS_KEY": "aws_secret_access_key", "AWS_SESSION_TOKEN": "aws_session_token",
            "AWS_ROLE_ARN": "aws_role_arn", "AWS_EXTERNAL_ID": "aws_external_id"},
    "azure": {"AZURE_TENANT_ID": "azure_tenant_id", "AZURE_CLIENT_ID": "azure_client_id",
              "AZURE_CLIENT_SECRET": "azure_client_secret", "AZURE_SUBSCRIPTION_ID": "azure_subscription_id",
              "AZURE_LOG_ANALYTICS_WORKSPACE_ID": "azure_log_workspace_id"},
    "mongodb": {"MONGO_URI": "mongo_uri", "MONGO_ALLOWED": "mongo_allowed"},
    "kubernetes": {"OBSERVEOPS_K8S_ENABLED": "k8s_enabled", "OBSERVEOPS_K8S_NAMESPACES": "k8s_namespaces"},
}
INTEGRATION_SECRET_FIELDS = {
    "dd_api_key", "dd_app_key", "jira_api_token", "confluence_api_token", "grafana_token",
    "twilio_auth_token", "aws_secret_access_key", "aws_session_token",
    "azure_client_secret", "mongo_uri",
}


def _integration_settings(settings: Settings, name: str, values: dict[str, str]) -> tuple[Settings, dict[str, str]]:
    fields = INTEGRATION_CONFIG_FIELDS.get(name)
    if fields is None:
        raise HTTPException(404, "Unknown integration")
    unknown = set(values) - fields.keys()
    if unknown:
        raise HTTPException(422, f"Unsupported setting(s) for {name}: {', '.join(sorted(unknown))}")
    updates, saved = {}, {}
    for env_name, value in values.items():
        if value == "":
            continue
        key = fields[env_name]
        if key in INTEGRATION_SECRET_FIELDS:
            updates[key] = SecretStr(value)
        elif key == "k8s_enabled":
            normalized = value.strip().lower()
            if normalized not in ("true", "false"):
                raise HTTPException(422, "K8S_ENABLED must be true or false")
            updates[key] = normalized == "true"
            value = normalized
        elif key == "aws_auth_method":
            value = value.strip().lower()
            if value not in ("auto", "profile", "keys", "default"):
                raise HTTPException(422, "AWS_AUTH_METHOD must be auto, profile, keys, or default")
            updates[key] = value
        elif key == "mongo_allowed":
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as e:
                raise HTTPException(422, "MONGO_ALLOWED must be a JSON object mapping database names to collection lists") from e
            if not isinstance(parsed, dict) or any(not isinstance(db, str) or not isinstance(cols, list) or
                                                   any(not isinstance(col, str) for col in cols) for db, cols in parsed.items()):
                raise HTTPException(422, "MONGO_ALLOWED must be a JSON object mapping database names to collection lists")
            updates[key] = value
        else:
            value = value.strip()
            updates[key] = value
        saved[env_name] = value
    return settings.model_copy(update=updates), saved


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
        app.state.queue = None
        persistent_store = None
        verify = None
        try:
            if settings.job_queue_enabled:
                if not settings.database_url:
                    raise RuntimeError("JOB_QUEUE_ENABLED requires DATABASE_URL")
                persistent_store = PostgresInvestigationStore(settings.data_dir, settings.database_url.get_secret_value())
                await asyncio.to_thread(persistent_store.initialize)
                from arq import create_pool
                from arq.connections import RedisSettings

                app.state.queue = await create_pool(RedisSettings.from_dsn(settings.redis_url))
                app.state.invs = persistent_store
            app.state.agent = Agent(settings, app.state.registry, app.state.llm, app.state.rag, app.state.audit, TTLCache(settings.cache_ttl), app.state.invs, app.state.metrics)
            verify = asyncio.create_task(app.state.llm.verify())      # don't block startup on model discovery
            yield
        finally:
            if verify:
                verify.cancel()
            if app.state.queue is not None:
                await app.state.queue.aclose()
            if persistent_store is not None:
                await asyncio.to_thread(persistent_store.close)
            await app.state.registry.aclose()
            await app.state.llm.aclose()

    app = FastAPI(title="ObserveOps AI", version="2.0.0", lifespan=lifespan)
    if settings.otel_enabled:
        from app.observability import instrument_fastapi

        instrument_fastapi(app, settings)

    @app.exception_handler(Exception)
    async def _err(_: Request, exc: Exception):
        return JSONResponse({"detail": mask(f"{type(exc).__name__}: {exc}")}, status_code=500)

    @app.get("/health")
    async def health(): return {"status": "ok"}

    @app.get("/health/integrations")
    async def health_integrations(request: Request, p: Principal = Depends(current_principal)):
        res = await request.app.state.registry.validate_all()
        return [r for r in res if p.allows(r["integration"])]


    @app.post("/integrations/{name}/test")
    async def test_integration(name: str, body: IntegrationConfigRequest, request: Request,
                               p: Principal = Depends(current_principal)):
        if not p.admin: raise HTTPException(403, "Admin permission required to test integration settings")
        test_settings, _ = _integration_settings(request.app.state.settings, name, body.values)
        integration_type = next((cls for cls in ALL if cls.name == name), None)
        if integration_type is None: raise HTTPException(404, "Unknown integration")
        integration = integration_type(test_settings)
        try:
            return await integration.validate()
        finally:
            await integration.aclose()

    @app.post("/integrations/{name}/save")
    async def save_integration(name: str, body: IntegrationConfigRequest, request: Request,
                               p: Principal = Depends(current_principal)):
        if not p.admin: raise HTTPException(403, "Admin permission required to save integration settings")
        new_settings, saved = _integration_settings(request.app.state.settings, name, body.values)
        if not saved: raise HTTPException(422, "Enter at least one setting to save")
        integration_type = next((cls for cls in ALL if cls.name == name), None)
        if integration_type is None: raise HTTPException(404, "Unknown integration")
        old = request.app.state.registry.integrations.get(name)
        if old is None: raise HTTPException(404, "Integration is unavailable")
        env_path = Path(".env").resolve()
        for key, value in saved.items():
            set_key(env_path, key, value, quote_mode="always", encoding="utf-8")
        new = integration_type(new_settings)
        request.app.state.registry.integrations[name] = new
        request.app.state.registry.s = new_settings
        request.app.state.settings = new_settings
        request.app.state.agent.s = new_settings
        request.app.state.agent.planner.s = new_settings
        request.app.state.audit.write(event="integration_config_saved", user=p.user, integration=name, fields=sorted(saved))
        await old.aclose()
        return {"integration": name, "configured": new.configured(), "saved_fields": sorted(saved)}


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

    @app.post("/api/v1/chat")
    async def compatible_chat(body: CompatibleChatRequest, request: Request, p: Principal = Depends(current_principal)):
        r = await request.app.state.agent.handle(body.query, p)
        return {
            "answer": r.answer,
            "mode": r.mode,
            "intent": r.intent,
            "investigation_id": r.investigation_id,
            "evidence_count": r.evidence_count,
            "sources": [
                {"name": source["tool"], "url": None, "details": source}
                for source in r.sources
            ],
            "provider": r.llm.get("provider"),
            "model": r.model,
            "tools_used": [step["tool"] for step in r.steps],
        }

    @app.get("/api/v1/integrations")
    async def compatible_integrations(request: Request, p: Principal = Depends(current_principal)):
        return {"integrations": request.app.state.registry.capabilities(p)}

    @app.post("/investigate", status_code=202)
    async def investigate(body: ChatRequest, request: Request, p: Principal = Depends(current_principal)):
        """Starts the request in the background and returns immediately; poll GET /investigations/{id} for live progress."""
        st = request.app.state
        auth_context = {
            "user": p.user,
            "integrations": p.integrations,
            "admin": p.admin,
            "scopes": p.scopes,
            "page": body.page,
            "page_size": body.page_size,
            "deep": body.deep,
        }
        rec = await asyncio.to_thread(st.invs.new, p.user, body.session_id, body.query, auth_context)
        rec.step("queued")
        if st.queue is not None:
            await asyncio.to_thread(st.invs.persist, rec)
            try:
                job = await st.queue.enqueue_job("run_investigation", rec.id, _job_id=f"investigation:{rec.id}")
                if job is None:
                    raise RuntimeError("The investigation job was not accepted by the queue")
            except Exception as e:
                rec.status = "failed"
                rec.response = {"answer": "Investigation could not be queued.", "mode": "error"}
                rec.step("queue failed", mask(e)[:200])
                await asyncio.to_thread(st.invs.persist, rec)
                st.audit.write(event="investigation_enqueue_failed", user=p.user, investigation=rec.id, error=mask(e))
                raise HTTPException(503, "Investigation queue is unavailable") from e
            return {"investigation_id": rec.id, "session_id": body.session_id}

        async def job():
            try: await st.agent.handle(body.query, p, body.session_id, body.page, body.page_size, body.deep, record=rec)
            except Exception as e: rec.status = "failed"; rec.response = {"answer": f"Investigation failed: {mask(e)[:300]}", "mode": "error"}
        t = asyncio.create_task(job()); st.jobs.add(t); t.add_done_callback(st.jobs.discard)
        return {"investigation_id": rec.id, "session_id": body.session_id}

    async def _rec(request: Request, inv_id: str, p: Principal):
        r = await asyncio.to_thread(request.app.state.invs.get, inv_id, p)
        if not r: raise HTTPException(404, "Investigation not found")           # also returned for other users' investigations
        return r

    @app.get("/investigations")
    async def list_investigations(request: Request, p: Principal = Depends(current_principal)):
        records = await asyncio.to_thread(request.app.state.invs.list_for, p)
        return [{k: v for k, v in r.public().items() if k not in ("response", "progress")} for r in records]

    @app.get("/investigations/{inv_id}")
    async def get_investigation(inv_id: str, request: Request, p: Principal = Depends(current_principal)):
        return (await _rec(request, inv_id, p)).public()

    @app.get("/investigations/{inv_id}/evidence")
    async def get_evidence(inv_id: str, request: Request, source: str | None = None, severity: str | None = None, p: Principal = Depends(current_principal)):
        ev = (await _rec(request, inv_id, p)).evidence
        return [e for e in ev if (not source or e["source"] == source) and (not severity or e["severity"] == severity)]

    @app.get("/investigations/{inv_id}/timeline")
    async def get_timeline(inv_id: str, request: Request, p: Principal = Depends(current_principal)):
        return (await _rec(request, inv_id, p)).timeline

    @app.get("/investigations/{inv_id}/report.{fmt}")
    async def get_report(inv_id: str, fmt: str, request: Request, p: Principal = Depends(current_principal)):
        r = await _rec(request, inv_id, p)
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
