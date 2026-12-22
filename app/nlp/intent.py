from __future__ import annotations
import re
from dataclasses import dataclass
from app.nlp.entities import Entities


@dataclass
class IntentResult:
    name: str            # LIST | COUNT | STATUS | INVESTIGATE | RCA | CORRELATE | SIMILAR | CHAT
    confidence: float
    reasons: list[str]


_RULES = [
    ("RCA", r"\b(rca|root[\s-]?cause|post[\s-]?mortem|postmortem|incident report)\b"),
    ("CORRELATE", r"\b(correlat\w*|relate[sd]? to|cross[\s-]?check|compare .* (with|against)|along with)\b"),
    ("SIMILAR", r"\b(similar|seen (this )?before|previous(ly)?|past incidents?|historical|happened before|recurr\w*|same (issue|problem))\b"),
    ("INVESTIGATE", r"\b(investigate|investigation|why|what happened|what caused|debug|troubleshoot|look into|analy[sz]e|dig into|explain|spike|drop|degrad\w*)\b"),
    ("COUNT", r"\b(how many|count|number of|total)\b"),
    ("LIST", r"\b(show|list|get|fetch|display|give me|what are|which|find|pull|check|see|any)\b"),
    ("STATUS", r"\b(status|state|health|is .* (up|down|running|healthy)|are there)\b"),
]


def detect_intent(text: str, ent: Entities) -> IntentResult:
    low = text.lower()
    hits = [(n, bool(re.search(p, low))) for n, p in _RULES]
    matched = [n for n, h in hits if h]
    if ent.tickets and not any(n in matched for n in ("RCA", "SIMILAR", "CORRELATE")):
        # a bare ticket key or "investigate KEY" => investigation; "show KEY" => still investigate (ticket + context)
        return IntentResult("INVESTIGATE", 0.9, ["ticket key present"])
    for n, h in hits:               # rule order = precedence
        if h:
            return IntentResult(n, 0.85 if len(matched) == 1 else 0.7, [f"matched {n.lower()} pattern"] + ([f"also: {', '.join(matched[1:])}"] if len(matched) > 1 else []))
    if ent.integrations:
        return IntentResult("LIST", 0.5, ["integration mentioned without verb"])
    return IntentResult("CHAT", 0.4, ["no actionable pattern"])
