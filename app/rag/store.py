from __future__ import annotations
import json, re, sqlite3, threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_STOP = set("a an the and or of to in on for with is are was were be by at from this that it as what why how did does do show me find any".split())


@dataclass
class Doc:
    id: str; kind: str; title: str; body: str; source: str = ""; url: str = ""; meta: dict | None = None; created_at: str = ""


class DocStore:
    """SQLite store: canonical documents + FTS5 keyword index + conversation messages + small key/value meta."""
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY, kind TEXT, title TEXT, body TEXT, source TEXT, url TEXT, created_at TEXT, meta TEXT);
            CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(title, body, id UNINDEXED, kind UNINDEXED, tokenize='porter unicode61');
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, role TEXT, content TEXT, ts TEXT);
            CREATE INDEX IF NOT EXISTS idx_msg ON messages(session, id);
            CREATE TABLE IF NOT EXISTS vec_index(fp TEXT, doc_id TEXT, PRIMARY KEY(fp, doc_id));""")

    def upsert(self, d: Doc) -> None:
        with self.lock:
            self.db.execute("DELETE FROM docs_fts WHERE id=?", (d.id,))
            self.db.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?,?,?,?,?,?)", (d.id, d.kind, d.title, d.body, d.source, d.url,
                            d.created_at or datetime.now(timezone.utc).isoformat(), json.dumps(d.meta or {})))
            self.db.execute("INSERT INTO docs_fts(title, body, id, kind) VALUES(?,?,?,?)", (d.title, d.body, d.id, d.kind))
            self.db.commit()

    def delete(self, doc_id: str) -> None:
        with self.lock:
            for t in ("docs", "docs_fts", "vec_index"): self.db.execute(f"DELETE FROM {t} WHERE {'doc_id' if t == 'vec_index' else 'id'}=?", (doc_id,))
            self.db.commit()

    def _doc(self, r) -> Doc: return Doc(r["id"], r["kind"], r["title"], r["body"], r["source"], r["url"], json.loads(r["meta"] or "{}"), r["created_at"])
    def get(self, ids: list[str]) -> dict[str, Doc]:
        if not ids: return {}
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM docs WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        return {r["id"]: self._doc(r) for r in rows}
    def all(self) -> list[Doc]:
        with self.lock: return [self._doc(r) for r in self.db.execute("SELECT * FROM docs")]
    def get_hash(self, doc_id: str):
        with self.lock:
            r = self.db.execute("SELECT meta FROM docs WHERE id=?", (doc_id,)).fetchone()
        return json.loads(r["meta"] or "{}").get("hash") if r else None
    def mark_indexed(self, fp: str, ids: list[str]):
        with self.lock: self.db.executemany("INSERT OR IGNORE INTO vec_index VALUES(?,?)", [(fp, i) for i in ids]); self.db.commit()
    def unmark_indexed(self, doc_ids: list[str]):
        with self.lock: self.db.executemany("DELETE FROM vec_index WHERE doc_id=?", [(i,) for i in doc_ids]); self.db.commit()
    def unindexed(self, fp: str) -> list[Doc]:
        with self.lock: rows = self.db.execute("SELECT * FROM docs WHERE id NOT IN (SELECT doc_id FROM vec_index WHERE fp=?)", (fp,)).fetchall()
        return [self._doc(r) for r in rows]
    def count(self) -> int:
        with self.lock: return self.db.execute("SELECT COUNT(*) FROM docs").fetchone()[0]

    @staticmethod
    def fts_query(q: str) -> str:
        toks = [t for t in re.findall(r"[A-Za-z0-9_]{2,}", q.lower()) if t not in _STOP][:12]
        return " OR ".join(f'"{t}"' for t in dict.fromkeys(toks))

    def fts_search(self, q: str, kinds: list[str] | None, k: int) -> list[tuple[str, float]]:
        m = self.fts_query(q)
        if not m: return []
        sql, args = "SELECT id, bm25(docs_fts) AS s FROM docs_fts WHERE docs_fts MATCH ?", [m]
        if kinds: sql += f" AND kind IN ({','.join('?' * len(kinds))})"; args += kinds
        sql += " ORDER BY s LIMIT ?"; args.append(k)
        with self.lock: return [(r["id"], -r["s"]) for r in self.db.execute(sql, args)]

    def get_meta(self, k):
        with self.lock:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone(); return r["v"] if r else None
    def set_meta(self, k, v):
        with self.lock: self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, v)); self.db.commit()
    def add_message(self, session, role, content):
        with self.lock:
            self.db.execute("INSERT INTO messages(session, role, content, ts) VALUES(?,?,?,?)", (session, role, content[:4000], datetime.now(timezone.utc).isoformat())); self.db.commit()
    def recent_messages(self, session, n=6) -> list[dict]:
        with self.lock: rows = self.db.execute("SELECT role, content, ts FROM messages WHERE session=? ORDER BY id DESC LIMIT ?", (session, n)).fetchall()
        return [dict(r) for r in reversed(rows)]
