"""Credential masking, audit log, API-key auth with per-integration permissions. Everything is read-only by design."""
from __future__ import annotations
import hmac, json, re, threading, time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Header, HTTPException, Request

_SENSITIVE_KEYS = re.compile(r"(api[_-]?key|app[_-]?key|token|secret|password|passwd|authorization|auth|cookie|credential|uri|dsn)", re.I)
_PATTERNS = [
    (re.compile(r"(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AKIA****************"),
    (re.compile(r"AIza[0-9A-Za-z_-]{30,}"), "AIza***"),
    (re.compile(r"ATATT[0-9A-Za-z_=-]{10,}"), "ATATT***"),
    (re.compile(r"\bSK[0-9a-f]{32}\b"), "SK***"),
    (re.compile(r"mongodb(\+srv)?://[^\s\"']+"), "mongodb://***"),
    (re.compile(r"(?i)((?:api[_-]?key|app[_-]?key|token|secret|password|authorization)[\"'\s:=]+)([^\s\"',}&]{4,})"), r"\1***"),
]


def mask(text: Any) -> str:
    s = str(text)
    for rx, rep in _PATTERNS:
        s = rx.sub(rep, s)
    return s


_CLOUD = [(re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"), (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
          (re.compile(r"(?<!\w)\+?\d[\d\s().-]{8,}\d"), "<phone>")]


def redact_for_cloud(text: str) -> str:
    """Stronger masking applied to anything sent to a cloud LLM: secrets + emails, IPv4 addresses, phone numbers."""
    s = mask(text)
    for rx, rep in _CLOUD: s = rx.sub(rep, s)
    return s


def mask_obj(o: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "..."
    if isinstance(o, dict):
        return {k: ("***" if _SENSITIVE_KEYS.search(str(k)) else mask_obj(v, depth + 1)) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [mask_obj(v, depth + 1) for v in o]
    if isinstance(o, str):
        return mask(o)
    return o


def mask_phone(p: str | None) -> str:
    if not p:
        return ""
    digits = re.sub(r"\D", "", p)
    return f"{'+' if p.startswith('+') else ''}{'*' * max(len(digits) - 4, 0)}{digits[-4:]}"


class AuditLog:
    """Append-only JSONL. Args are masked before they touch disk."""
    def __init__(self, path: str | Path):
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, **fields: Any) -> None:
        rec = {"ts": datetime.now(timezone.utc).isoformat(), **mask_obj(fields)}
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")


@dataclass
class Principal:
    user: str = "anonymous"
    integrations: list[str] = field(default_factory=lambda: ["*"])
    admin: bool = False
    scopes: list[str] = field(default_factory=lambda: ["*"])      # e.g. ["project:NOCOPS", "space:OPS"]; "*" = all

    def allows(self, integration: str) -> bool:
        return "*" in self.integrations or integration in self.integrations


def authenticate(settings, presented: str | None) -> Principal:
    if settings.auth_disabled:
        return Principal(user="dev", integrations=["*"], admin=True, scopes=["*"])
    if not presented:
        raise HTTPException(401, "Missing X-API-Key")
    for key, meta in settings.parsed_api_keys().items():
        if hmac.compare_digest(key.encode(), presented.encode()):
            return Principal(user=meta.get("user", "user"), integrations=meta.get("integrations", []), admin=bool(meta.get("admin")), scopes=meta.get("scopes", ["*"]))
    raise HTTPException(401, "Invalid API key")


async def current_principal(request: Request, x_api_key: str | None = Header(default=None)) -> Principal:
    return authenticate(request.app.state.settings, x_api_key)
