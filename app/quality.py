"""Deterministic response-quality evaluator. A model never approves its own output: every check here is plain Python over the
collected evidence. Blocking failures trigger remediation (more evidence / corrected prompt / different model); advisory ones are disclosed."""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

_OVERCLAIM = re.compile(r"\b(definitely|certainly|undoubtedly|conclusively|proven|proves|(?:is|was) the root cause|confirmed (?:the )?root cause)\b", re.I)
_RELATION = re.compile(r"\b(upstream|downstream|depends? on|dependency|caused by|propagat\w*|cascad\w*)\b", re.I)
_PERMANENT = re.compile(r"not configured|not permitted|not allow|401|403|credentials|authentication|unauthor|unknown (tool|argument|integration)|invalid|forbidden", re.I)


def is_retryable(error: str | None) -> bool:
    """Transient failures (timeouts, 5xx, rate limits) are worth re-querying; permission/argument/config errors never are."""
    return bool(error) and not _PERMANENT.search(error)


@dataclass
class Check:
    id: str; passed: bool; detail: str = ""; blocking: bool = True


@dataclass
class QualityReport:
    checks: list[Check] = field(default_factory=list)
    retryable_steps: list[str] = field(default_factory=list)      # tools that failed transiently and may be re-run for more evidence

    @property
    def failed(self) -> list[Check]: return [c for c in self.checks if not c.passed]
    @property
    def blocking_failed(self) -> list[Check]: return [c for c in self.failed if c.blocking]
    @property
    def ok(self) -> bool: return not self.blocking_failed
    @property
    def score(self) -> float: return round(sum(c.passed for c in self.checks) / max(1, len(self.checks)), 2)

    def correction_text(self) -> str:
        return "Your previous answer failed these checks — fix them using ONLY the provided evidence:\n" + "\n".join(f"- {c.id}: {c.detail}" for c in self.blocking_failed)

    def summary(self) -> list[dict]:
        return [{"check": c.id, "passed": c.passed, "detail": c.detail, "blocking": c.blocking} for c in self.checks]


def _texts(a: dict) -> list[tuple[str, list[str]]]:
    return [(x["text"], x["evidence"]) for x in a.get("observations", [])] + [(h["text"], h["evidence"]) for h in a.get("hypotheses", [])]


def evaluate(*, mode: str, planned: list[str], results, store, rep, raw, analysis: dict, gate_ok: bool, service_map: dict, valid_r: set, now: datetime | None = None) -> QualityReport:
    now, q, C = now or datetime.now(timezone.utc), QualityReport(), None
    add = lambda id, ok, detail="", blocking=True: q.checks.append(Check(id, ok, detail, blocking))
    has_model = raw is not None

    # 10. schema
    ok = (not has_model) or (isinstance(raw, dict) and all(isinstance(raw.get(k, []), list) for k in ("observations", "hypotheses", "gaps", "next_steps")))
    add("schema", ok, "" if ok else "response is not the required JSON object with list fields observations/hypotheses/gaps/next_steps")

    # 5. evidence ids valid
    bad = []
    if has_model and isinstance(raw, dict):
        valid = set(store.by_id)
        for sec in ("observations", "hypotheses"):
            for it in raw.get(sec, []) or []:
                if isinstance(it, dict): bad += [i for i in (it.get("evidence") or []) if i not in valid] + [i for i in (it.get("precedent") or []) if i not in valid_r]
    add("evidence_ids_valid", not bad, f"unknown evidence/document IDs cited: {sorted(set(map(str, bad)))[:6]}" if bad else "")

    # 4. conclusions supported (uncited statements were dropped by validate_analysis)
    add("supported_conclusions", analysis.get("dropped", 0) == 0, f"{analysis.get('dropped')} statement(s) had no valid evidence citation" if analysis.get("dropped") else "")

    # 1. answers the question
    useful = bool(analysis.get("observations") or analysis.get("hypotheses") or analysis.get("gaps"))
    add("answers_question", useful or not store.items, "no findings, hypotheses or stated gaps were produced")

    # 2/3. required integrations queried
    failed = [r for r in results if r.error]
    run = {r.tool for r in results}
    missing = [t for t in planned if t not in run]
    q.retryable_steps = [r.tool for r in failed if is_retryable(r.error)]
    add("required_integrations", not failed and not missing, ("failed: " + ", ".join(f"{r.tool} ({(r.error or '')[:60]})" for r in failed) if failed else "") + (f" not run: {missing}" if missing else ""), blocking=False)
    okr = [r for r in results if not r.error]
    add("completeness", bool(store.items) and (len(okr) / max(1, len(results))) >= 0.5, f"{len(okr)}/{len(results)} tool calls succeeded; {len(store.items)} evidence items", blocking=False)

    # 6. timestamps consistent
    problems = [e.id for e in store.items if e.ts and e.ts > now + timedelta(minutes=5)]
    err_ts = sorted(e.ts for e in store.items if e.ts and e.is_error_like() and e.kind not in ("ticket", "message", "doc"))
    onset = err_ts[0] if err_ts else None
    for text, ids in [(h["text"], h["evidence"]) for h in analysis.get("hypotheses", [])]:
        ts = [store.by_id[i].ts for i in ids if i in store.by_id and store.by_id[i].ts]
        if onset and ts and min(ts) > onset + timedelta(minutes=15): problems.append(f"hypothesis '{text[:40]}…' cites only evidence from >15 min after the first error signal")
    add("timestamps_consistent", not problems, "; ".join(map(str, problems))[:300])

    # 7. service relationships supported
    known = sorted({s for u, ds in service_map.items() for s in [u, *ds]}, key=len, reverse=True)
    edges = {frozenset((u, d)) for u, ds in service_map.items() for d in ds} | {frozenset((d["upstream"], d["downstream"])) for d in rep.dependencies}
    unsupported = []
    for text, _ in _texts(analysis):
        if _RELATION.search(text):
            named = [s for s in known if s.lower() in text.lower()]
            for i in range(len(named)):
                for j in range(i + 1, len(named)):
                    if frozenset((named[i], named[j])) not in edges: unsupported.append(f"{named[i]}↔{named[j]}")
    add("service_relationships_supported", not unsupported, f"dependency claimed between services with no configured/observed relationship: {unsupported[:3]}" if unsupported else "")

    # 8. root cause justified
    over = [t[:50] for t, _ in _texts(analysis) if _OVERCLAIM.search(t)]
    gated = bool(analysis.get("hypotheses")) and not gate_ok
    add("root_cause_justified", not over and not gated, ("over-confident wording: " + "; ".join(over) if over else "") + ("hypotheses present without cross-source evidence" if gated else ""))

    # 9. limitations disclosed (renderer also lists failed sources; the model must state analytic gaps when nothing is established)
    need_gaps = mode == "rca" and not analysis.get("hypotheses") or bool(analysis.get("hypotheses")) and not analysis.get("gaps")
    add("limitations_disclosed", not need_gaps or bool(analysis.get("gaps")), "state what is missing or unverified (gaps)", blocking=False)
    return q
