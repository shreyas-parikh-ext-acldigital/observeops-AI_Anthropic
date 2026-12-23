from datetime import datetime, timedelta, timezone
import httpx, pytest
from app.config import Settings
from app.integrations.aws import AWS
from app.integrations.azure import Azure
from app.models import IntegrationError, TimeRange
from app.nlp.planner import Planner
from tests.helpers import mk_settings, transport, window

SUB = "11111111-2222-3333-4444-555555555555"
AZ = dict(AZURE_TENANT_ID="tenant-1", AZURE_CLIENT_ID="cid", AZURE_CLIENT_SECRET="s3cret-value", AZURE_SUBSCRIPTION_ID=SUB, AZURE_LOG_ANALYTICS_WORKSPACE_ID="ws-1")
TOKEN = {"/tenant-1/oauth2/v2.0/token": {"access_token": "tok-abc", "expires_in": 3600}}


def test_env_file_is_loaded_for_aws_and_azure(tmp_path):
    f = tmp_path / ".env"
    f.write_text("AWS_DEFAULT_REGION=ap-south-1\nAWS_ACCESS_KEY_ID=AKIAEXAMPLEKEY12345\nAWS_SECRET_ACCESS_KEY=sekrit\nAWS_ROLE_ARN=arn:aws:iam::1:role/ro\n"
                 f"AZURE_TENANT_ID=t\nAZURE_CLIENT_ID=c\nAZURE_CLIENT_SECRET=x\nAZURE_SUBSCRIPTION_ID={SUB}\nOBSERVEOPS_TZ=Asia/Kolkata\n")
    s = Settings(_env_file=str(f))
    assert s.aws_region == "ap-south-1" and s.aws_access_key_id == "AKIAEXAMPLEKEY12345" and s.aws_secret_access_key.get_secret_value() == "sekrit" and s.aws_role_arn.endswith("role/ro")
    assert s.tz == "Asia/Kolkata" and Azure(s).configured() and AWS(s).configured()
    assert "sekrit" not in repr(s) and "x" != repr(s.azure_client_secret)                         # secrets never appear in repr


def test_aws_passes_dotenv_credentials_to_boto3_without_os_environ(tmp_path, monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_PROFILE", "AWS_SESSION_TOKEN"): monkeypatch.delenv(k, raising=False)
    aws = AWS(mk_settings(tmp_path, AWS_REGION="ap-south-1", AWS_ACCESS_KEY_ID="AKIAFROMDOTENV12345", AWS_SECRET_ACCESS_KEY="abc123secret"))
    creds = aws._c("sts")._request_signer._credentials
    assert creds.access_key == "AKIAFROMDOTENV12345" and creds.secret_key == "abc123secret"


<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
def test_aws_profile_auth_uses_named_profile_not_static_keys(tmp_path, monkeypatch):
    import boto3

    calls = []
    monkeypatch.setattr(boto3, "Session", lambda **kw: calls.append(kw) or object())
    settings = mk_settings(tmp_path, AWS_AUTH_METHOD="profile", AWS_PROFILE="shreyas", AWS_DEFAULT_REGION="us-east-1",
                           AWS_ACCESS_KEY_ID="ignored-key", AWS_SECRET_ACCESS_KEY="ignored-secret")

    AWS(settings)._session()

    assert calls == [{"region_name": "us-east-1", "profile_name": "shreyas"}]


def test_aws_profile_auth_requires_profile_name(tmp_path):
    aws = AWS(mk_settings(tmp_path, AWS_AUTH_METHOD="profile", AWS_REGION="us-east-1"))
    with pytest.raises(IntegrationError, match="requires AWS_PROFILE"):
        aws._session()


def test_empty_aws_role_arn_with_comment_does_not_enable_assume_role(tmp_path):
    f = tmp_path / ".env"
    f.write_text("AWS_AUTH_METHOD=profile\nAWS_PROFILE=shreyas\nAWS_DEFAULT_REGION=us-east-1\n"
                 "# Optional: assume this read-only role.\nAWS_ROLE_ARN=\n")
    settings = Settings(_env_file=str(f))
    assert settings.aws_auth_method == "profile" and not settings.aws_role_arn


<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
def az(tmp_path, routes, **kw):
    t = transport({**TOKEN, **routes}); return Azure(mk_settings(tmp_path, **{**AZ, **kw}), t), t


async def test_azure_alerts_recovery_links_and_auth(tmp_path):
    w = window(); fired = (w.start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"); res = (w.start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"value": [
        {"id": f"/subscriptions/{SUB}/providers/Microsoft.AlertsManagement/alerts/g1", "name": "g1", "properties": {"essentials": {"severity": "Sev1", "monitorCondition": "Resolved", "alertState": "Closed", "targetResourceName": "vm1",
               "alertRule": f"https://management.azure.com/subscriptions/{SUB}/resourceGroups/rg/providers/microsoft.insights/metricAlerts/CPU%20high%20on%20vm1", "startDateTime": fired, "monitorConditionResolvedDateTime": res}}},
        {"id": "/x/g2", "name": "g2", "properties": {"essentials": {"severity": "Sev0", "monitorCondition": "Fired", "alertState": "New", "targetResourceName": "db1", "alertRule": "https://management.azure.com/a/b/DB down", "startDateTime": fired}}}]}
    a, t = az(tmp_path, {f"/subscriptions/{SUB}/providers/Microsoft.AlertsManagement/alerts": body})
    r = await a.call("alerts", {"window": w, "severity": "Sev1"})
    assert r.rows[0]["Alert"] == "CPU high on vm1" and r.rows[0]["Condition"] == "Resolved" and r.rows[0]["Resolved"] != "-" and r.rows[1]["Resolved"] == "-"
    assert r.evidence[0].severity == "error" and r.evidence[1].severity == "critical" and "AlertDetailsTemplateBlade" in r.rows[0]["Link"]
    api = [q for q in t.seen if "AlertsManagement" in q.url.path][0]
    assert api.headers["authorization"] == "Bearer tok-abc" and api.url.params["severity"] == "Sev1" and "customTimeRange" in api.url.params
    assert [q.method for q in t.seen if "AlertsManagement" in q.url.path] == ["GET"]


async def test_azure_token_failure_is_masked(tmp_path):
    a, _ = az(tmp_path, {"/tenant-1/oauth2/v2.0/token": httpx.Response(401, json={"error_description": "AADSTS7000215: Invalid client secret provided. client_secret=s3cret-value"})})
    with pytest.raises(IntegrationError) as e: await a.call("alerts", {"window": window()})
    assert "AADSTS7000215" in str(e.value) and "s3cret-value" not in str(e.value)


async def test_azure_cost_spike_metric_activity_logs(tmp_path):
    day = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    days = [day - timedelta(days=i) for i in range(7, -1, -1)]
    rows = [[10.0 if d != day else 90.0, int(d.strftime("%Y%m%d")), "Virtual Machines", "USD"] for d in days] + [[5.0, int(d.strftime("%Y%m%d")), "Storage", "USD"] for d in days]
    cost = {"properties": {"columns": [{"name": "PreTaxCost"}, {"name": "UsageDate"}, {"name": "ServiceName"}, {"name": "Currency"}], "rows": rows}}
    rid = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Web/sites/app1"
    t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=3)
    metric = {"value": [{"name": {"value": "Http5xx"}, "timeseries": [{"data": [{"timeStamp": (t0 + timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), "total": 0.0 if i != 2 else 17.0} for i in range(6)]}]}]}
    act = {"value": [{"eventTimestamp": t0.strftime("%Y-%m-%dT%H:%M:%SZ"), "operationName": {"localizedValue": "Update web app", "value": "Microsoft.Web/sites/write"}, "status": {"value": "Succeeded"}, "caller": "ci@corp", "resourceId": rid, "level": "Informational"},
                     {"eventTimestamp": t0.strftime("%Y-%m-%dT%H:%M:%SZ"), "operationName": {"localizedValue": "Restart", "value": "Microsoft.Web/sites/restart/action"}, "status": {"value": "Failed"}, "caller": "ops", "resourceId": rid, "level": "Error"},
                     {"eventTimestamp": t0.strftime("%Y-%m-%dT%H:%M:%SZ"), "operationName": {"localizedValue": "Read keys", "value": "Microsoft.Web/sites/config/list/action"}, "status": {"value": "Succeeded"}, "resourceId": rid, "level": "Informational"}]}
    la = {"tables": [{"columns": [{"name": "TimeGenerated"}, {"name": "Message"}], "rows": [[t0.strftime("%Y-%m-%dT%H:%M:%SZ"), "Unhandled exception request_id 3f2b8c1e-aaaa-bbbb-cccc-1234567890ab"]]}]}
    a, t = az(tmp_path, {f"/subscriptions/{SUB}/providers/Microsoft.CostManagement/query": cost, f"{rid}/providers/Microsoft.Insights/metrics": metric,
                         f"/subscriptions/{SUB}/providers/Microsoft.Insights/eventtypes": act, "/v1/workspaces/ws-1/query": la})
    w = TimeRange(datetime(day.year, day.month, day.day, tzinfo=timezone.utc), datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1), "yesterday")
    r = await a.call("cost_spike", {"window": w})
    assert r.rows[0]["Service"] == "Virtual Machines" and r.rows[0]["Delta"] == 80.0 and not any(x["Service"] == "Storage" for x in r.rows) and r.evidence[0].kind == "cost"
    assert [q for q in t.seen if "CostManagement" in q.url.path][0].method == "POST"                     # allow-listed read-only query
    m = await a.call("metric", {"window": window(4, 1), "resource_id": rid, "metric": "Http5xx"}); assert m.rows[0]["Peak"] == 17.0 and m.evidence[0].service == "app1"
    with pytest.raises(IntegrationError): await a.call("metric", {"window": w, "resource_id": "/subscriptions/other-sub/x", "metric": "m"})
    with pytest.raises(IntegrationError): await a.call("metric", {"window": w, "resource_id": rid.replace(SUB, "99999999-2222-3333-4444-555555555555"), "metric": "m"})
    al = await a.call("activity_log", {"window": window(4, 1)}); assert {x["Operation"] for x in al.rows} == {"Update web app", "Restart"}      # noise ("Read keys") excluded
    lg = await a.call("logs_query", {"window": window(4, 1), "query": "AppExceptions"}); assert lg.evidence[0].ids["request_id"].startswith("3f2b8c1e")
    la_req = [q for q in t.seen if "workspaces" in q.url.path][0]; assert la_req.headers["authorization"] == "Bearer tok-abc" and "take" in la_req.content.decode()
    with pytest.raises(IntegrationError): await a.call("logs_query", {"window": w, "query": ".drop table X"})


def test_planner_azure_routes():
    pl = Planner(mk_settings("/tmp/x")); now = datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc); av = {"azure", "aws", "datadog", "jira"}
    p = pl.plan("Show Azure Sev1 alerts yesterday", av, now); assert p.mode == "fast" and p.steps[0].tool == "azure.alerts" and p.steps[0].args["severity"] == "Sev1"
    p = pl.plan("Show azure monitor alerts in the last 6 hours", av, now); assert [s.tool for s in p.steps] == ["azure.alerts"]         # 'azure monitor' must not also trigger Datadog
    p = pl.plan("Why did Azure costs spike yesterday?", av, now); assert p.mode == "investigate" and p.steps[0].tool == "azure.cost_spike"
    p = pl.plan("Why did AWS costs spike yesterday?", av, now); assert p.steps[0].tool == "aws.cost_spike"
    p = pl.plan("show azure P1 alerts", av, now); assert any("Azure alerts use Sev0" in n for n in p.notes)
    p = pl.plan("Correlate azure alerts with datadog", av, now); assert {"azure.alerts", "azure.activity_log", "datadog.alerts"} <= {s.tool for s in p.steps}
    p = pl.plan("show azure alerts", {"aws"}, now); assert p.mode == "clarify"
