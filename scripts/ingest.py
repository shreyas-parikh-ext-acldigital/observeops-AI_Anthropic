"""Load past RCAs / runbooks / incident write-ups into the hybrid RAG index.
Usage: python scripts/ingest.py --kind rca ./docs/rcas   (markdown/text files; only *validated* RCAs should be ingested)"""
import argparse, asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.main import build_rag


async def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--kind", choices=["incident", "rca", "runbook"], required=True); ap.add_argument("path")
    a = ap.parse_args(); rag = build_rag(get_settings()); n = 0
    for f in sorted(Path(a.path).rglob("*")):
        if f.suffix.lower() in (".md", ".txt") and f.is_file():
            n += len(await rag.add(a.kind, f.stem.replace("_", " ").replace("-", " "), f.read_text(encoding="utf-8", errors="ignore"), source=str(f)))
    print(f"indexed {n} chunk(s); status: {rag.status()}")

asyncio.run(main())
