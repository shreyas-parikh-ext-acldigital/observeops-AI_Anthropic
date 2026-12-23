from __future__ import annotations

import asyncio

from arq.connections import RedisSettings

from app.agent import Agent
from app.cache import TTLCache
from app.config import get_settings
from app.integrations.registry import Registry
from app.investigations import PostgresInvestigationStore
from app.llm.router import LLMRouter
from app.main import build_rag
from app.metrics import Metrics
from app.security import AuditLog, Principal, mask


async def _persist_progress(store, record):
    while True:
        await asyncio.sleep(2)
        await asyncio.to_thread(store.persist, record)


async def startup(ctx):
    settings = get_settings()
    if not settings.job_queue_enabled:
        raise RuntimeError("Set JOB_QUEUE_ENABLED=true before starting the ARQ worker")
    if not settings.database_url:
        raise RuntimeError("The ARQ worker requires DATABASE_URL")
    if settings.otel_enabled:
        from app.observability import configure_telemetry

        configure_telemetry(settings.model_copy(update={"otel_service_name": f"{settings.otel_service_name}-worker"}))

    store = PostgresInvestigationStore(settings.data_dir, settings.database_url.get_secret_value())
    await asyncio.to_thread(store.initialize)
    registry = Registry(settings)
    llm = LLMRouter(settings)
    rag = await asyncio.to_thread(build_rag, settings)
    audit = AuditLog(f"{settings.data_dir}/audit.jsonl")
    ctx.update(
        settings=settings,
        store=store,
        registry=registry,
        llm=llm,
        agent=Agent(settings, registry, llm, rag, audit, TTLCache(settings.cache_ttl), store, Metrics()),
    )
    ctx["verify_task"] = asyncio.create_task(llm.verify())


async def shutdown(ctx):
    verify_task = ctx.get("verify_task")
    if verify_task:
        verify_task.cancel()
        try:
            await verify_task
        except asyncio.CancelledError:
            pass
    if "registry" in ctx:
        await ctx["registry"].aclose()
    if "llm" in ctx:
        await ctx["llm"].aclose()
    if "store" in ctx:
        await asyncio.to_thread(ctx["store"].close)


async def run_investigation(ctx, inv_id: str):
    store = ctx["store"]
    record = await asyncio.to_thread(store.get, inv_id)
    if record is None:
        raise RuntimeError(f"Queued investigation {inv_id} was not found")
    if record.status in ("done", "failed"):
        return
    auth = record.auth_context
    if (
        auth.get("user") != record.user
        or not isinstance(auth.get("integrations"), list)
        or not all(isinstance(item, str) for item in auth["integrations"])
        or type(auth.get("admin")) is not bool
        or not isinstance(auth.get("scopes"), list)
        or not all(isinstance(item, str) for item in auth["scopes"])
    ):
        raise RuntimeError("Queued investigation is missing its original access context")
    principal = Principal(
        user=auth["user"],
        integrations=auth["integrations"],
        admin=bool(auth.get("admin", False)),
        scopes=auth["scopes"],
    )
    record.step("worker started")
    await asyncio.to_thread(store.persist, record)
    checkpoint = asyncio.create_task(_persist_progress(store, record))
    try:
        await ctx["agent"].handle(
            record.query,
            principal,
            record.session,
            page=auth.get("page", 1),
            page_size=auth.get("page_size", 25),
            deep=auth.get("deep", False),
            record=record,
        )
    except Exception as exc:
        record.status = "failed"
        record.response = {"answer": f"Investigation failed: {mask(exc)[:300]}", "mode": "error"}
        record.step("failed", mask(exc)[:200])
        await asyncio.to_thread(store.persist, record)
        raise
    finally:
        checkpoint.cancel()
        try:
            await checkpoint
        except asyncio.CancelledError:
            pass


class WorkerSettings:
    functions = [run_investigation]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    on_startup = startup
    on_shutdown = shutdown
    job_timeout = 3600
    max_tries = 1
    keep_result = 86400
