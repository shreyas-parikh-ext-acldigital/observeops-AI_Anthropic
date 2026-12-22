"""Incremental knowledge sync: Jira incidents (+ resolution comments) and Confluence runbooks/RCAs -> hybrid RAG.
Read-only against the sources; only changed documents are re-embedded (content hashing)."""
from __future__ import annotations
from datetime import datetime, timezone
from app.cache import TTLCache
from app.models import Step
from app.security import AuditLog, Principal


async def _run(registry, step, principal, audit):
    return await registry.execute(step, principal, TTLCache(0), audit)


async def sync_jira(registry, rag, principal: Principal, settings, audit: AuditLog | None = None, limit: int = 50, jql: str | None = None) -> dict:
    last = rag.store.get_meta("sync:jira:last"); base = (jql or settings.rag_jira_jql).split(" ORDER BY")[0]
    q = (f'({base}) AND updated >= "{last}"' if last else base) + " ORDER BY updated DESC"
    started = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    listing = await _run(registry, Step("jira.search", {"jql": q, "limit": limit}), principal, audit)
    if listing.error: return {"source": "jira", "error": listing.error, "indexed": 0}
    out = {"source": "jira", "seen": len(listing.rows), "indexed": 0, "unchanged": 0, "failed": 0, "since": last}
    for row in listing.rows:
        r = await _run(registry, Step("jira.get_issue", {"key": row["Key"]}), principal, audit)
        if r.error or not r.evidence: out["failed"] += 1; continue
        tk = next((e for e in r.evidence if e.kind == "ticket"), r.evidence[0]); comments = [e.message for e in r.evidence if e.kind == "message"]
        body = f"{tk.message}\n\nStatus: {tk.data.get('status', '')}\n\nComments / resolution notes:\n" + "\n".join(f"- {c}" for c in comments)
        res = await rag.add("incident", f"{row['Key']}: {row.get('Summary', '')}"[:200], body, source="jira", url=tk.url or row.get("Link", ""), doc_id=f"jira:{row['Key']}",
                            acl=["jira"], scopes=[f"project:{row['Key'].split('-')[0]}"], meta={"key": row["Key"]})
        out["indexed" if res.changed else "unchanged"] += 1
    if not out["failed"]: rag.store.set_meta("sync:jira:last", started)          # only advance the watermark if everything succeeded
    return out


async def sync_confluence(registry, rag, principal: Principal, settings, audit: AuditLog | None = None, limit: int = 30, cql: str | None = None) -> dict:
    listing = await _run(registry, Step("confluence.search", {"cql": cql or settings.rag_confluence_cql, "limit": limit}), principal, audit)
    if listing.error: return {"source": "confluence", "error": listing.error, "indexed": 0}
    out = {"source": "confluence", "seen": len(listing.rows), "indexed": 0, "unchanged": 0, "failed": 0}
    for row in listing.rows:
        if not row.get("Id"): out["failed"] += 1; continue
        r = await _run(registry, Step("confluence.get_page", {"page_id": row["Id"]}), principal, audit)
        if r.error or not r.evidence: out["failed"] += 1; continue
        d = r.evidence[0].data; title = d.get("title", row.get("Title", ""))
        kind = "rca" if "rca" in title.lower() or "post-mortem" in title.lower() or "postmortem" in title.lower() else "runbook"
        res = await rag.add(kind, title[:200], d.get("body", ""), source="confluence", url=r.evidence[0].url or "", doc_id=f"confluence:{row['Id']}",
                            acl=["confluence"], scopes=[f"space:{d['space']}"] if d.get("space") else None, meta={"page_id": row["Id"], "version": d.get("version")})
        out["indexed" if res.changed else "unchanged"] += 1
    return out
