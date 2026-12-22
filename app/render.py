"""Markdown rendering. Tables by default; never dumps raw JSON."""
from __future__ import annotations
import math
from app.integrations.base import fmt_ts
from app.models import Evidence, ToolResult

_SEV = {"critical": 0, "error": 1, "warning": 2, "info": 3}


def _cell(v, col: str) -> str:
    s = "" if v is None else str(v)
    s = s.replace("|", "\\|").replace("\n", " ").strip()
    if s.startswith(("http://", "https://")): return f"[open]({s})" if "link" in col.lower() else s
    return s[:300] + ("…" if len(s) > 300 else "")


def md_table(columns: list[str], rows: list[dict]) -> str:
    if not rows: return "_No matching rows._"
    head = "| " + " | ".join(columns) + " |\n|" + "|".join("---" for _ in columns) + "|\n"
    return head + "\n".join("| " + " | ".join(_cell(r.get(c), c) for c in columns) + " |" for r in rows)


def paginate(rows: list, page: int, size: int) -> tuple[list, dict]:
    total, pages = len(rows), max(1, math.ceil(len(rows) / size))
    page = min(max(page, 1), pages)
    return rows[(page - 1) * size: page * size], {"page": page, "pages": pages, "page_size": size, "total_rows": total}


def render_result(r: ToolResult, page: int, size: int, count_only: bool = False) -> tuple[str, dict]:
    if r.error: return f"**{r.tool}** — could not complete: {r.error}", {}
    rows, meta = paginate(r.rows, page, 10 if count_only else size)
    out = [f"**{r.summary or r.tool}**" + (" _(cached)_" if r.cached else "")]
    if count_only: out.insert(0, f"### {len(r.rows)}")
    if r.columns: out.append(md_table(r.columns, rows))
    if meta.get("pages", 1) > 1 or count_only and len(r.rows) > 10:
        a = (meta["page"] - 1) * meta["page_size"] + 1
        out.append(f"_Rows {a}–{a + len(rows) - 1} of {meta['total_rows']} · page {meta['page']}/{meta['pages']}" + ("" if count_only else " · ask for the next page by setting page+1") + "_")
    if r.truncated: out.append("_Result list was truncated at the tool's row limit; narrow the query for completeness._")
    out += [f"> {w}" for w in r.warnings]
    return "\n\n".join(out), meta


def evidence_table(evs: list[Evidence], tz: str, limit: int = 25) -> str:
    ranked = sorted(evs, key=lambda e: (_SEV.get(e.severity, 3), e.ts.timestamp() if e.ts else 9e18))[:limit]
    rows = [{"ID": e.id, "Time": fmt_ts(e.ts, tz), "Source": e.source, "Service": e.service or "-", "Severity": e.severity, "Signal": e.message.split("\n")[0][:160], "Link": e.url or ""} for e in ranked]
    t = md_table(["ID", "Time", "Source", "Service", "Severity", "Signal", "Link"], rows)
    return t + (f"\n\n_Showing {limit} of {len(evs)} evidence items (most severe first)._" if len(evs) > limit else "")


def timeline(evs: list[Evidence], tz: str, limit: int = 30) -> str:
    timed = sorted((e for e in evs if e.ts), key=lambda e: e.ts)
    if not timed: return "_No timestamped evidence._"
    step = max(1, math.ceil(len(timed) / limit)); shown = timed[::step][:limit] if len(timed) > limit else timed
    lines = [f"- `{fmt_ts(e.ts, tz)}` · **{e.source}** · [{e.id}] {e.message.split(chr(10))[0][:140]}" for e in shown]
    return "\n".join(lines) + (f"\n\n_Timeline sampled: {len(shown)} of {len(timed)} events._" if len(shown) < len(timed) else "")


def source_status(results: list[ToolResult]) -> str:
    rows = [{"Tool": r.tool, "Result": ("error: " + r.error[:120]) if r.error else f"{len(r.rows)} row(s), {len(r.evidence)} evidence", "Time": f"{r.elapsed_ms:.0f} ms" + (" (cached)" if r.cached else "")} for r in results]
    return md_table(["Tool", "Result", "Time"], rows)


def footer(timings: dict, model: str | None, mode: str) -> str:
    parts = [f"{timings['total_ms']:.0f} ms total", f"tools {timings.get('tools_ms', 0):.0f} ms"]
    if timings.get("rag_ms"): parts.append(f"rag {timings['rag_ms']:.0f} ms")
    if timings.get("llm_ms"): parts.append(f"llm {timings['llm_ms']:.0f} ms")
    return f"<sub>{' · '.join(parts)} · " + (f"model {model}" if model else ("fast path — no LLM or RAG used" if mode == "fast" else "no LLM used")) + "</sub>"
