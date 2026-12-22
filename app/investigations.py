from __future__ import annotations
import json, time, uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path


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

    def step(self, stage: str, detail: str = ""):
        self.progress.append({"t": round(time.time() - self.created, 2), "stage": stage, "detail": detail})

    def public(self) -> dict:
        return {"id": self.id, "query": self.query, "status": self.status, "mode": self.mode, "progress": self.progress, "classification": self.classification,
                "evidence_count": len(self.evidence), "has_report": bool(self.report_html), "response": self.response, "created": self.created}


class InvestigationStore:
    """Bounded in-memory registry (+ best-effort on-disk copy of reports). Access: owner or admin only."""
    def __init__(self, data_dir: str, max_items: int = 100):
        self.max, self._d = max_items, OrderedDict()
        self.dir = Path(data_dir) / "investigations"; self.dir.mkdir(parents=True, exist_ok=True)

    def new(self, user: str, session: str, query: str) -> Record:
        r = Record(uuid.uuid4().hex[:12], user, session, query); self._d[r.id] = r
        while len(self._d) > self.max: self._d.popitem(last=False)
        return r

    def get(self, inv_id: str, principal=None) -> Record | None:
        r = self._d.get(inv_id)
        if r and principal is not None and r.user != principal.user and not principal.admin: return None
        return r

    def list_for(self, principal, n: int = 30) -> list[Record]:
        return [r for r in reversed(self._d.values()) if principal.admin or r.user == principal.user][:n]

    def persist(self, r: Record):
        try:
            (self.dir / f"{r.id}.json").write_text(json.dumps({**r.public(), "evidence": r.evidence, "timeline": r.timeline, "quality": r.quality}, default=str), encoding="utf-8")
            if r.report_html: (self.dir / f"{r.id}.html").write_text(r.report_html, encoding="utf-8")
            if r.report_md: (self.dir / f"{r.id}.md").write_text(r.report_md, encoding="utf-8")
        except OSError: pass
