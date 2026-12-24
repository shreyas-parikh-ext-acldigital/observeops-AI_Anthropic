from datetime import datetime, timezone
import pytest
from app.nlp.entities import extract_entities
from app.nlp.intent import detect_intent
from app.nlp.planner import Planner, SessionCtx
from app.nlp.timeparse import parse_time
from tests.helpers import mk_settings

NOW = datetime(2026, 12, 20, 10, 30, 45, tzinfo=timezone.utc)
ALL = {"datadog", "aws", "jira", "twilio", "grafana", "confluence", "kubernetes", "mongodb"}


def test_yesterday_and_relative_windows():
    y = parse_time("show yesterday's alerts", NOW, "UTC")
    assert (y.start.day, y.end.day, y.start.hour) == (19, 20, 0)
    r = parse_time("failures in the last 6 hours", NOW, "UTC")
    assert (r.end - r.start).total_seconds() == 6 * 3600 and r.end.second == 0      # minute-floored => stable cache keys
    assert parse_time("past 90 minutes", NOW).start.minute == 0
    assert parse_time("nothing temporal here", NOW) is None


def test_timezone_changes_yesterday():
    y = parse_time("yesterday", NOW, "Asia/Kolkata")           # IST day 19th 00:00 = 18th 18:30 UTC
    assert (y.start.day, y.start.hour, y.start.minute) == (18, 18, 30)


def test_last_week_and_iso():
    lw = parse_time("last week", NOW, "UTC"); assert lw.start.weekday() == 0 and (lw.end - lw.start).days == 7
    d = parse_time("on 2026-12-01", NOW, "UTC"); assert d.start.day == 1 and (d.end - d.start).days == 1


def test_entities():
    e = extract_entities("Investigate nocops-11231, trace id 4bf92f3577b34da6a3ce929d0e0e4736 P1 sev2 api-gateway 5xx lambda", ["api-gateway"])
    assert e.tickets == ["NOCOPS-11231"] and "P1" in e.priorities and "P2" in e.priorities
    assert e.trace_ids == ["4bf92f3577b34da6a3ce929d0e0e4736"] and e.services == ["api-gateway"]
    assert {"apigateway", "5xx", "lambda"} <= set(e.topics) and "jira" in e.integrations


def test_aws_log_group_arn_is_not_mistaken_for_a_jira_key():
    query = "check AWS logs for arn:aws:logs:us-east-1:637770618753:log-group:/aws/eks/Datacontrol-Stag"
    e = extract_entities(query)
    assert e.tickets == []
    assert e.integrations == ["aws"]


@pytest.mark.parametrize("q,intent", [
    ("Show yesterday's Datadog P1 alerts", "LIST"), ("Investigate NOCOPS-11231", "INVESTIGATE"), ("Why did AWS costs spike yesterday?", "INVESTIGATE"),
    ("Find similar OTA contractor mapping failures", "SIMILAR"), ("Correlate API Gateway 5xx errors with Lambda and Datadog", "CORRELATE"),
    ("Check Twilio delivery failures in the last 6 hours", "LIST"), ("how many open jira tickets", "COUNT"), ("RCA for NOCOPS-7", "RCA"), ("hello", "CHAT")])
def test_intents(q, intent):
    assert detect_intent(q, extract_entities(q)).name == intent


def plan(q, avail=ALL, **kw): return Planner(mk_settings("/tmp/x")).plan(q, avail, NOW, **kw)


def test_planner_routes_the_six_examples():
    p = plan("Show yesterday's Datadog P1 alerts")
    assert p.mode == "fast" and p.steps[0].tool == "datadog.alerts" and p.steps[0].args["priority"] == "P1" and p.steps[0].args["window"].label == "yesterday"
    p = plan("Investigate NOCOPS-11231"); assert (p.mode, p.steps[0].tool, p.use_rag) == ("investigate", "jira.get_issue", True)
    p = plan("Why did AWS costs spike yesterday?"); assert p.mode == "investigate" and p.steps[0].tool == "aws.cost_spike"
    p = plan("Find similar OTA contractor mapping failures"); assert p.mode == "similar" and p.use_rag and "OTA contractor mapping failures" in p.steps[0].args["text"]
    p = plan("Correlate API Gateway 5xx errors with Lambda and Datadog")
    assert p.mode == "correlate" and {s.tool for s in p.steps} >= {"aws.cw_metric", "datadog.alerts", "datadog.logs_search"}
    p = plan("Check Twilio delivery failures in the last 6 hours"); assert p.mode == "fast" and p.steps[0].tool == "twilio.failed_messages"


def test_planner_routes_cloudwatch_and_datadog_log_queries_to_log_tools():
    arn = "arn:aws:logs:us-east-1:637770618753:log-group:/aws/eks/Datacontrol-Stag"
    aws = plan(f"check AWS logs for {arn}")
    assert aws.mode == "fast"
    assert [(step.tool, step.args["log_group"]) for step in aws.steps] == [("aws.logs_insights", arn)]

    combined = plan(f"Investigate NOCOPS-11231 with AWS logs for {arn}")
    assert [(step.tool, step.args.get("key") or step.args.get("log_group")) for step in combined.steps] == [
        ("jira.get_issue", "NOCOPS-11231"),
        ("aws.logs_insights", arn),
    ]

    datadog = plan("check Datadog logs for service:payments in the last 6 hours")
    assert datadog.mode == "fast"
    assert len(datadog.steps) == 1
    assert datadog.steps[0].tool == "datadog.logs_search"
    assert datadog.steps[0].args["query"] == "status:error service:payments"
    assert datadog.steps[0].args["window"].label == "last 6 hours"
    assert plan("check AWS logs").clarification == "For AWS CloudWatch Logs, include a log group name or ARN."


def test_unavailable_integration_is_reported_not_guessed():
    p = plan("show datadog alerts", avail={"jira"}); assert p.mode == "clarify" and "not configured" in p.clarification


def test_followup_inherits_context():
    prev = SessionCtx(["datadog"], parse_time("yesterday", NOW), [], ["P1"])
    p = plan("what about those in the last 6 hours", prev=prev)
    assert p.mode == "fast" and p.steps[0].tool == "datadog.alerts" and p.steps[0].args["priority"] == "P1"


def test_count_and_status_flags():
    assert plan("how many datadog alerts today").count_only is True
