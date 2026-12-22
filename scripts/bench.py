"""Measures ObserveOps's OWN overhead with mocked integrations (zero upstream latency). Real API latency (Datadog, AWS, ...) is not
included and must be measured in your environment (see /metrics for live numbers). Run from the repo root: python scripts/bench.py"""
import asyncio, statistics, sys, tempfile, time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.agent import Agent
from app.integrations.registry import Registry
from app.models import ToolResult
from app.nlp.planner import Planner
from app.security import AuditLog, Principal
from tests.helpers import Fake, StubLLM, mk_settings

def pct(v, p): v = sorted(v); return v[min(len(v) - 1, int(len(v) * p))]
def line(name, v): print(f"{name:<46} n={len(v):<5} p50={statistics.median(v):8.3f} ms  p95={pct(v, .95):8.3f} ms  max={max(v):8.3f} ms")

async def main():
    tmp = Path(tempfile.mkdtemp()); s = mk_settings(tmp); pl = Planner(s); now = datetime.now(timezone.utc); av = {"datadog", "aws", "jira", "twilio"}
    qs = ["Show yesterday's Datadog P1 alerts", "Investigate NOCOPS-11231", "Why did AWS costs spike yesterday?", "Check Twilio delivery failures in the last 6 hours", "Find similar OTA contractor mapping failures"]
    t = []
    for _ in range(300):
        for q in qs:
            a = time.perf_counter(); pl.plan(q, av, now); t.append((time.perf_counter() - a) * 1000)
    line("deterministic intent+entities+plan", t)
    dd = Fake("datadog", {"alerts": lambda **k: ToolResult("datadog.alerts", ["Alert"], [{"Alert": f"a{i}"} for i in range(50)], "50")}, s)
    ag = Agent(s, Registry(s, {"datadog": dd}), StubLLM(available=False), None, AuditLog(tmp / "a.jsonl")); p = Principal("b", ["*"], True)
    cold, warm = [], []
    for i in range(100):
        ag.cache.clear(); a = time.perf_counter(); await ag.handle("show datadog alerts today", p, f"c{i}"); cold.append((time.perf_counter() - a) * 1000)
    for i in range(100):
        a = time.perf_counter(); await ag.handle("show datadog alerts today", p, f"w{i}"); warm.append((time.perf_counter() - a) * 1000)
    line("fast path, uncached (mock integration, 0 ms API)", cold); line("fast path, cached", warm)
    print("\nNote: add real API latency on top of the uncached figure; investigations add LLM time, which depends on your models/hardware.")
asyncio.run(main())
