from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class TimeRange:
    start: datetime   # tz-aware UTC
    end: datetime
    label: str = ""

    def iso(self) -> tuple[str, str]:
        return self.start.isoformat(), self.end.isoformat()


@dataclass
class Evidence:
    """One observed fact from one source. Never synthesised by the LLM."""
    source: str                      # e.g. datadog, aws, jira
    kind: str                        # alert | log | metric_anomaly | ticket | event | cost | message | doc
    message: str
    ts: Optional[datetime] = None
    service: Optional[str] = None
    severity: str = "info"           # info | warning | error | critical
    ids: dict[str, str] = field(default_factory=dict)   # trace_id, request_id, ...
    url: Optional[str] = None
    id: str = ""                     # E1, E2... assigned by EvidenceStore
    data: dict[str, Any] = field(default_factory=dict)
    environment: Optional[str] = None
    resource_id: Optional[str] = None
    raw_reference: Optional[str] = None                      # "<tool>#<n>": which tool call produced it
    collection_time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    query_parameters: dict[str, Any] = field(default_factory=dict)
    collection_status: str = "success"

    def to_schema(self) -> dict:
        """Normalised evidence record (the cross-tool schema shown in the UI/API/RCA)."""
        return {"evidence_id": self.id, "source": self.source, "service": self.service, "environment": self.environment, "resource_id": self.resource_id,
                "timestamp_utc": self.ts.astimezone(timezone.utc).isoformat() if self.ts else None, "observation": self.message, "severity": self.severity,
                "trace_id": self.ids.get("trace_id"), "request_id": self.ids.get("request_id"), "source_url": self.url,
                "raw_reference": self.raw_reference, "collection_time": self.collection_time.isoformat(), "kind": self.kind,
                "query_parameters": self.query_parameters, "collection_status": self.collection_status}

    def is_error_like(self) -> bool:
        return self.severity in ("error", "critical") or self.kind in ("alert", "metric_anomaly") and self.severity != "info"


@dataclass
class ToolResult:
    tool: str
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    summary: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    cached: bool = False
    error: Optional[str] = None
    truncated: bool = False
    query_parameters: dict[str, Any] = field(default_factory=dict)
    collection_status: str = "success"


@dataclass
class Step:
    tool: str                        # "integration.tool"
    args: dict[str, Any] = field(default_factory=dict)


class IntegrationError(Exception):
    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status
