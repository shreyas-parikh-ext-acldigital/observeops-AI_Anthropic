from __future__ import annotations
import re
from dataclasses import dataclass, field

INTEGRATION_ALIASES = {
    "datadog": ["datadog", "dd monitor", "dd alert", "monitor", "monitors"],
    "azure": ["azure", "azure monitor", "log analytics", "app insights", "application insights"],
    "aws": ["aws", "cloudwatch", "lambda", "api gateway", "apigateway", "apigw", "s3", "ec2", "ecs", "rds", "sqs", "cost explorer", "aws cost", "aws bill"],
    "jira": ["jira", "ticket", "tickets", "issue", "issues", "epic"],
    "grafana": ["grafana", "dashboard", "dashboards"],
    "mongodb": ["mongo", "mongodb", "collection"],
    "twilio": ["twilio", "sms", "text message", "whatsapp", "delivery failure", "undelivered"],
    "kubernetes": ["kubernetes", "k8s", "kubectl", "pod", "pods", "namespace", "deployment", "crashloop", "oomkilled"],
    "confluence": ["confluence", "wiki", "runbook", "runbooks", "playbook", "knowledge base"],
}
_TICKET = re.compile(r"\b([A-Za-z][A-Za-z0-9]{1,9}-\d{1,7})\b")
_AWS_ARN = re.compile(r"\barn:[A-Za-z0-9-]+:[^\s,;]+", re.I)
_NOT_TICKET = {"UTF-8", "ISO-8601", "GPT-4", "P1-1"}
_PRIORITY = re.compile(r"\b(?:P|SEV|SEVERITY\s*)([1-5])\b|\bpriority\s*([1-5])\b", re.I)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_TRACE = re.compile(r"\btrace[\s_-]*id\s*[:=]?\s*([0-9a-f]{16,32})\b", re.I)
_REQ = re.compile(r"\b(?:request|req|correlation)[\s_-]*id\s*[:=]?\s*([\w-]{6,64})\b", re.I)
_STATUS_WORDS = {"triggered": "triggered", "alerting": "triggered", "firing": "triggered", "open": "open", "recovered": "recovered",
                 "resolved": "recovered", "failed": "failed", "failing": "failed", "undelivered": "failed", "unrecovered": "triggered",
                 "still": "triggered", "muted": "muted"}


@dataclass
class Entities:
    tickets: list[str] = field(default_factory=list)
    priorities: list[str] = field(default_factory=list)       # ["P1"]
    integrations: list[str] = field(default_factory=list)
    trace_ids: list[str] = field(default_factory=list)
    request_ids: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)          # aws sub-topics: cost, apigateway, lambda, ...
    keywords: list[str] = field(default_factory=list)


def extract_entities(text: str, known_services: list[str] | None = None) -> Entities:
    e, low = Entities(), text.lower()
    ticket_text = _AWS_ARN.sub(" ", text)
    for m in _TICKET.findall(ticket_text):
        k = m.upper()
        if k not in _NOT_TICKET and not re.fullmatch(r"P[1-5]-\d+", k) and k not in e.tickets:
            e.tickets.append(k)
    for m in _PRIORITY.finditer(text):
        p = f"P{m.group(1) or m.group(2)}"
        if p not in e.priorities: e.priorities.append(p)
    for name, aliases in INTEGRATION_ALIASES.items():
        hay = re.sub(r"azure monitor|application insights", " ", low) if name == "datadog" else low
        if any(re.search(rf"\b{re.escape(a)}\b", hay) for a in aliases):
            e.integrations.append(name)
    if e.tickets and "jira" not in e.integrations:
        e.integrations.append("jira")
    e.trace_ids = [m for m in _TRACE.findall(text)]
    e.request_ids = list(dict.fromkeys(_REQ.findall(text) + _UUID.findall(text)))
    for w, s in _STATUS_WORDS.items():
        if re.search(rf"\b{w}\b", low) and s not in e.statuses: e.statuses.append(s)
    for t, pats in {"cost": r"\b(cost|costs|spend|billing|bill|spike in spend)\b", "apigateway": r"\bapi[\s-]?gateway|apigw\b",
                    "lambda": r"\blambda\b", "5xx": r"\b5xx|5\d\d errors?\b", "alarm": r"\balarms?\b", "logs": r"\blogs?\b"}.items():
        if re.search(pats, low): e.topics.append(t)
    for svc in known_services or []:
        if svc.lower() in low: e.services.append(svc)
    for q in re.findall(r"[\"'`]([\w .:/-]{3,60})[\"'`]", text):
        e.keywords.append(q)
    return e
