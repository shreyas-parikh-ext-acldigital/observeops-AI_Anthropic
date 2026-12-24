from __future__ import annotations
import asyncio, dataclasses, time
from app.cache import TTLCache
from app.integrations.aws import AWS
from app.integrations.azure import Azure
from app.integrations.base import Integration
from app.integrations.confluence import Confluence
from app.integrations.datadog import Datadog
from app.integrations.grafana import Grafana
from app.integrations.jira import Jira
from app.integrations.kubernetes import Kubernetes
from app.integrations.mongodb import MongoDB
from app.integrations.twilio import Twilio
from app.models import IntegrationError, Step, ToolResult
from app.models import TimeRange
from app.security import AuditLog, Principal, mask, mask_obj

ALL = [Datadog, Jira, Confluence, Grafana, Twilio, AWS, Azure, MongoDB, Kubernetes]


class Registry:
    def __init__(self, settings, integrations: dict[str, Integration] | None = None):
        self.s = settings
        self.integrations = integrations if integrations is not None else {c.name: c(settings) for c in ALL}

    def configured_for(self, principal: Principal) -> list[str]:
        return [n for n, i in self.integrations.items() if i.configured() and principal.allows(n)]

    def catalog(self, principal: Principal) -> str:
        lines = []
        for n in self.configured_for(principal):
            for t in self.integrations[n].tools().values():
                lines.append(f"- {n}.{t.name}({', '.join(f'{k}: {v}' for k, v in t.params.items())}) — {t.description}")
        return "\n".join(lines)

    def tool_names(self, principal: Principal) -> set[str]:
        return {f"{n}.{t}" for n in self.configured_for(principal) for t in self.integrations[n].tools()}

    def capabilities(self, principal: Principal) -> list[dict]:
        """Describe implemented connector operations without exposing configuration values."""
        return [
            {
                "name": name,
                "configured": integration.configured(),
                "authentication": {"configured": integration.configured()},
                "operations": [
                    {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.params,
                        "read_only": True,
                        "requires_approval": False,
                    }
                    for spec in integration.specs()
                ],
            }
            for name, integration in self.integrations.items()
            if principal.allows(name)
        ]

    async def execute(self, step: Step, principal: Principal, cache: TTLCache, audit: AuditLog | None = None, fresh: bool = False) -> ToolResult:
        t0, hit = time.perf_counter(), False
        name, _, tool = step.tool.partition(".")
        status = "success"
        parameters = mask_obj({
            key: {"start": value.start.isoformat(), "end": value.end.isoformat(), "label": value.label}
            if isinstance(value, TimeRange) else value
            for key, value in step.args.items()
        })
        try:
            integ = self.integrations.get(name)
            if not integ: raise IntegrationError(f"Unknown integration '{name}'")
            if not principal.allows(name): raise IntegrationError(f"Your API key is not permitted to use {name}")
            if not integ.configured(): raise IntegrationError(f"{name} is not configured")
            if fresh:                                    # deliberate refresh (stale evidence): never serve from cache
                res = dataclasses.replace(await asyncio.wait_for(integ.call(tool, step.args), self.s.tool_timeout), cached=False)
            else:
                key = cache.key(step.tool, step.args)
                res, hit = await cache.get_or_set(key, lambda: asyncio.wait_for(integ.call(tool, step.args), self.s.tool_timeout), ttl=self.s.cache_ttl)
                res = dataclasses.replace(res, cached=hit)
        except asyncio.TimeoutError:
            status = "timeout"
            res = ToolResult(step.tool, error=f"timed out after {self.s.tool_timeout:.0f}s")
        except Exception as e:
            status = "failed"
            res = ToolResult(step.tool, error=mask(e) or type(e).__name__)
        res.query_parameters = parameters
        res.collection_status = "cached" if hit else status
        res.evidence = [
            dataclasses.replace(e, query_parameters=parameters, collection_status=res.collection_status)
            for e in res.evidence
        ]
        res.elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        if audit:
            audit.write(event="tool_call", user=principal.user, tool=step.tool, args=step.args, ok=res.error is None, error=res.error,
                        rows=len(res.rows), ms=res.elapsed_ms, cached=res.cached)
        return res

    async def validate_all(self) -> list[dict]:
        return await asyncio.gather(*(i.validate() for i in self.integrations.values()))

    async def aclose(self):
        await asyncio.gather(*(i.aclose() for i in self.integrations.values()), return_exceptions=True)
