from __future__ import annotations
import asyncio, json
from datetime import datetime
from app.integrations.base import Integration, ToolSpec
from app.models import IntegrationError, ToolResult
from app.security import mask

_FORBIDDEN = {"$where", "$function", "$accumulator", "$out", "$merge", "$set", "$unset", "$inc", "$push", "$pull", "$rename", "$expr", "$jsonSchema"}


def validate_filter(f, depth=0):
    """Reject operators that execute code or write. Allowed: plain equality + comparison/logic operators."""
    if depth > 8: raise IntegrationError("Filter too deeply nested")
    if isinstance(f, dict):
        for k, v in f.items():
            if k in _FORBIDDEN: raise IntegrationError(f"Operator {k} is not allowed (read-only)")
            validate_filter(v, depth + 1)
    elif isinstance(f, list):
        for v in f: validate_filter(v, depth + 1)
    return f


def _plain(v):
    if isinstance(v, datetime): return v.isoformat()
    if isinstance(v, (dict, list)): return mask(json.dumps(v, default=str))[:200]
    return v if isinstance(v, (int, float, bool)) or v is None else mask(str(v))[:200]


class MongoDB(Integration):
    name = "mongodb"
    def configured(self): return bool(self.s.mongo_uri)
    def _col(self, db, col):
        allowed = self.s.parsed_mongo_allowed()
        if col not in allowed.get(db, []): raise IntegrationError(f"{db}.{col} is not in OBSERVEOPS_MONGO_ALLOWED")
        if not hasattr(self, "_cl"):
            from pymongo import MongoClient
            self._cl = self.transport or MongoClient(self.s.mongo_uri.get_secret_value(), serverSelectionTimeoutMS=5000, appname="observeops-readonly", readPreference="secondaryPreferred")
        return self._cl[db][col]
    async def aclose(self):
        if hasattr(self, "_cl") and not self.transport: self._cl.close()
    async def _ping(self):
        if not hasattr(self, "_cl"): self._col(*next(((d, c[0]) for d, c in self.s.parsed_mongo_allowed().items() if c), ("", "")))
        await asyncio.to_thread(self._cl.admin.command, "ping"); return "ping ok"
    def specs(self):
        return [ToolSpec("find", "Read documents from an allow-listed collection", {"database": "db", "collection": "collection", "filter": "JSON filter (no $where/$function)", "limit": "max docs (<=200)", "sort_field": "field, descending"}, self.find),
                ToolSpec("count", "Count documents matching a filter", {"database": "db", "collection": "collection", "filter": "JSON filter"}, self.count)]

    @staticmethod
    def _f(f):
        if isinstance(f, str): f = json.loads(f or "{}")
        return validate_filter(f or {})

    async def find(self, database: str, collection: str, filter=None, limit: int = 20, sort_field: str | None = None) -> ToolResult:
        col, flt, limit = self._col(database, collection), self._f(filter), min(int(limit), 200)
        def run():
            c = col.find(flt, max_time_ms=10000).limit(limit)
            return list(c.sort(sort_field, -1) if sort_field else c)
        docs = await asyncio.to_thread(run)
        cols = list(dict.fromkeys(k for d in docs[:20] for k in d))[:8]
        return ToolResult("mongodb.find", [c for c in cols], [{c: _plain(d.get(c)) for c in cols} for d in docs], f"{len(docs)} document(s) from {database}.{collection}")

    async def count(self, database: str, collection: str, filter=None) -> ToolResult:
        col, flt = self._col(database, collection), self._f(filter)
        n = await asyncio.to_thread(col.count_documents, flt, maxTimeMS=10000)
        return ToolResult("mongodb.count", ["Collection", "Count"], [{"Collection": f"{database}.{collection}", "Count": n}], f"{n} document(s)")
