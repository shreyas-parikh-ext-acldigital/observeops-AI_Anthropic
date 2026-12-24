"""Semantic planner: turns (intent, entities, time window) into an executable plan of read-only tool calls.
Deterministic by design so simple queries never wait on an LLM. Unmappable queries fall through to the LLM tool loop."""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from app.models import Step, TimeRange, ToolResult
from app.nlp.entities import Entities, extract_entities
from app.nlp.intent import IntentResult, detect_intent
from app.nlp.timeparse import default_window, parse_time

_FOLLOWUP = re.compile(r"\b(those|them|these|that|same|again|also|what about|how about|and for|instead|only)\b", re.I)
_EXPECT = {"alerts": "alert events (priority, recovery)", "monitors": "monitor states", "logs_search": "error logs with trace/request IDs", "traces_search": "distributed traces",
           "get_issue": "ticket facts, timestamps, comments", "cost_spike": "per-service cost deltas", "cw_metric": "CloudWatch metric anomalies", "cw_alarms": "alarm state changes",
           "activity_log": "deployments/changes and failures", "events": "cluster warning events", "failed_messages": "failed deliveries by error code", "metric": "metric anomalies"}
_FOLLOWQ = re.compile(r"\b(why|how come|explain|summar\w+|what does (that|this)|which (one|service)|more detail|elaborate|dig deeper|go deeper|root cause of (that|this)|what about|and the|tell me more|those|that|them|it)\b", re.I)
_HINTS = {"aws": r"\b(aws|lambda|api[\s-]?gateway|apigw|dynamodb|s3|sqs|sns|ec2|ecs|eks|rds|cloudwatch|arn:aws)\b", "azure": r"\b(azure|app service|function app|cosmos|aks|service bus|log analytics|microsoft\.)\b",
          "kubernetes": r"\b(pod|k8s|kubernetes|kube|namespace|crashloop|oomkilled|deployment|eks|aks)\b", "twilio": r"\b(twilio|sms|whatsapp|otp|text message)\b", "grafana": r"\bgrafana\b"}
_SVC_RX = re.compile(r"(?:service|svc|app)[:=\s]+([a-z][\w.-]{2,40})|\b([a-z][\w]*-(?:service|svc|api|lambda|worker|gateway))\b", re.I)
_AWS_LOG_GROUP_ARN = re.compile(r"\barn:(?:aws|aws-[a-z0-9-]+):logs:[a-z0-9-]+:\d{12}:log-group:[^\s,;]+", re.I)


def hint_integrations(text: str) -> set[str]:
    """Which optional integrations the text actually mentions; used so investigations don't query irrelevant systems."""
    return {k for k, rx in _HINTS.items() if re.search(rx, text, re.I)}


def extract_services(text: str, known: list[str]) -> list[str]:
    out = [k for k in known if k.lower() in text.lower()]
    for m in _SVC_RX.finditer(text):
        v = (m.group(1) or m.group(2)).lower().strip(".-")
        if v not in ("is", "the", "was", "and") and v not in out: out.append(v)
    return out[:4]


def extract_aws_log_group(text: str) -> str | None:
    arn = _AWS_LOG_GROUP_ARN.search(text)
    if arn:
        return arn.group(0).rstrip(".,;)]}")
    named = re.search(r"\blog[\s_-]*group(?:\s+name)?\s*(?:is|named|for|=|:)\s*([/\w.#-]{1,512})", text, re.I)
    if named:
        return named.group(1).rstrip(".,;)]}")
    path = re.search(r"(?<![\w])(/aws/[\w./#-]{1,500})", text, re.I)
    return path.group(1).rstrip(".,;)]}") if path else None


def is_followup_question(q: str) -> bool:
    return bool(_FOLLOWQ.search(q))


_TOPIC_STRIP = re.compile(r"\b(find|show|list|get|me|similar|to|previous|past|incidents?|issues?|like|this|the|a|an|any|seen|before|historical|and|of|for|in|with|have|has|we|did)\b", re.I)


@dataclass
class SessionCtx:
    integrations: list[str] = field(default_factory=list)
    window: TimeRange | None = None
    tickets: list[str] = field(default_factory=list)
    priorities: list[str] = field(default_factory=list)
    inv_id: str | None = None                  # investigation whose stored evidence a follow-up may reuse


@dataclass
class Plan:
    query: str
    intent: str
    mode: str                      # fast | investigate | rca | correlate | similar | agent | clarify | help
    entities: Entities
    window: TimeRange | None
    steps: list[Step] = field(default_factory=list)
    use_rag: bool = False
    clarification: str | None = None
    notes: list[str] = field(default_factory=list)
    count_only: bool = False
    reasons: list[str] = field(default_factory=list)
    depth: str = "shallow"                       # shallow | standard | deep
    expected_evidence: list[str] = field(default_factory=list)
    stages: list[str] = field(default_factory=list)

    def describe(self) -> dict:
        return {"intent": self.intent, "mode": self.mode, "depth": self.depth, "window": getattr(self.window, "label", None), "integrations": sorted({st.tool.split(".")[0] for st in self.steps}),
                "steps": [{"tool": st.tool, "args": {k: getattr(v, "label", v) for k, v in st.args.items()}} for st in self.steps], "expected_evidence": self.expected_evidence,
                "stages": self.stages, "uses_rag": self.use_rag, "reasons": self.reasons}


def topic_text(q: str) -> str:
    return re.sub(r"\s+", " ", _TOPIC_STRIP.sub(" ", re.sub(r"[?.!]", " ", q))).strip()


class Planner:
    def __init__(self, settings):
        self.s = settings

    # ------------------------------------------------------------------ entry
    def plan(self, q: str, available: set[str], now: datetime | None = None, prev: SessionCtx | None = None, llm_ok: bool = False) -> Plan:
        return self.annotate(self._plan(q, available, now, prev, llm_ok))

    def _plan(self, q: str, available: set[str], now: datetime | None = None, prev: SessionCtx | None = None, llm_ok: bool = False) -> Plan:
        now = now or datetime.now(timezone.utc)
        ent = extract_entities(q, self.s.services())
        win = parse_time(q, now, self.s.tz)
        intent = detect_intent(q, ent)
        inherited = []
        if prev and _FOLLOWUP.search(q) and not ent.tickets:
            if not ent.integrations and prev.integrations: ent.integrations, inherited = list(prev.integrations), inherited + ["integration"]
            if not win and prev.window: win, inherited = prev.window, inherited + ["time window"]
            if not ent.priorities and prev.priorities: ent.priorities, inherited = list(prev.priorities), inherited + ["priority"]
        if intent.name == "CHAT" and inherited and ent.integrations:
            intent = IntentResult("LIST", 0.5, ["follow-up with inherited context"])
        p = Plan(q, intent.name, "help", ent, win, reasons=intent.reasons + ([f"inherited {', '.join(inherited)} from previous turn"] if inherited else []))

        missing = [i for i in ent.integrations if i not in available]
        if missing and intent.name in ("LIST", "COUNT", "STATUS") and not [i for i in ent.integrations if i in available]:
            p.mode, p.clarification = "clarify", f"{', '.join(missing)} is not configured or your API key is not permitted to use it."
            return p
        for m in missing: p.notes.append(f"{m} is not configured or not permitted; skipped.")
        ent.integrations = [i for i in ent.integrations if i in available]

        n = intent.name
        if n == "RCA": return self._investigate(p, available, now, rca=True)
        if n == "CORRELATE": return self._correlate(p, available, now)
        if n == "SIMILAR": return self._similar(p, available)
        if n == "INVESTIGATE": return self._investigate(p, available, now)
        if n in ("LIST", "COUNT", "STATUS"):
            steps, clar = self._fast(p, available, now)
            if steps:
                p.mode, p.steps, p.count_only = "fast", steps, n == "COUNT"
            elif clar:
                p.mode, p.clarification = "clarify", clar
            elif llm_ok:
                p.mode = "agent"
            else:
                p.mode, p.clarification = "clarify", "Tell me which system to look at (Datadog, AWS, Jira, Grafana, Twilio, Kubernetes, MongoDB, Confluence) and, if relevant, a time range."
            return p
        p.mode = "agent" if llm_ok else "help"
        return p

    @staticmethod
    def annotate(p: Plan) -> Plan:
        p.depth = {"fast": "shallow", "similar": "shallow", "investigate": "standard", "correlate": "standard", "rca": "deep"}.get(p.mode, "shallow")
        p.expected_evidence = list(dict.fromkeys(_EXPECT[st.tool.split(".")[1]] for st in p.steps if st.tool.split(".")[1] in _EXPECT))
        if p.mode in ("investigate", "rca", "correlate"):
            p.stages = (["Retrieve ticket", "Extract timestamps, services and IDs", "Select relevant integrations only", "Query monitors, alerts, logs and traces in parallel", "Query cloud telemetry if the ticket points to it"] if p.entities.tickets
                        else ["Query the selected integrations in parallel"]) + (["Search similar incidents and runbooks"] if p.use_rag else []) + ["Correlate evidence", "Evaluate hypotheses and validate quality", "Generate report"]
        elif p.mode == "fast": p.stages = ["Query integration directly", "Render table"]
        return p

    def _datadog_logs_step(self, query: str, window: TimeRange) -> Step:
        log_query = "status:error"
        status = re.search(r"\bstatus\s*[:=]\s*(error|warn(?:ing)?|info|critical|emergency|alert|debug|trace)\b", query, re.I)
        if status:
            log_query = f"status:{status.group(1).lower()}"
        services = extract_services(query, self.s.services())
        if services and not re.search(r"\bservice\s*[:=]", log_query, re.I):
            log_query += f" service:{services[0]}"
        return Step("datadog.logs_search", {"window": window, "query": log_query})

    # ------------------------------------------------------------------ fast path (no LLM, no RAG)
    def _fast(self, p: Plan, avail: set[str], now) -> tuple[list[Step], str | None]:
        e, q, low = p.entities, p.query, p.query.lower()
        w = p.window or default_window(24, now)
        steps: list[Step] = []
        prio = e.priorities[0] if e.priorities else None
        status = "recovered" if "recovered" in e.statuses else ("triggered" if {"triggered"} & set(e.statuses) else None)
        for integ in e.integrations:
            if integ == "datadog":
                if "logs" in e.topics:
                    steps.append(self._datadog_logs_step(q, w))
                elif re.search(r"\b(traces?|spans?)\b", low):
                    steps.append(Step("datadog.traces_search", {"window": w, "query": "status:error"}))
                elif re.search(r"\bmonitors?\b", low) and not re.search(r"\balerts?\b", low):
                    steps.append(Step("datadog.monitors", {k: v for k, v in {"state": "alert" if "triggered" in e.statuses else None, "priority": prio}.items() if v}))
                else:
                    steps.append(Step("datadog.alerts", {"window": w, **({"priority": prio} if prio else {}), **({"status": status} if status else {})}))
            elif integ == "twilio":
                if re.search(r"fail|undeliver|error|delivery", low) or "failed" in e.statuses: steps.append(Step("twilio.failed_messages", {"window": w}))
                else: steps.append(Step("twilio.message_stats", {"window": w}))
            elif integ == "jira":
                if e.tickets: steps += [Step("jira.get_issue", {"key": k}) for k in e.tickets[:3]]
                else:
                    a = {"window": p.window} if p.window else {}
                    if "open" in e.statuses: a["open_only"] = True
                    if prio: a["priority"] = {"P1": "Highest", "P2": "High", "P3": "Medium", "P4": "Low", "P5": "Lowest"}[prio]
                    t = topic_text(re.sub(r"\b(jira|tickets?|issues?|open|created|updated|assigned|p[1-5])\b", " ", q, flags=re.I))
                    t = re.sub(r"\b(yesterday|today|last|past|hours?|days?|weeks?|\d+)\b", " ", t, flags=re.I).strip()
                    if t and len(t) > 2: a["text"] = t
                    steps.append(Step("jira.search", a))
            elif integ == "grafana":
                steps.append(Step("grafana.dashboards", {"query": topic_text(re.sub(r"grafana|dashboards?", " ", q, flags=re.I))}) if "dashboard" in low else Step("grafana.alerts", {}))
            elif integ == "kubernetes":
                if "event" in low: steps.append(Step("kubernetes.events", {"window": w}))
                else: steps.append(Step("kubernetes.pods", {"unhealthy_only": bool(re.search(r"crash|unhealthy|failing|not running|restart|oom|pending|error", low))}))
            elif integ == "aws":
                if "logs" in e.topics:
                    log_group = extract_aws_log_group(q)
                    if not log_group:
                        return [], "For AWS CloudWatch Logs, include a log group name or ARN."
                    steps.append(Step("aws.logs_insights", {"log_group": log_group, "window": w}))
                elif "cost" in e.topics: steps.append(Step("aws.cost_by_service", {"window": p.window or default_window(24 * 7, now)}))
                elif "alarm" in e.topics or "alert" in low: steps.append(Step("aws.cw_alarms", {"window": p.window, "state": "ALARM"} if not p.window else {"window": p.window}))
                elif "apigateway" in e.topics and "5xx" in e.topics: steps.append(Step("aws.cw_metric", {"window": w, "namespace": "AWS/ApiGateway", "metric": "5XXError"}))
                elif "lambda" in e.topics and re.search(r"error|fail", low): steps.append(Step("aws.cw_metric", {"window": w, "namespace": "AWS/Lambda", "metric": "Errors"}))
                else: return [], "For AWS, ask about costs, alarms, API Gateway 5xx, or Lambda errors — or name a CloudWatch log group."
            elif integ == "azure":
                if "cost" in e.topics: steps.append(Step("azure.cost_by_service", {"window": p.window or default_window(24 * 7, now)}))
                elif re.search(r"activity|change|deploy|audit", low): steps.append(Step("azure.activity_log", {"window": w}))
                else:
                    a = {"window": w}; m = re.search(r"\bsev(?:erity)?\s*([0-4])\b", low)
                    if m: a["severity"] = f"Sev{m.group(1)}"
                    elif prio: p.notes.append("Azure alerts use Sev0–Sev4, so the P-level was ignored; say e.g. 'Azure Sev1 alerts' to filter.")
                    steps.append(Step("azure.alerts", a))
            elif integ == "confluence":
                steps.append(Step("confluence.search", {"query": topic_text(re.sub(r"confluence|wiki", " ", q, flags=re.I)) or q}))
            elif integ == "mongodb":
                m = re.search(r"\b(?:in|from)\s+([\w-]+)\.([\w.-]+)", q)
                if not m: return [], "For MongoDB, name the collection like `db.collection` (it must be in the configured allow-list)."
                steps.append(Step("mongodb.count" if p.intent == "COUNT" else "mongodb.find", {"database": m.group(1), "collection": m.group(2)}))
        # a bare priority/alert query with no integration -> default to Datadog if available
        if not steps and not e.integrations and re.search(r"\balerts?\b", low) and "datadog" in avail:
            steps.append(Step("datadog.alerts", {"window": w, **({"priority": prio} if prio else {})}))
            p.notes.append("No system named; assumed Datadog for alerts.")
        return steps, None

    # ------------------------------------------------------------------ investigations
    def _investigate(self, p: Plan, avail, now, rca: bool = False) -> Plan:
        e, w, low = p.entities, p.window, p.query.lower()
        p.mode, p.use_rag = ("rca" if rca else "investigate"), True
        steps: list[Step] = []
        if e.tickets:
            steps += [Step("jira.get_issue", {"key": k}) for k in e.tickets[:2]]
            w = w or default_window(6, now); p.window = w
            for i in e.integrations:
                if i == "aws" and "logs" in e.topics:
                    log_group = extract_aws_log_group(p.query)
                    if log_group: steps.append(Step("aws.logs_insights", {"log_group": log_group, "window": w}))
                    else: p.notes.append("AWS CloudWatch Logs was requested but no log group name or ARN was supplied.")
                elif i == "aws": steps.append(Step("aws.cw_alarms", {"window": w}))
                elif i == "datadog" and "logs" in e.topics: steps.append(self._datadog_logs_step(p.query, w))
                elif i == "datadog": steps.append(Step("datadog.alerts", {"window": w}))
        elif "cost" in e.topics and (cloud := ("azure" if "azure" in e.integrations else "aws")) in avail:
            p.use_rag = False
            p.window = w = w or parse_time("yesterday", now, self.s.tz)
            steps.append(Step(f"{cloud}.cost_spike", {"window": w}))
        else:
            w = w or default_window(6, now); p.window = w
            pool = e.integrations or [i for i in ("datadog", "grafana", "aws", "azure", "kubernetes") if i in avail]
            for i in pool:
                if i == "datadog":
                    if "logs" in e.topics:
                        steps.append(self._datadog_logs_step(p.query, w))
                    elif re.search(r"\b(traces?|spans?)\b", low):
                        steps.append(Step("datadog.traces_search", {"window": w, "query": "status:error"}))
                    else: steps.append(Step("datadog.alerts", {"window": w}))
                if i == "grafana": steps.append(Step("grafana.alerts", {}))
                if i == "aws":
                    if "logs" in e.topics:
                        log_group = extract_aws_log_group(p.query)
                        if log_group: steps.append(Step("aws.logs_insights", {"log_group": log_group, "window": w}))
                        else: p.notes.append("AWS CloudWatch Logs was requested but no log group name or ARN was supplied.")
                    else: steps.append(Step("aws.cw_alarms", {"window": w}))
                if i == "azure": steps += [Step("azure.alerts", {"window": w}), Step("azure.activity_log", {"window": w})]
                if i == "kubernetes": steps += [Step("kubernetes.events", {"window": w}), Step("kubernetes.pods", {"unhealthy_only": True})]
                if i == "twilio": steps.append(Step("twilio.failed_messages", {"window": w}))
                if i == "jira": steps.append(Step("jira.search", {"window": w, "text": topic_text(p.query)}))
        p.steps = steps
        if not steps:
            p.mode, p.clarification = "clarify", (
                "For AWS CloudWatch Logs, include a log group name or ARN."
                if "aws" in e.integrations and "logs" in e.topics
                else "Give me a ticket key (e.g. NOCOPS-123), a system to look at, or a time range so I can gather evidence."
            )
        return p

    def _correlate(self, p: Plan, avail, now) -> Plan:
        e, low = p.entities, p.query.lower()
        w = p.window or default_window(6, now); p.window, p.mode, p.use_rag = w, "correlate", False
        svc = e.services[0] if e.services else None
        steps: list[Step] = []
        if "aws" in avail and ("aws" in e.integrations or {"apigateway", "lambda", "5xx"} & set(e.topics)):
            if "apigateway" in e.topics or "5xx" in e.topics: steps.append(Step("aws.cw_metric", {"window": w, "namespace": "AWS/ApiGateway", "metric": "5XXError"}))
            if "lambda" in e.topics: steps += [Step("aws.cw_metric", {"window": w, "namespace": "AWS/Lambda", "metric": "Errors"}), Step("aws.cw_metric", {"window": w, "namespace": "AWS/Lambda", "metric": "Throttles"})]
            steps.append(Step("aws.cw_alarms", {"window": w}))
        if "datadog" in avail and "datadog" in e.integrations:
            steps += [Step("datadog.alerts", {"window": w}), Step("datadog.logs_search", {"window": w, "query": "status:error" + (f" service:{svc}" if svc else ""), "limit": 100})]
        if "azure" in e.integrations and "azure" in avail: steps += [Step("azure.alerts", {"window": w}), Step("azure.activity_log", {"window": w})]
        for i, st in (("grafana", Step("grafana.alerts", {})), ("kubernetes", Step("kubernetes.events", {"window": w})), ("twilio", Step("twilio.failed_messages", {"window": w}))):
            if i in e.integrations and i in avail: steps.append(st)
        p.steps = steps
        if not steps: p.mode, p.clarification = "clarify", "Name the sources to correlate (e.g. API Gateway 5xx with Lambda and Datadog) and a time range."
        return p

    def _similar(self, p: Plan, avail) -> Plan:
        t = topic_text(p.query)
        p.mode, p.use_rag = "similar", True
        if "jira" in avail: p.steps.append(Step("jira.search", {"text": t, "limit": 10}))
        if "confluence" in avail: p.steps.append(Step("confluence.search", {"query": t, "limit": 5}))
        return p

    # ------------------------------------------------------------------ dynamic follow-ups once first-stage results are known
    def followups(self, p: Plan, results: list[ToolResult], avail: set[str], now: datetime | None = None) -> list[Step]:
        now = now or datetime.now(timezone.utc)
        out: list[Step] = []
        for r in results:
            if r.error: continue
            if r.tool == "aws.cost_spike" and r.rows and r.rows[0].get("Delta", 0) > 0 and "aws" in avail:
                drill_window = parse_time(r.rows[0]["Date"], now, self.s.tz) if r.rows[0].get("Date") else None
                out.append(Step("aws.cost_drilldown", {"window": drill_window or p.window or default_window(48, now), "service": r.rows[0]["Service"]}))
            if r.tool == "jira.get_issue":
                tk = next((e for e in r.evidence if e.kind == "ticket"), None)
                if not tk or not tk.ts: continue
                w = TimeRange(tk.ts - timedelta(hours=2), min(now, tk.ts + timedelta(hours=4)), f"around {tk.data.get('key', '')} creation")
                text = tk.data.get("description", "") + " " + tk.message
                te = extract_entities(text, self.s.services()); svcs = extract_services(text, self.s.services()); hints = hint_integrations(text) | set(p.entities.integrations)
                cand = [("datadog", Step("datadog.alerts", {"window": w}))]                                     # monitoring hub: always relevant when configured
                for svc in svcs[:2]:
                    cand += [("datadog", Step("datadog.monitors", {"name": svc, "limit": 25})), ("datadog", Step("datadog.logs_search", {"window": w, "query": f"status:error service:{svc}", "limit": 50})),
                             ("datadog", Step("datadog.traces_search", {"window": w, "query": f"service:{svc} status:error", "limit": 25}))]
                for ident in (te.trace_ids + te.request_ids)[:2]:
                    cand += [("datadog", Step("datadog.logs_search", {"window": w, "query": f'"{ident}"', "limit": 50})), ("datadog", Step("datadog.traces_search", {"window": w, "query": f"trace_id:{ident}", "limit": 25}))]
                if "grafana" in hints: cand += [("grafana", Step("grafana.alerts", {})), ("grafana", Step("grafana.annotations", {"window": w}))]
                if "aws" in hints: cand += [("aws", Step("aws.cw_alarms", {"window": w}))] + ([("aws", Step("aws.cw_metric", {"window": w, "namespace": "AWS/ApiGateway", "metric": "5XXError"}))] if re.search(r"api[\s-]?gateway|5xx", text, re.I) else []) \
                                                         + ([("aws", Step("aws.cw_metric", {"window": w, "namespace": "AWS/Lambda", "metric": "Errors"}))] if re.search(r"lambda", text, re.I) else [])
                if "azure" in hints: cand += [("azure", Step("azure.alerts", {"window": w})), ("azure", Step("azure.activity_log", {"window": w}))]
                if "kubernetes" in hints: cand.append(("kubernetes", Step("kubernetes.events", {"window": w})))
                if "twilio" in hints: cand.append(("twilio", Step("twilio.failed_messages", {"window": w})))
                out += [s for i, s in cand if i in avail]
        seen, uniq = set(), []
        for s in out:
            k = (s.tool, str(s.args))
            if k not in seen: seen.add(k); uniq.append(s)
        return uniq
