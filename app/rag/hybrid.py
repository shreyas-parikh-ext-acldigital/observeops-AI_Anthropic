from __future__ import annotations
import asyncio, hashlib, re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from app.rag.store import Doc, DocStore

KINDS = ("incident", "rca", "runbook", "conversation")
_KIND_W = {"rca": 0.3, "runbook": 0.25, "incident": 0.2, "conversation": -0.2}
_TOK = re.compile(r"[a-z0-9]+")


@dataclass
class Hit:
    doc_id: str; kind: str; title: str; snippet: str; url: str; score: float
    via: list[str] = field(default_factory=list); meta: dict = field(default_factory=dict)


class Added(list):
    """List of chunk ids, plus how many chunks were (re)indexed vs skipped as unchanged."""
    changed = 0; skipped = 0


def chunk(text: str, size: int = 1200) -> list[str]:
    paras, out, cur = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()], [], ""
    for p in paras:
        if cur and len(cur) + len(p) > size: out.append(cur); cur = ""
        cur = f"{cur}\n\n{p}".strip()
        while len(cur) > size * 1.5: out.append(cur[:size]); cur = cur[size:]
    return out + ([cur] if cur else [])


def allowed(meta: dict, principal) -> bool:
    """Document-level access: integration ACL + scope ACL + private conversation docs. principal=None => internal call, unrestricted."""
    if principal is None: return True
    acl = meta.get("acl") or []
    if acl and not any(principal.allows(a) for a in acl): return False
    scopes = meta.get("scopes") or []
    if scopes and "*" not in principal.scopes and not set(scopes) & set(principal.scopes): return False
    if meta.get("user") and meta["user"] != principal.user: return False          # conversation memory is private, even from admins
    return True


def rerank(query: str, items: list[tuple[Hit, Doc]], boost_services=()) -> list[Hit]:
    """Deterministic, explainable reranker: lexical overlap (title weighted), exact numeric/error tokens (5xx, 502, p1), source type, service, recency."""
    qt = set(_TOK.findall(query.lower())); special = {t for t in qt if re.search(r"\d", t)}; now = datetime.now(timezone.utc)
    boost = {b.lower() for b in boost_services}
    for h, d in items:
        tt, bt = set(_TOK.findall(d.title.lower())), set(_TOK.findall(d.body.lower()))
        lex = 2 * len(qt & tt) / max(1, len(qt)) + len(qt & bt) / max(1, len(qt))
        try: age = (now - datetime.fromisoformat(d.created_at)).days
        except (ValueError, TypeError): age = 9999
        h.score = round(h.score * 30 + lex + 0.5 * sum(1 for t in special if t in tt or t in bt) + _KIND_W.get(d.kind, 0)
                        + (0.4 if (d.meta or {}).get("service", "").lower() in boost else 0) + (0.15 if age < 30 else 0.05 if age < 180 else 0), 3)
        h.via = h.via + ["rerank"]
    return sorted((h for h, _ in items), key=lambda h: -h.score)


class HybridRAG:
    """FTS5 (keyword, BM25) + Qdrant (semantic) fused with Reciprocal Rank Fusion, then access-filtered, metadata-filtered and reranked.
    Degrades to keyword-only if the vector layer fails. Historical documents are context for an investigation, never evidence about the current incident."""
    def __init__(self, store: DocStore, index=None, rerank_enabled: bool = True):
        self.store, self.index, self.vector_error, self.rerank_enabled = store, index, None, rerank_enabled

    async def add(self, kind: str, title: str, body: str, source: str = "", url: str = "", meta: dict | None = None, doc_id: str | None = None,
                  acl: list[str] | None = None, scopes: list[str] | None = None, service: str | None = None) -> Added:
        base = doc_id or hashlib.sha1(f"{kind}|{title}|{body[:200]}".encode()).hexdigest()[:16]
        m = {**(meta or {}), **({"acl": acl} if acl is not None else {}), **({"scopes": scopes} if scopes else {}), **({"service": service} if service else {}), "source_system": source}
        parts = chunk(body) or [""]
        res = Added(f"{base}#{i}" for i in range(len(parts)))
        def run():
            docs = []
            for i, p in enumerate(parts):
                h = hashlib.sha1(f"{kind}|{title}|{url}|{p}|{sorted(m.items(), key=str)}".encode()).hexdigest()
                did = f"{base}#{i}"
                if self.store.get_hash(did) == h: res.skipped += 1; continue          # incremental: unchanged chunk => no re-embedding
                d = Doc(did, kind, title, p, source, url, {**m, "chunk": i, "hash": h}); self.store.upsert(d); self.store.unmark_indexed([did]); docs.append(d)
            res.changed = len(docs)
            if self.index and docs:
                try: self.index.upsert_many(docs)
                except Exception as e: self.vector_error = f"{type(e).__name__}: {e}"
        await asyncio.to_thread(run)
        return res

    async def search(self, query: str, kinds: list[str] | None = None, k: int = 5, *, principal=None, service: str | None = None,
                     source: str | None = None, boost_services=(), rerank_results: bool | None = None) -> list[Hit]:
        def run():
            fts = self.store.fts_search(query, kinds, k * 4)
            vec = []
            if self.index:
                try: vec = self.index.search(query, kinds, k * 4)
                except Exception as e: self.vector_error = f"{type(e).__name__}: {e}"
            return fts, vec
        fts, vec = await asyncio.to_thread(run)
        score: dict[str, float] = {}; via: dict[str, list[str]] = {}
        for name, lst in (("keyword", fts), ("semantic", vec)):
            for rank_, (did, _) in enumerate(lst):
                score[did] = score.get(did, 0) + 1 / (60 + rank_ + 1); via.setdefault(did, []).append(name)
        top = sorted(score, key=lambda d: -score[d])[:k * 4]
        docs = await asyncio.to_thread(self.store.get, top)
        items, seen = [], set()
        for did in top:
            d = docs.get(did); m = (d.meta or {}) if d else {}
            if not d or not allowed(m, principal): continue
            if service and m.get("service", "").lower() != service.lower(): continue
            if source and m.get("source_system", d.source) != source: continue
            if (d.title, d.kind) in seen: continue                                   # one hit per source document (best chunk)
            seen.add((d.title, d.kind))
            items.append((Hit(d.id, d.kind, d.title, re.sub(r"\s+", " ", d.body)[:280], d.url, round(score[did], 4), via[did],
                              {x: m.get(x) for x in ("service", "source_system", "scopes") if m.get(x)}), d))
        if self.rerank_enabled if rerank_results is None else rerank_results:
            return rerank(query, items, boost_services)[:k]
        return [h for h, _ in items][:k]

    def status(self) -> dict:
        emb = getattr(self.index, "emb", None)
        st = {"documents": self.store.count(), "vector_index": bool(self.index), "embedder": getattr(emb, "id", None), "provider": getattr(emb, "provider", None),
              "dimension": getattr(emb, "dim", None), "degraded": bool(getattr(emb, "degraded", False) or self.vector_error or not self.index),
              "detail": (getattr(emb, "reason", "") or self.vector_error or ("" if self.index else "vector index disabled")), "rerank": self.rerank_enabled}
        if self.index:
            try: st["collections"] = self.index.collections()
            except Exception: pass
            st["cache"] = {"hits": getattr(emb, "hits", 0), "misses": getattr(emb, "misses", 0)}
        return st
