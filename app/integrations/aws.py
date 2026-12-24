from __future__ import annotations
import asyncio, math, re, time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from app.integrations.base import Integration, ToolSpec, detect_anomalies, extract_ids, fmt_ts
from app.models import Evidence, IntegrationError, TimeRange, ToolResult
from app.security import mask

_ERR_METRICS = {"Errors", "5XXError", "5xx", "4XXError", "Throttles", "DeadLetterErrors", "UnHealthyHostCount", "HTTPCode_Target_5XX_Count",
                "HTTPCode_ELB_5XX_Count", "FailedInvocations", "ThrottledRequests", "5XXErrors"}
_DIM_SERVICE = ("FunctionName", "ApiName", "ApiId", "LoadBalancer", "TableName", "QueueName", "ClusterName", "ServiceName")


class AWS(Integration):
    """Read-only: Cost Explorer, CloudWatch metrics/alarms, CloudWatch Logs Insights. No write APIs are ever called."""
    name = "aws"
    def configured(self): return bool(self.s.aws_region)
    _role_exp = 0.0
    _role_creds: dict | None = None

    def _session(self):
        import boto3
        x, kw = self.s, {}

        if x.aws_profile: kw["profile_name"] = x.aws_profile
        elif x.aws_access_key_id and x.aws_secret_access_key:
            kw.update(aws_access_key_id=x.aws_access_key_id, aws_secret_access_key=x.aws_secret_access_key.get_secret_value(),
                      aws_session_token=x.aws_session_token.get_secret_value() if x.aws_session_token else None)
        if x.aws_auth_method == "profile":
            if not x.aws_profile: raise IntegrationError("AWS_AUTH_METHOD=profile requires AWS_PROFILE")
            kw["profile_name"] = x.aws_profile
        elif x.aws_auth_method == "keys":
            if not x.aws_access_key_id or not x.aws_secret_access_key:
                raise IntegrationError("AWS_AUTH_METHOD=keys requires AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY")
            kw.update(aws_access_key_id=x.aws_access_key_id, aws_secret_access_key=x.aws_secret_access_key.get_secret_value(),
                      aws_session_token=x.aws_session_token.get_secret_value() if x.aws_session_token else None)
        elif x.aws_auth_method == "auto":
            if x.aws_profile: kw["profile_name"] = x.aws_profile
            elif x.aws_access_key_id and x.aws_secret_access_key:
                kw.update(aws_access_key_id=x.aws_access_key_id, aws_secret_access_key=x.aws_secret_access_key.get_secret_value(),
                          aws_session_token=x.aws_session_token.get_secret_value() if x.aws_session_token else None)
        base = boto3.Session(region_name=x.aws_region, **kw)
        if x.aws_auth_method == "profile" or not x.aws_role_arn: return base
        if self._role_creds is None or self._role_exp - time.time() < 300:     # assume (or refresh) the read-only role
            r = base.client("sts").assume_role(RoleArn=x.aws_role_arn, RoleSessionName="observeops-readonly", DurationSeconds=3600,
                                               **({"ExternalId": x.aws_external_id} if x.aws_external_id else {}))["Credentials"]
            self._role_creds, self._role_exp = r, r["Expiration"].timestamp()
            self.__dict__.pop("_clients", None)
        c = self._role_creds
        return boto3.Session(region_name=x.aws_region, aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"], aws_session_token=c["SessionToken"])

    async def _prep(self):
        if (self.s.aws_auth_method != "profile" and self.s.aws_role_arn and not self.transport
                and (self._role_creds is None or self._role_exp - time.time() < 300)):
            await self._run(self._session)

    def _c(self, svc, region_name: str | None = None):
        region = region_name or ("us-east-1" if svc == "ce" else self.s.aws_region)
        key = (svc, region)
        cache = self.__dict__.setdefault("_clients", {})
        if key not in cache:
            if self.transport:                      # test hook: callable(service_name) -> fake client
                cache[key] = self.transport(svc)
            else:
                try:
                    from botocore.config import Config
                    sess = self._session()
                except ImportError as e:
                    raise IntegrationError("boto3 is not installed") from e
                cache[key] = sess.client(svc, region_name=region,
                                         config=Config(retries={"max_attempts": 3, "mode": "standard"}, read_timeout=int(self.s.http_timeout), connect_timeout=5))
        return cache[key]

    async def call(self, tool, args):
        await self._prep()
        return await super().call(tool, args)

    async def _run(self, fn, *a, **kw):
        try:
            return await asyncio.to_thread(fn, *a, **kw)
        except IntegrationError: raise
        except Exception as e:
            code = getattr(getattr(e, "response", None), "get", lambda *_: None)("Error") or {}
            hint = " — grant the corresponding read-only IAM permission" if code.get("Code") in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation") else ""
            raise IntegrationError(f"AWS call failed: {type(e).__name__}: {mask(e)}{hint}") from e

    async def _ping(self):
        await self._prep()
        r = await self._run(self._c("sts").get_caller_identity); return f"caller {r['Arn'].split(':')[-1]}"

    def specs(self):
        return [ToolSpec("cost_by_service", "AWS spend per service over a window (UTC days)", {"window": "time range", "top": "top N services"}, self.cost_by_service),
                ToolSpec("cost_spike", "Compare each selected day's spend per service with its preceding 7 daily values", {"window": "time range to analyse"}, self.cost_spike),
                ToolSpec("cost_drilldown", "Usage-type breakdown of one service's cost vs baseline", {"window": "the day", "service": "exact AWS service name e.g. 'AWS Lambda'"}, self.cost_drilldown),
                ToolSpec("cw_metric", "CloudWatch metric statistics + anomalies (discovers dimensions if omitted)",
                         {"window": "time range", "namespace": "e.g. AWS/ApiGateway, AWS/Lambda", "metric": "e.g. 5XXError, Errors", "stat": "Sum|Average|Maximum", "period": "seconds", "dimensions": "dict optional", "limit_series": "max series"}, self.cw_metric),
                ToolSpec("cw_alarms", "CloudWatch alarms: current state or state-change history in a window", {"state": "ALARM|OK|INSUFFICIENT_DATA", "window": "time range (history)", "query": "name filter"}, self.cw_alarms),
                ToolSpec("logs_insights", "Run a CloudWatch Logs Insights query", {"log_group": "log group name", "window": "time range", "query": "Insights query (optional)", "limit": "max rows"}, self.logs_insights)]

    # ---------- cost
    def _day(self, window: TimeRange):
        return window.start.astimezone(ZoneInfo(self.s.tz)).date()

    def _selected_days(self, window: TimeRange):
        start = window.start.astimezone(ZoneInfo(self.s.tz)).date()
        last_instant = window.end - timedelta(microseconds=1) if window.end > window.start else window.start
        end = last_instant.astimezone(ZoneInfo(self.s.tz)).date()
        return start, max(start, end)

    async def _ce(self, start, end, group, flt=None):
        kw = dict(TimePeriod={"Start": start.isoformat(), "End": end.isoformat()}, Granularity="DAILY", Metrics=["UnblendedCost"], GroupBy=[{"Type": "DIMENSION", "Key": group}])
        if flt: kw["Filter"] = flt
        out, token = [], None
        while True:
            if token: kw["NextPageToken"] = token
            r = await self._run(self._c("ce").get_cost_and_usage, **kw)
            out += r["ResultsByTime"]; token = r.get("NextPageToken")
            if not token: return out

    @staticmethod
    def _per_day(res) -> dict[str, dict[str, float]]:
        d: dict[str, dict[str, float]] = defaultdict(dict)
        for day in res:
            for g in day["Groups"]:
                d[g["Keys"][0]][day["TimePeriod"]["Start"]] = float(g["Metrics"]["UnblendedCost"]["Amount"])
        return d

    async def cost_by_service(self, window: TimeRange, top: int = 10) -> ToolResult:
        s, e = window.start.date(), max(window.end.date(), window.start.date() + timedelta(days=1))
        d = self._per_day(await self._ce(s, e, "SERVICE"))
        tot = sorted(((k, sum(v.values())) for k, v in d.items()), key=lambda x: -x[1])
        grand = sum(v for _, v in tot) or 1
        rows = [{"Service": k, "Cost (USD)": round(v, 2), "Share": f"{100 * v / grand:.1f}%"} for k, v in tot[:top]]
        return ToolResult("aws.cost_by_service", ["Service", "Cost (USD)", "Share"], rows, f"Total ${grand:,.2f} over {window.label}", [], self._ce_warn())

    def _ce_warn(self):
        w = ["Cost Explorer buckets days in UTC and data can lag by up to ~24h; the most recent day may be incomplete."]
        if self.s.tz != "UTC": w.append(f"Displayed 'day' follows {self.s.tz} but AWS cost days are UTC.")
        return w

    async def cost_spike(self, window: TimeRange) -> ToolResult:
        start_day, end_day = self._selected_days(window)
        d = self._per_day(await self._ce(start_day - timedelta(days=7), end_day + timedelta(days=1), "SERVICE"))
        out, ev, daily_summary = [], [], []
        day = start_day
        while day <= end_day:
            key = day.isoformat()
            baseline_keys = [(day - timedelta(days=n)).isoformat() for n in range(7, 0, -1)]
            daily_rows = []
            for svc, costs in d.items():
                baseline = [costs.get(k, 0.0) for k in baseline_keys]
                avg = sum(baseline) / 7
                cur = costs.get(key, 0.0)
                delta = cur - avg
                daily_rows.append({
                    "Date": key,
                    "Service": svc,
                    "Day cost": round(cur, 2),
                    "7-day avg": round(avg, 2),
                    "Delta": round(delta, 2),
                    "Change": f"{100 * delta / avg:+.0f}%" if avg > 0.01 else "new",
                })
            daily_rows.sort(key=lambda row: (-row["Delta"], row["Service"]))
            changed = [row for row in daily_rows if abs(row["Delta"]) >= 0.01]
            out.extend(changed[:15])
            for row in [item for item in changed if item["Delta"] > 0][:5]:
                ev.append(Evidence(
                    "aws", "cost",
                    f"{row['Service']} cost {row['Day cost']} USD on {key} vs preceding 7-day average {row['7-day avg']} USD ({row['Change']})",
                    datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
                    severity="warning",
                    data=row,
                ))
            current_total = sum(costs.get(key, 0.0) for costs in d.values())
            baseline_total = sum(sum(costs.get(k, 0.0) for k in baseline_keys) / 7 for costs in d.values())
            daily_summary.append(f"{key}: ${current_total:,.2f} vs ${baseline_total:,.2f} baseline ({current_total - baseline_total:+,.2f})")
            day += timedelta(days=1)
        return ToolResult(
            "aws.cost_spike",
            ["Date", "Service", "Day cost", "7-day avg", "Delta", "Change"],
            out,
            "Per-day totals (selected day vs preceding 7 daily values): " + "; ".join(daily_summary),
            ev,
            self._ce_warn(),
        )

    async def cost_drilldown(self, window: TimeRange, service: str) -> ToolResult:
        day = self._day(window)
        flt = {"Dimensions": {"Key": "SERVICE", "Values": [service]}}
        d = self._per_day(await self._ce(day - timedelta(days=7), day + timedelta(days=1), "USAGE_TYPE", flt))
        key, rows = day.isoformat(), []
        for ut, days in d.items():
            base = [v for k, v in days.items() if k != key]; avg = sum(base) / len(base) if base else 0.0; cur = days.get(key, 0.0)
            rows.append({"Usage type": ut, "Day cost": round(cur, 2), "7-day avg": round(avg, 2), "Delta": round(cur - avg, 2)})
        rows.sort(key=lambda r: -r["Delta"])
        ev = [Evidence("aws", "cost", f"{service} / {r['Usage type']}: +{r['Delta']} USD vs 7-day avg on {key}", severity="warning") for r in rows[:3] if r["Delta"] > 0.01]
        return ToolResult("aws.cost_drilldown", ["Usage type", "Day cost", "7-day avg", "Delta"], rows[:15], f"{service} usage types on {key}", ev, self._ce_warn())

    # ---------- cloudwatch
    async def cw_metric(self, window: TimeRange, namespace: str, metric: str, stat: str = "Sum", period: int = 300,
                        dimensions: dict | None = None, limit_series: int = 10) -> ToolResult:
        cw = self._c("cloudwatch")
        if dimensions:
            series = [[{"Name": k, "Value": str(v)} for k, v in dimensions.items()]]
        else:
            lm = await self._run(cw.list_metrics, Namespace=namespace, MetricName=metric)
            series = [m["Dimensions"] for m in lm["Metrics"]][:limit_series]
        if not series: return ToolResult("aws.cw_metric", [], [], f"No {namespace}/{metric} series found", [], ["No matching metric series (check namespace/metric/dimensions)."])
        span = (window.end - window.start).total_seconds()
        period = max(60, int(math.ceil(max(period, span / 1400) / 60) * 60))
        q = [{"Id": f"m{i}", "MetricStat": {"Metric": {"Namespace": namespace, "MetricName": metric, "Dimensions": dims}, "Period": period, "Stat": stat}, "ReturnData": True} for i, dims in enumerate(series)]
        r = await self._run(cw.get_metric_data, MetricDataQueries=q, StartTime=window.start, EndTime=window.end, ScanBy="TimestampAscending")
        rows, ev = [], []
        for res in r["MetricDataResults"]:
            dims = series[int(res["Id"][1:])]; label = ", ".join(f"{d['Name']}={d['Value']}" for d in dims) or "(no dimensions)"
            pts = list(zip([t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in res["Timestamps"]], res["Values"]))
            nz = [(t, v) for t, v in pts if v]
            rows.append({"Series": label, f"{stat}": round(sum(v for _, v in pts) if stat == "Sum" else (max((v for _, v in pts), default=0)), 2), "Peak": round(max((v for _, v in pts), default=0), 2),
                         "Non-zero periods": len(nz), "First non-zero": fmt_ts(nz[0][0], self.s.tz) if nz else "-", "Last non-zero": fmt_ts(nz[-1][0], self.s.tz) if nz else "-"})
            svc = next((d["Value"] for d in dims if d["Name"] in _DIM_SERVICE), None)
            for t, v, why in detect_anomalies(pts, metric in _ERR_METRICS)[:25]:
                ev.append(Evidence("aws", "metric_anomaly", f"{namespace}/{metric} {stat}={v:g} ({why})", t, svc, "error" if metric in _ERR_METRICS else "warning", data={"namespace": namespace, "metric": metric}))
        return ToolResult("aws.cw_metric", ["Series", stat, "Peak", "Non-zero periods", "First non-zero", "Last non-zero"], rows, f"{namespace}/{metric} · {len(series)} series · period {period}s", ev)

    async def cw_alarms(self, state: str | None = None, window: TimeRange | None = None, query: str | None = None) -> ToolResult:
        cw, rows, ev = self._c("cloudwatch"), [], []
        if window and not state:
            r = await self._run(cw.describe_alarm_history, HistoryItemType="StateUpdate", StartDate=window.start, EndDate=window.end, MaxRecords=100, ScanBy="TimestampDescending")
            for h in r["AlarmHistoryItems"]:
                if query and query.lower() not in h["AlarmName"].lower(): continue
                t = h["Timestamp"]; rows.append({"Alarm": h["AlarmName"], "Event": h["HistorySummary"], "Time": fmt_ts(t, self.s.tz)})
                if "to ALARM" in h["HistorySummary"]: ev.append(Evidence("aws", "alert", f"{h['AlarmName']}: {h['HistorySummary']}", t, severity="error"))
            return ToolResult("aws.cw_alarms", ["Alarm", "Event", "Time"], rows, f"{len(rows)} alarm state change(s) in {window.label}", ev)
        r = await self._run(cw.describe_alarms, StateValue=(state or "ALARM").upper(), MaxRecords=100)
        for a in r["MetricAlarms"]:
            if query and query.lower() not in a["AlarmName"].lower(): continue
            t = a["StateUpdatedTimestamp"]
            rows.append({"Alarm": a["AlarmName"], "State": a["StateValue"], "Metric": f"{a.get('Namespace', '')}/{a.get('MetricName', '')}", "Since": fmt_ts(t, self.s.tz), "Reason": a.get("StateReason", "")[:200]})
            if a["StateValue"] == "ALARM": ev.append(Evidence("aws", "alert", f"{a['AlarmName']}: {a.get('StateReason', '')[:200]}", t, severity="error"))
        return ToolResult("aws.cw_alarms", ["Alarm", "State", "Metric", "Since", "Reason"], rows, f"{len(rows)} alarm(s) in state {(state or 'ALARM').upper()}", ev)

    async def logs_insights(self, log_group: str, window: TimeRange, query: str | None = None, limit: int = 100) -> ToolResult:
        arn = re.fullmatch(
            r"arn:(?:aws|aws-[a-z0-9-]+):logs:(?P<region>[a-z0-9-]+):(?P<account>\d{12}):log-group:(?P<name>[^:]+?)(?::\*)?",
            log_group,
            re.I,
        )
        if arn:
            log_identifier = log_group.removesuffix(":*")
            group_name = arn.group("name")
            logs = self._c("logs", arn.group("region"))
            log_group_args = {"logGroupIdentifiers": [log_identifier]}
        elif log_group.startswith("arn:"):
            raise IntegrationError("Invalid CloudWatch log group ARN")
        elif re.fullmatch(r"[\w./#-]{1,512}", log_group):
            group_name = log_group
            logs = self._c("logs")
            log_group_args = {"logGroupName": log_group}
        else:
            raise IntegrationError("Invalid log group name or ARN")
        q = query or f"fields @timestamp, @message | filter @message like /(?i)(error|exception|timeout|fatal|5\\d\\d)/ | sort @timestamp desc | limit {min(limit, 1000)}"
        sid = (await self._run(logs.start_query, **log_group_args, startTime=int(window.start.timestamp()), endTime=int(window.end.timestamp()), queryString=q, limit=min(limit, 1000)))["queryId"]
        t0, res = time.monotonic(), {}
        while time.monotonic() - t0 < 30:
            res = await self._run(logs.get_query_results, queryId=sid)
            if res["status"] in ("Complete", "Failed", "Cancelled", "Timeout"): break
            await asyncio.sleep(1)
        if res.get("status") != "Complete": raise IntegrationError(f"Logs Insights query ended with status {res.get('status')}")
        rows, ev = [], []
        for r in res["results"]:
            f = {x["field"]: x["value"] for x in r}
            msg = f.get("@message", " ".join(f"{k}={v}" for k, v in f.items() if not k.startswith("@ptr")))
            try: ts = datetime.fromisoformat(f["@timestamp"].replace(" ", "T").replace("Z", "") + "+00:00") if "@timestamp" in f else None
            except ValueError: ts = None
            rows.append({"Time": fmt_ts(ts, self.s.tz), "Message": mask(msg)[:300]})
            ev.append(Evidence("aws", "log", mask(msg)[:500], ts, group_name.rsplit("/", 1)[-1], "error", extract_ids(msg)))
        return ToolResult("aws.logs_insights", ["Time", "Message"], rows, f"{len(rows)} log line(s) from {log_group}", ev)
