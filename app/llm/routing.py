"""Mode- and task-aware model selection. Pure logic (no I/O) so it is fully unit-testable.
Eligibility is decided by LLM_MODE first and can never be overridden by scoring."""
from __future__ import annotations
import re, time
from dataclasses import dataclass, field
from enum import Enum


class Mode(str, Enum):
    HYBRID = "hybrid"; AUTO = "auto"; PAID = "paid"; FREE = "free"; LOCAL = "local"; BUILTIN = "builtin"

    @classmethod
    def parse(cls, v: str) -> "Mode":
        try: return cls((v or "hybrid").strip().lower())
        except ValueError: raise ValueError(f"LLM_MODE must be one of {[m.value for m in cls]}, got {v!r}")


class Task(str, Enum):
    LOOKUP = "lookup"          # simple list/count/status -> never needs an LLM
    CLASSIFY = "classify"      # NLP classification (rules first)
    SUMMARIZE = "summarize"    # log summarisation
    INVESTIGATE = "investigate"
    RCA = "rca"
    RAG_SYNTH = "rag_synth"
    FOLLOWUP = "followup"
    JUDGE = "judge"            # quality judge (must differ from the generator)
    AGENT = "agent"            # LLM-chosen tool calls


@dataclass(frozen=True)
class TaskProfile:
    min_capability: float      # models below this are not chosen unless nothing else exists (then best-effort, flagged degraded)
    prefer: str                # "cheap" (fast/light first) | "strong" (most capable first)
    needs_json: bool = True
    out_tokens: int = 1200


PROFILES = {
    Task.LOOKUP: TaskProfile(0, "cheap", False, 200), Task.CLASSIFY: TaskProfile(1.5, "cheap", True, 200),
    Task.SUMMARIZE: TaskProfile(2.0, "cheap", True, 600), Task.FOLLOWUP: TaskProfile(3.5, "cheap", True, 900),
    Task.RAG_SYNTH: TaskProfile(3.5, "cheap", True, 900), Task.AGENT: TaskProfile(4.0, "strong", True, 500),
    Task.INVESTIGATE: TaskProfile(4.0, "strong", True, 1400), Task.RCA: TaskProfile(5.0, "strong", True, 1800),
    Task.JUDGE: TaskProfile(4.0, "strong", True, 500),
}


@dataclass
class ModelInfo:
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
    provider: str              # ollama | gemini | paid
=======
    provider: str              # ollama | gemini | copilot | paid
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    provider: str              # ollama | gemini | paid
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    provider: str              # ollama | gemini | copilot | paid
=======
    provider: str              # ollama | gemini | paid
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    model: str
    billing: str               # local | free | paid
    capability: float          # 0-10 heuristic (see estimate_capability); override per model if you know better
    ctx_window: int            # tokens
    cost_per_1k: float = 0.0

    @property
    def key(self): return (self.provider, self.model)
    @property
    def is_cloud(self): return self.provider != "ollama"


def estimate_capability(provider: str, model: str) -> tuple[float, int]:
    """Honest heuristics, not benchmarks: parameter count for local models, family/tier names for cloud ones."""
    m = model.lower()
    if provider == "ollama":
        sz = re.search(r"(\d+(?:\.\d+)?)b", m); b = float(sz.group(1)) if sz else 7.0
        return min(6.0, 1.0 + b * 0.5), 8192 if b < 14 else 16384
    if provider == "gemini":
        if "pro" in m: return 8.5, 1_000_000
        if "lite" in m: return 6.0, 1_000_000
        if "flash" in m: return 7.0, 1_000_000
        return 6.0, 1_000_000
    return 8.0, 128_000


def build_catalog(settings) -> list[ModelInfo]:
    out = []
    for m in settings.gemini_model_list():
        c, ctx = estimate_capability("gemini", m)
        out.append(ModelInfo("gemini", m, "paid" if settings.gemini_tier == "paid" else "free", c, ctx, 0.0004 if settings.gemini_tier == "paid" else 0.0))
    for m in settings.ollama_model_list():
        c, ctx = estimate_capability("ollama", m); out.append(ModelInfo("ollama", m, "local", c, ctx))
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
    for m in settings.copilot_model_list():
        c, ctx = estimate_capability("copilot", m); out.append(ModelInfo("copilot", m, "paid", c, ctx, 0.002))
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
    for m in settings.copilot_model_list():
        c, ctx = estimate_capability("copilot", m); out.append(ModelInfo("copilot", m, "paid", c, ctx, 0.002))
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    for m in settings.paid_model_list():
        c, ctx = estimate_capability("paid", m); out.append(ModelInfo("paid", m, "paid", c, ctx, 0.002))
    return out


def eligible(mode: Mode, m: ModelInfo, allow_paid: bool) -> bool:
    if mode == Mode.BUILTIN: return False
    if mode == Mode.LOCAL: return m.billing == "local"
    if mode == Mode.FREE: return m.billing in ("local", "free")
    if mode == Mode.PAID: return m.billing == "paid"
    return m.billing != "paid" or allow_paid          # hybrid / auto: paid only when explicitly allowed


@dataclass
class ModelStats:
    ok: int = 0; fail: int = 0; quality_fail: int = 0; ema_ms: float = 0.0

    def success_rate(self) -> float: return (self.ok + 1) / (self.ok + self.fail + 2)      # Laplace-smoothed
    def record(self, ok: bool, ms: float = 0.0):
        if ok: self.ok += 1; self.ema_ms = ms if not self.ema_ms else 0.7 * self.ema_ms + 0.3 * ms
        else: self.fail += 1


def score(m: ModelInfo, prof: TaskProfile, mode: Mode, st: ModelStats) -> float:
    s = m.capability * 10 if prof.prefer == "strong" else -m.capability * 2
    s -= m.cost_per_1k * 400 + (st.ema_ms / 1000) * (2 if prof.prefer == "cheap" else 0.5)
    s += (st.success_rate() - 0.5) * 20 - st.quality_fail * 6
    if mode == Mode.HYBRID:      # local for light work, free cloud for heavy reasoning, paid last
        s += 15 if (m.billing == "local" and prof.prefer == "cheap") else 0
        s += 12 if (m.billing == "free" and prof.prefer == "strong") else 0
        s -= 100 if m.billing == "paid" else 0          # paid is always the last resort in hybrid
    return s


def rank(catalog: list[ModelInfo], mode: Mode, task: Task, *, allow_paid: bool, stats: dict, usable, est_tokens: int = 0, exclude=(), degrade: str = "best") -> tuple[list[ModelInfo], list[str]]:
    """Returns (ordered candidates, notes). `usable(m)` reports availability/health. Never returns an ineligible model."""
    prof, notes, pool = PROFILES[task], [], []
    for m in catalog:
        if m.key in exclude or not eligible(mode, m, allow_paid) or not usable(m): continue
        if est_tokens and est_tokens + prof.out_tokens > m.ctx_window: notes.append(f"{m.model}: context window too small for ~{est_tokens} tokens"); continue
        pool.append(m)
    order = {m.key: i for i, m in enumerate(catalog)}
    key = lambda m: (-score(m, prof, mode, stats.get(m.key, ModelStats())), order[m.key])
    good = sorted((m for m in pool if m.capability >= prof.min_capability), key=key)
    weak = sorted((m for m in pool if m.capability < prof.min_capability), key=lambda m: (-m.capability, order[m.key]))
    if degrade == "all": return good + weak, notes
    if not good and weak and degrade == "best":
        notes.append(f"no eligible model meets the capability needed for {task.value}; using best available ({weak[0].model}) — result will be validated strictly")
        return weak[:1], notes
    return good, notes
