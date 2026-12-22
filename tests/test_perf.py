import statistics, time
from datetime import datetime, timezone
from app.nlp.planner import Planner
from tests.helpers import mk_settings


def test_deterministic_planning_meets_100ms_target(tmp_path):
    """Real measurement (not a mock): 500 plans over common patterns. Thresholds are generous to avoid CI flakiness; typical values are far lower."""
    pl, now, av = Planner(mk_settings(tmp_path)), datetime.now(timezone.utc), {"datadog", "aws", "jira", "twilio", "azure"}
    qs = ["Show yesterday's Datadog P1 alerts", "Investigate NOCOPS-11231", "Why did AWS costs spike yesterday?", "Check Twilio delivery failures in the last 6 hours", "Correlate API Gateway 5xx errors with Lambda and Datadog"]
    ts = []
    for _ in range(100):
        for q in qs:
            a = time.perf_counter(); pl.plan(q, av, now); ts.append((time.perf_counter() - a) * 1000)
    ts.sort(); assert statistics.median(ts) < 20 and ts[int(len(ts) * .95)] < 100, (statistics.median(ts), ts[int(len(ts) * .95)])
