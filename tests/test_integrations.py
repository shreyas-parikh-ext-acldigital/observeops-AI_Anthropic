from datetime import datetime, timedelta, timezone
import base64
import pytest
from app.integrations.aws import AWS
from app.integrations.datadog import Datadog
from app.integrations.jira import Jira, adf_text
from app.integrations.twilio import Twilio
from app.integrations.confluence import Confluence
from app.integrations.grafana import Grafana
from app.models import IntegrationError, TimeRange
from tests.helpers import mk_settings, transport, window


def ts(dt): return int(dt.timestamp())


async def test_datadog_alerts_priority_recovery_links(tmp_path):
    w = window(); t1 = w.start + timedelta(hours=1); rec = t1 + timedelta(minutes=12); t2 = w.start + timedelta(hours=3)
    events = {"events": [
        {"title": "[Triggered on {host:a}] [P1] CPU high on payments", "date_happened": ts(t1), "alert_type": "error", "monitor_id": 11, "url": "/event/event?id=1", "tags": ["service:payments"]},
        {"title": "[Recovered on {host:a}] [P1] CPU high on payments", "date_happened": ts(rec), "alert_type": "success", "monitor_id": 11},
        {"title": "[Triggered] Disk almost full", "date_happened": ts(t2), "alert_type": "warning", "monitor_id": 22, "tags": []},
        {"title": "A random deploy event", "date_happened": ts(t2), "alert_type": "info"}]}
    t = transport({"/api/v1/events": events, "/api/v1/monitor/22": {"priority": 2}})
    dd = Datadog(mk_settings(tmp_path, DD_API_KEY="a", DD_APP_KEY="b"), t)
    r = await dd.call("alerts", {"window": w})
    assert len(r.rows) == 2
    p1 = next(x for x in r.rows if x["Priority"] == "P1")
    assert p1["Status"] == "Recovered" and p1["Duration"] == "12m 0s" and p1["Link"] == "https://app.datadoghq.com/event/event?id=1" and "CPU high on payments" in p1["Alert"]
    p2 = next(x for x in r.rows if x["Priority"] == "P2")                 # priority resolved via monitor lookup
    assert p2["Status"].startswith("Triggered") and p2["Link"].endswith("/monitors/22")
    only = await dd.call("alerts", {"window": w, "priority": "P1"}); assert len(only.rows) == 1
    assert all(r.evidence) and r.evidence[0].source == "datadog" and r.evidence[0].service == "payments"
    assert {q.method for q in t.seen} == {"GET"}
    assert "DD-API-KEY" in t.seen[0].headers


async def test_aws_logs_insights_accepts_arn_and_uses_its_region(tmp_path):
    class FakeLogs:
        def __init__(self):
            self.query = None

        def start_query(self, **kwargs):
            self.query = kwargs
            return {"queryId": "query-1"}

        def get_query_results(self, **kwargs):
            return {"status": "Complete", "results": []}

    arn = "arn:aws:logs:us-east-1:637770618753:log-group:/aws/eks/Datacontrol-Stag:*"
    logs = FakeLogs()
    aws = AWS(mk_settings(tmp_path, AWS_REGION="us-west-2"))
    clients = []
    aws._c = lambda service, region_name=None: clients.append((service, region_name)) or logs

    result = await aws.call("logs_insights", {"log_group": arn, "window": window()})

    assert clients == [("logs", "us-east-1")]
    assert logs.query["logGroupIdentifiers"] == [arn.removesuffix(":*")]
    assert "logGroupName" not in logs.query
    assert result.rows == []


async def test_datadog_logs_search_extracts_ids_via_allowlisted_post(tmp_path):
    w = window()
    body = {"data": [{"attributes": {"timestamp": w.start.isoformat(), "message": "boom", "status": "error", "service": "api", "attributes": {"dd": {"trace_id": "123abc"}, "request_id": "r-1"}}}]}
    t = transport({"/api/v2/logs/events/search": body})
    r = await Datadog(mk_settings(tmp_path, DD_API_KEY="a", DD_APP_KEY="b"), t).call("logs_search", {"window": w, "query": "status:error"})
    assert r.evidence[0].ids == {"trace_id": "123abc", "request_id": "r-1"} and r.evidence[0].severity == "error"
    assert t.seen[0].method == "POST"


async def test_unknown_tool_and_arg_rejected(tmp_path):
    dd = Datadog(mk_settings(tmp_path, DD_API_KEY="a", DD_APP_KEY="b"), transport({}))
    with pytest.raises(IntegrationError): await dd.call("delete_monitor", {})
    with pytest.raises(IntegrationError): await dd.call("alerts", {"window": window(), "evil": 1})


async def test_twilio_failures_masked_and_filtered(tmp_path):
    w = window(); d = (w.start + timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    msgs = {"messages": [{"sid": "SM1", "to": "+15551234567", "status": "undelivered", "error_code": 30003, "error_message": None, "date_sent": d},
                         {"sid": "SM2", "to": "whatsapp:+15557654321", "status": "failed", "error_code": 63016, "error_message": "Template mismatch", "date_sent": d},
                         {"sid": "SM3", "to": "+15550000000", "status": "delivered", "date_sent": d}]}
    t = transport({"/2010-04-01/Accounts/ACx/Messages.json": msgs})
    r = await Twilio(mk_settings(tmp_path, TWILIO_ACCOUNT_SID="ACx", TWILIO_AUTH_TOKEN="tok"), t).call("failed_messages", {"window": w})
    assert [x["Message SID"] for x in r.rows] == ["SM1", "SM2"] and "1234567" not in str(r.rows) and r.rows[0]["Reason"] == "Unreachable destination handset"
    assert r.rows[1]["Channel"] == "WhatsApp" and "2 failed/undelivered of 3" in r.summary
    st = await Twilio(mk_settings(tmp_path, TWILIO_ACCOUNT_SID="ACx", TWILIO_AUTH_TOKEN="tok"), t).call("message_stats", {"window": w})
    assert {x["Status"]: x["Count"] for x in st.rows} == {"undelivered": 1, "failed": 1, "delivered": 1}


async def test_jira_issue_and_search(tmp_path):
    adf = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "OTA mapping failed. request id 3f2b8c1e-aaaa-bbbb-cccc-1234567890ab"}]}]}
    assert "OTA mapping failed" in adf_text(adf)
    issue = {"fields": {"summary": "OTA contractor mapping failing", "status": {"name": "Open"}, "priority": {"name": "Highest"}, "created": "2026-12-19T08:15:00.000+0000",
                        "updated": "2026-12-19T09:00:00.000+0000", "description": adf, "labels": ["ota"], "components": []}}
    t = transport({"/rest/api/3/issue/NOCOPS-1/comment": {"comments": [{"author": {"displayName": "Ann"}, "created": "2026-12-19T08:30:00.000+0000", "body": "checking"}]},
                   "/rest/api/3/issue/NOCOPS-1": issue,
                   "/rest/api/3/search/jql": {"issues": [{"key": "NOCOPS-2", "fields": {"summary": "similar", "status": {"name": "Done"}, "priority": {"name": "High"}, "created": "2026-12-01T00:00:00.000+0000"}}]}})
    j = Jira(mk_settings(tmp_path, JIRA_BASE_URL="https://x.atlassian.net", JIRA_EMAIL="e@x.com", JIRA_API_TOKEN="t"), t)
    r = await j.call("get_issue", {"key": "nocops-1"})
    tk = r.evidence[0]
    assert tk.kind == "ticket" and tk.ts.hour == 8 and tk.ids["request_id"] == "3f2b8c1e-aaaa-bbbb-cccc-1234567890ab" and tk.severity == "error"
    assert len(r.evidence) == 2 and any(x["Field"] == "Status" and x["Value"] == "Open" for x in r.rows)
    s = await j.call("search", {"text": 'OTA "mapping"', "open_only": True})
    jql = [q for q in t.seen if "search" in q.url.path][0].url.params["jql"]
    assert 'text ~ "OTA \\"mapping\\""' in jql and "statusCategory != Done" in jql and s.rows[0]["Link"].endswith("/browse/NOCOPS-2")
    with pytest.raises(IntegrationError): await j.call("get_issue", {"key": "bad key; DROP"})


async def test_confluence_and_grafana(tmp_path):
    t = transport({"/wiki/rest/api/search": {"results": [{"title": "OTA runbook", "url": "/spaces/OPS/pages/1/OTA", "excerpt": "restart @@@hl@@@mapper@@@endhl@@@", "lastModified": "2026-11-01T00:00:00Z"}]}})
    c = Confluence(mk_settings(tmp_path, JIRA_BASE_URL="https://jira.example", JIRA_EMAIL="jira@example", JIRA_API_TOKEN="jira-token",
                               CONFLUENCE_BASE_URL="https://x.atlassian.net/wiki", CONFLUENCE_EMAIL="confluence@example", CONFLUENCE_API_TOKEN="confluence-token"),
                   t)
    r = await c.call("search", {"query": "ota"}); assert r.rows[0]["Link"] == "https://x.atlassian.net/wiki/spaces/OPS/pages/1/OTA" and "mapper" in r.rows[0]["Excerpt"] and "@@@" not in r.rows[0]["Excerpt"]
    assert base64.b64decode(t.seen[0].headers["authorization"].split()[1]).decode() == "confluence@example:confluence-token"
    assert Confluence(mk_settings(tmp_path, JIRA_BASE_URL="https://jira.example", JIRA_EMAIL="jira@example", JIRA_API_TOKEN="jira-token")).configured()
    g = Grafana(mk_settings(tmp_path, GRAFANA_URL="https://g.test", GRAFANA_TOKEN="t"), transport({"/api/alertmanager/grafana/api/v2/alerts": [
        {"labels": {"alertname": "HighLatency", "severity": "critical", "service": "api"}, "annotations": {"summary": "p99 high"}, "startsAt": "2026-12-19T10:00:00Z", "status": {"state": "active"}, "generatorURL": "https://g.test/alerting/1"}]}))
    r = await g.call("alerts", {}); assert r.rows[0]["Alert"] == "HighLatency" and r.evidence[0].severity == "critical"


class FakeCW:
    def __init__(self, pts): self.pts = pts
    def list_metrics(self, **kw): return {"Metrics": [{"Dimensions": [{"Name": "ApiName", "Value": "orders-api"}]}]}
    def get_metric_data(self, **kw):
        return {"MetricDataResults": [{"Id": "m0", "Timestamps": [t for t, _ in self.pts], "Values": [v for _, v in self.pts]}]}
    def describe_alarms(self, **kw): return {"MetricAlarms": [{"AlarmName": "orders-5xx", "StateValue": "ALARM", "Namespace": "AWS/ApiGateway", "MetricName": "5XXError", "StateUpdatedTimestamp": datetime(2026, 12, 19, 10, tzinfo=timezone.utc), "StateReason": "Threshold crossed"}]}


class FakeCE:
    def get_cost_and_usage(self, **kw):
        days = [datetime(2026, 12, 12 + i).date().isoformat() for i in range(8)]
        grp = lambda svc, vals: [(d, svc, v) for d, v in zip(days, vals)]
        rows = grp("AWS Lambda", [10] * 7 + [95]) + grp("Amazon S3", [5] * 8)
        res = []
        for d in days:
            res.append({"TimePeriod": {"Start": d}, "Groups": [{"Keys": [s], "Metrics": {"UnblendedCost": {"Amount": str(v)}}} for dd, s, v in rows if dd == d]})
        return {"ResultsByTime": res}


async def test_aws_cost_spike_and_metrics(tmp_path):
    t0 = datetime(2026, 12, 19, 10, tzinfo=timezone.utc)
    pts = [(t0 + timedelta(minutes=5 * i), 0.0) for i in range(6)]; pts[3] = (pts[3][0], 14.0)
    fake = {"ce": FakeCE(), "cloudwatch": FakeCW(pts)}
    aws = AWS(mk_settings(tmp_path, AWS_REGION="us-east-1"), lambda svc: fake[svc])
    w = window()
    w.start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    w.end = datetime(2026, 12, 20, tzinfo=timezone.utc)
    r = await aws.call("cost_spike", {"window": w})
    assert r.rows[0]["Date"] == "2026-12-19" and r.rows[0]["Service"] == "AWS Lambda" and r.rows[0]["Delta"] == 85.0 and r.rows[0]["Change"] == "+850%" and r.evidence[0].kind == "cost"
    assert not any(x["Service"] == "Amazon S3" for x in r.rows)               # unchanged services excluded
    m = await aws.call("cw_metric", {"window": w, "namespace": "AWS/ApiGateway", "metric": "5XXError"})
    assert m.rows[0]["Series"] == "ApiName=orders-api" and m.rows[0]["Peak"] == 14.0 and len(m.evidence) == 1 and m.evidence[0].service == "orders-api"
    al = await aws.call("cw_alarms", {"state": "ALARM"}); assert al.rows[0]["Alarm"] == "orders-5xx"


async def test_aws_cost_spike_compares_each_selected_day_with_seven_calendar_days(tmp_path):
    costs = {
        "AWS Lambda": {f"2026-12-{day}": 10 for day in range(11, 18)} | {"2026-12-18": 40, "2026-12-19": 25},
        "Amazon S3": {f"2026-12-{day}": 5 for day in range(11, 20)},
        "Amazon DynamoDB": {"2026-12-17": 70},
    }

    class RangeCE:
        def get_cost_and_usage(self, **kw):
            start = datetime.fromisoformat(kw["TimePeriod"]["Start"]).date()
            end = datetime.fromisoformat(kw["TimePeriod"]["End"]).date()
            periods = []
            for offset in range((end - start).days):
                day = start + timedelta(days=offset)
                key = day.isoformat()
                groups = [
                    {"Keys": [service], "Metrics": {"UnblendedCost": {"Amount": str(amounts[key])}}}
                    for service, amounts in costs.items() if key in amounts
                ]
                periods.append({"TimePeriod": {"Start": key}, "Groups": groups})
            return {"ResultsByTime": periods}

    aws = AWS(mk_settings(tmp_path, AWS_REGION="us-east-1"), lambda _: RangeCE())
    window_range = TimeRange(datetime(2026, 12, 18, tzinfo=timezone.utc), datetime(2026, 12, 20, tzinfo=timezone.utc))
    result = await aws.call("cost_spike", {"window": window_range})

    lambda_rows = [row for row in result.rows if row["Service"] == "AWS Lambda"]
    dynamodb_rows = [row for row in result.rows if row["Service"] == "Amazon DynamoDB"]
    assert [(row["Date"], row["Delta"]) for row in lambda_rows] == [("2026-12-18", 30.0), ("2026-12-19", 10.71)]
    assert [(row["Date"], row["7-day avg"]) for row in dynamodb_rows] == [("2026-12-18", 10.0), ("2026-12-19", 10.0)]
    assert not any(row["Service"] == "Amazon S3" for row in result.rows)
    assert {item.data["Date"] for item in result.evidence} == {"2026-12-18", "2026-12-19"}
