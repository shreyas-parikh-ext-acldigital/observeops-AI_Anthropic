from __future__ import annotations
import hashlib, math, re, uuid
from collections import OrderedDict
from pathlib import Path
import httpx
from app.rag.store import Doc, DocStore


class EmbeddingError(Exception): ...


class HashingEmbedder:
    """Deterministic lexical-hash embedding. Offline fallback only: no semantic understanding beyond shared tokens/bigrams."""
    dim, provider = 384, "hashing"
    def __init__(self, reason: str = ""): self.id, self.degraded, self.reason = "hashing-384", True, reason
    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self.dim
            toks = re.findall(r"[a-z0-9]+", t.lower())
            for g in toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]:
                h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big")
                v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


class FastEmbedder:
    """Local ONNX embeddings (default BAAI/bge-small-en-v1.5). Works offline once the model files are cached."""
    degraded, reason, provider = False, "", "fastembed"
    def __init__(self, model: str):
        from fastembed import TextEmbedding
        import fastembed
        self.m = TextEmbedding(model_name=model)
        self.id = f"fastembed:{model}@{getattr(fastembed, '__version__', '?')}"
        self.dim = len(next(iter(self.m.embed(["probe"]))))
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self.m.embed(texts)]


class OllamaEmbedder:
    """Embeddings from a local Ollama server. The model digest is part of the id, so re-pulling a changed model forces a new collection."""
    degraded, reason, provider = False, "", "ollama"
    BATCH = 32
    def __init__(self, url: str, model: str, transport: httpx.BaseTransport | None = None, timeout: float = 60.0):
        self.model, self.c = model, httpx.Client(base_url=url.rstrip("/"), timeout=timeout, transport=transport)
        try:
            tags = self.c.get("/api/tags"); tags.raise_for_status()
            have = {m["name"]: m.get("digest", "") for m in tags.json().get("models", [])}
        except httpx.HTTPError as e: raise EmbeddingError(f"Ollama unreachable: {e}") from e
        name = next((n for n in (model, f"{model}:latest") if n in have), None)
        if not name: raise EmbeddingError(f"Ollama model '{model}' is not pulled (run: ollama pull {model})")
        self.dim = len(self._call(["probe"])[0])
        self.id = f"ollama:{model}@{have[name][:12] or 'nodigest'}"
    def _call(self, texts: list[str]) -> list[list[float]]:
        try:
            r = self.c.post("/api/embed", json={"model": self.model, "input": texts}); r.raise_for_status()
            vecs = r.json()["embeddings"]
        except (httpx.HTTPError, KeyError, ValueError) as e: raise EmbeddingError(f"Ollama embed failed: {type(e).__name__}: {e}") from e
        if len(vecs) != len(texts): raise EmbeddingError(f"Ollama returned {len(vecs)} vectors for {len(texts)} inputs")
        return vecs
    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.BATCH): out += self._call(texts[i:i + self.BATCH])
        if any(len(v) != self.dim for v in out): raise EmbeddingError(f"embedding dimension changed (expected {self.dim})")
        return out


class CachedEmbedder:
    """LRU cache in front of any embedder: identical text is embedded once. Also validates dimensions on every batch."""
    def __init__(self, inner, max_items: int = 4096):
        self.inner, self.max, self._c = inner, max_items, OrderedDict()
        self.hits = self.misses = 0
    def __getattr__(self, k): return getattr(self.inner, k)
    def embed(self, texts: list[str]) -> list[list[float]]:
        keys = [hashlib.sha1(t.encode()).hexdigest() for t in texts]
        todo = [(i, t) for i, (k, t) in enumerate(zip(keys, texts)) if k not in self._c]
        if todo:
            for (i, _), v in zip(todo, self.inner.embed([t for _, t in todo])):
                if len(v) != self.inner.dim: raise EmbeddingError(f"embedding dimension {len(v)} != {self.inner.dim}")
                self._c[keys[i]] = v
        self.misses += len(todo); self.hits += len(texts) - len(todo)
        out = []
        for k in keys: self._c.move_to_end(k); out.append(self._c[k])
        while len(self._c) > self.max: self._c.popitem(last=False)
        return out


def make_embedder(settings, transport=None):
    """EMBED_PROVIDER=fastembed|ollama. If the chosen provider is unavailable: flagged hashing fallback (EMBED_ALLOW_HASH_FALLBACK) or EmbeddingError."""
    prov = (settings.embed_provider or "fastembed").lower()
    try:
        if prov == "fastembed": return CachedEmbedder(FastEmbedder(settings.embed_model))
        if prov == "ollama": return CachedEmbedder(OllamaEmbedder(settings.ollama_url, settings.ollama_embed_model, transport))
        raise EmbeddingError(f"EMBED_PROVIDER must be 'fastembed' or 'ollama', got {prov!r}")
    except Exception as e:
        if not settings.embed_allow_hash_fallback: raise
        return CachedEmbedder(HashingEmbedder(reason=f"{prov} embeddings unavailable ({type(e).__name__}: {str(e)[:100]}); using lexical hashing fallback"))


class VectorIndex:
    """One Qdrant collection PER embedder fingerprint (provider+model+version+dim), so vectors from different models can never mix.
    Switching providers creates/backfills a new collection; old collections are kept (switch back is instant) until purge_inactive()."""
    PREFIX = "observeops_docs"
    def __init__(self, client, embedder, store: DocStore):
        self.c, self.emb, self.store = client, embedder, store
        self.min_score = 0.15 if getattr(embedder, "degraded", False) else 0.0   # hashing vectors: drop near-orthogonal noise
        self.fp = f"{embedder.id}:{embedder.dim}"
        self.coll = f"{self.PREFIX}__{re.sub(r'[^A-Za-z0-9_]', '_', self.fp)}"[:120]
        self.ensure()

    @staticmethod
    def _pid(doc_id: str) -> str: return str(uuid.uuid5(uuid.NAMESPACE_URL, doc_id))

    def ensure(self) -> None:
        """Create the collection if needed, verify its vector size, then backfill only documents not yet indexed for this fingerprint."""
        from qdrant_client import models as qm
        if self.c.collection_exists(self.coll):
            size = self.c.get_collection(self.coll).config.params.vectors.size
            if size != self.emb.dim:                                     # same name, wrong size: never reuse
                self.c.delete_collection(self.coll)
                with self.store.lock: self.store.db.execute("DELETE FROM vec_index WHERE fp=?", (self.fp,)); self.store.db.commit()
        if not self.c.collection_exists(self.coll):
            with self.store.lock: self.store.db.execute("DELETE FROM vec_index WHERE fp=?", (self.fp,)); self.store.db.commit()
            self.c.create_collection(self.coll, vectors_config=qm.VectorParams(size=self.emb.dim, distance=qm.Distance.COSINE))
        self.store.set_meta("embedder", self.fp)
        missing = self.store.unindexed(self.fp)
        for i in range(0, len(missing), 64): self.upsert_many(missing[i:i + 64])

    def upsert_many(self, docs: list[Doc]) -> None:
        from qdrant_client import models as qm
        if not docs: return
        vecs = self.emb.embed([f"{d.title}\n{d.body[:2000]}" for d in docs])
        if any(len(v) != self.emb.dim for v in vecs): raise EmbeddingError("dimension mismatch; refusing to write to the vector collection")
        self.c.upsert(self.coll, points=[qm.PointStruct(id=self._pid(d.id), vector=v, payload={"doc_id": d.id, "kind": d.kind}) for d, v in zip(docs, vecs)])
        self.store.mark_indexed(self.fp, [d.id for d in docs])

    def search(self, text: str, kinds: list[str] | None, k: int) -> list[tuple[str, float]]:
        from qdrant_client import models as qm
        flt = qm.Filter(must=[qm.FieldCondition(key="kind", match=qm.MatchAny(any=kinds))]) if kinds else None
        r = self.c.query_points(self.coll, query=self.emb.embed([text])[0], limit=k, query_filter=flt, with_payload=True)
        return [(p.payload["doc_id"], p.score) for p in r.points if p.score >= self.min_score]

    def delete(self, doc_id: str) -> None:
        from qdrant_client import models as qm
        self.c.delete(self.coll, points_selector=qm.PointIdsList(points=[self._pid(doc_id)]))

    def collections(self) -> list[dict]:
        out = []
        for c in self.c.get_collections().collections:
            if c.name.startswith(self.PREFIX): out.append({"name": c.name, "active": c.name == self.coll, "points": self.c.count(c.name).count})
        return out

    def purge_inactive(self) -> list[str]:
        gone = [c["name"] for c in self.collections() if not c["active"]]
        for n in gone: self.c.delete_collection(n)
        return gone


def make_client(settings):
    from qdrant_client import QdrantClient
    if settings.qdrant_url:
        return QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None, timeout=10)
    p = Path(settings.data_dir) / "qdrant"; p.mkdir(parents=True, exist_ok=True)
    return QdrantClient(path=str(p))
