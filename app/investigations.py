from __future__ import annotations
import json, time, uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock


@dataclass
class Record:
    id: str
    user: str
    session: str
    query: str
    created: float = field(default_factory=time.time)
    status: str = "running"                      # running | done | failed
    mode: str = ""
    progress: list[dict] = field(default_factory=list)
    response: dict | None = None
    evidence: list[dict] = field(default_factory=list)
    timeline: list[dict] = field(default_factory=list)
    classification: str | None = None
    quality: list[dict] = field(default_factory=list)
    report_md: str | None = None
    report_html: str | None = None
    # live objects kept in memory only (used for follow-ups; never serialised)
    store: object = None
    results: list = field(default_factory=list)
    plan: object = None
    executed: list = field(default_factory=list)
    collected_at: float = field(default_factory=time.time)
    auth_context: dict = field(default_factory=dict, repr=False)

    def step(self, stage: str, detail: str = ""):
        self.progress.append({"t": round(time.time() - self.created, 2), "stage": stage, "detail": detail})

    def public(self) -> dict:
        return {"id": self.id, "query": self.query, "status": self.status, "mode": self.mode, "progress": self.progress, "classification": self.classification,
                "evidence_count": len(self.evidence), "has_report": bool(self.report_html), "response": self.response, "created": self.created}


class InvestigationStore:
    """Bounded in-memory registry (+ best-effort on-disk copy of reports). Access: owner or admin only."""
    def __init__(self, data_dir: str, max_items: int = 100):
        self.max, self._d = max_items, OrderedDict()
        self._lock = RLock()
        self.dir = Path(data_dir) / "investigations"; self.dir.mkdir(parents=True, exist_ok=True)

    def new(self, user: str, session: str, query: str, auth_context: dict | None = None) -> Record:
        r = Record(uuid.uuid4().hex, user, session, query, auth_context=auth_context or {})
        with self._lock:
            self._d[r.id] = r
            while len(self._d) > self.max:
                self._d.popitem(last=False)
        return r

    def get(self, inv_id: str, principal=None) -> Record | None:
        with self._lock:
            r = self._d.get(inv_id)
        if r and principal is not None and r.user != principal.user and not principal.admin: return None
        return r

    def list_for(self, principal, n: int = 30) -> list[Record]:
        with self._lock:
            return [r for r in reversed(self._d.values()) if principal.admin or r.user == principal.user][:n]

    def persist(self, r: Record):
        try:
            (self.dir / f"{r.id}.json").write_text(json.dumps({**r.public(), "evidence": r.evidence, "timeline": r.timeline, "quality": r.quality}, default=str), encoding="utf-8")
            if r.report_html: (self.dir / f"{r.id}.html").write_text(r.report_html, encoding="utf-8")
            if r.report_md: (self.dir / f"{r.id}.md").write_text(r.report_md, encoding="utf-8")
        except OSError: pass


class PostgresInvestigationStore(InvestigationStore):
    """PostgreSQL-backed investigation records; live-only agent objects stay process-local."""
    persist_all = True

    def __init__(self, data_dir: str, database_url: str, max_items: int = 100):
        super().__init__(data_dir, max_items)
        from psycopg_pool import ConnectionPool

        self._pool = ConnectionPool(database_url, min_size=1, max_size=10, open=False)

    def initialize(self):
        self._pool.open(wait=True)
        with self._pool.connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS observeops_investigations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    created DOUBLE PRECISION NOT NULL,
                    record JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS observeops_investigations_owner_created
                ON observeops_investigations (user_id, created DESC)
            """)

    def close(self):
        self._pool.close()

    def new(self, user: str, session: str, query: str, auth_context: dict | None = None) -> Record:
        r = Record(uuid.uuid4().hex, user, session, query, auth_context=auth_context or {})
        self._remember(r)
        self.persist(r)
        return r

    def _remember(self, record: Record):
        with self._lock:
            self._d[record.id] = record
            self._d.move_to_end(record.id)
            while len(self._d) > self.max:
                self._d.popitem(last=False)

    @staticmethod
    def _payload(record: Record) -> dict:
        return {
            "id": record.id,
            "user": record.user,
            "session": record.session,
            "query": record.query,
            "created": record.created,
            "status": record.status,
            "mode": record.mode,
            "progress": record.progress,
            "response": record.response,
            "evidence": record.evidence,
            "timeline": record.timeline,
            "classification": record.classification,
            "quality": record.quality,
            "report_md": record.report_md,
            "report_html": record.report_html,
            "auth_context": record.auth_context,
        }

    def _hydrate(self, payload: dict) -> Record:
        with self._lock:
            record = self._d.get(payload["id"])
            fields = (
                "user", "session", "query", "created", "status", "mode", "progress", "response",
                "evidence", "timeline", "classification", "quality", "report_md", "report_html", "auth_context",
            )
            values = {key: payload.get(key) for key in fields}
            if record is None:
                record = Record(payload["id"], **values)
            else:
                for key, value in values.items():
                    setattr(record, key, value)
            self._remember(record)
            return record

    def persist(self, record: Record):
        from psycopg.types.json import Jsonb

        with self._pool.connection() as conn:
            result = conn.execute("""
                INSERT INTO observeops_investigations (id, user_id, session_id, created, record)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    session_id = EXCLUDED.session_id,
                    created = EXCLUDED.created,
                    record = EXCLUDED.record,
                    updated_at = now()
                WHERE observeops_investigations.user_id = EXCLUDED.user_id
            """, (record.id, record.user, record.session, record.created, Jsonb(self._payload(record))))
            if result.rowcount != 1:
                raise RuntimeError("Investigation owner changed while persisting")

    def get(self, inv_id: str, principal=None) -> Record | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT user_id, record FROM observeops_investigations WHERE id = %s",
                (inv_id,),
            ).fetchone()
        if row is None:
            return None
        owner, payload = row
        if principal is not None and owner != principal.user and not principal.admin:
            return None
        if isinstance(payload, str):
            payload = json.loads(payload)
        if payload.get("user") != owner:
            raise RuntimeError("Investigation record owner does not match its database owner")
        return self._hydrate(payload)

    def list_for(self, principal, n: int = 30) -> list[Record]:
        with self._pool.connection() as conn:
            rows = conn.execute("""
                SELECT user_id, record FROM observeops_investigations
                WHERE (%s OR user_id = %s)
                ORDER BY created DESC
                LIMIT %s
            """, (principal.admin, principal.user, n)).fetchall()
        records = []
        for owner, payload in rows:
            if isinstance(payload, str):
                payload = json.loads(payload)
            if payload.get("user") != owner:
                raise RuntimeError("Investigation record owner does not match its database owner")
            records.append(self._hydrate(payload))
        return records
