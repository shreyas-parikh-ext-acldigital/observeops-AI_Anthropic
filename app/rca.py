"""Evidence-driven RCA: deterministic classification + 14-section report rendered to Markdown and standalone HTML.
Every material statement carries evidence IDs. Classification is computed here from evidence, never taken from a model."""
from __future__ import annotations
import html, re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from app.integrations.base import fmt_ts

LEVELS = ("CONFIRMED", "STRONGLY_SUPPORTED", "POSSIBLE", "UNKNOWN")
NOT_CONFIRMED = "Root cause not confirmed with available evidence."
_CAUSE = re.compile(r"root[\s-]?cause\s*(?:is|was|:|-|—)\s*(.{6,200})", re.I)
_PLACEHOLDER = re.compile(r"^(tbd|unknown|n/?a|pending|under investigation|to be|investigating|not yet)", re.I)
_SEV = {"critical": 0, "error": 1, "warning": 2, "info": 3}


def human_stated_cause(store):
    """A root cause explicitly written by a person in a Jira COMMENT of this incident (ticket templates/placeholders are ignored)."""
    for e in store.items:
        if e.source == "jira" and e.kind == "message":
            m = _CAUSE.search(e.message)
            if m and not _PLACEHOLDER.match(m.group(1).strip()): return e.id, m.group(1).strip()
    return None


def deterministic_hypotheses(rep, store, gate_ok: bool) -> list[dict]:
    """Rule-based candidate causes expressed purely as observed ordering. Used in builtin mode and when no LLM is usable."""
    if not gate_ok: return []
    out = []
    for d in rep.dependencies:
        if d["lag_s"] >= 0:
            srcs = {store.by_id[i].source for i in d["evidence_ids"] if i in store.by_id}
            out.append({"text": f"{d['upstream']} (upstream) showed errors {d['lag_s']:.0f}s before {d['downstream']} (downstream); the failure may have originated upstream.", "evidence": d["evidence_ids"],
                        "confidence": "medium" if len(srcs) >= 2 else "low", "precedent": [], "deterministic": True})
    for c in rep.clusters[:2]:
        first = store.by_id[c.evidence_ids[0]]
        out.append({"text": f"The earliest error signal in the {', '.join(c.sources)} cluster came from {first.source}{' / ' + first.service if first.service else ''} at {first.ts:%H:%M:%S} UTC ({first.message.splitlines()[0][:80]}); other sources followed within minutes.",
                    "evidence": c.evidence_ids[:6], "confidence": "low", "precedent": [], "deterministic": True})
    return out[:3]


def classify(hyps: list[dict], rep, store, gate_ok: bool, quality_ok: bool, gate_why: str = "") -> tuple[str, str]:
    if not gate_ok: return "UNKNOWN", gate_why or "no cross-source correlation was found in the evidence"
    if not hyps: return "UNKNOWN", "no evidence-backed hypothesis could be formed"
    top = hyps[0]; ids = set(top["evidence"]); srcs = {store.by_id[i].source for i in ids if i in store.by_id}
    linked = any(ids & set(l["evidence_ids"]) for l in rep.id_links) or any(d["lag_s"] >= 0 and set(d["evidence_ids"]) <= ids for d in rep.dependencies) \
        or any(len(ids & set(c.evidence_ids)) >= 2 for c in rep.clusters)
    if len(srcs) >= 2 and linked and quality_ok and not rep.conflicts:
        h = human_stated_cause(store)
        if h: return "CONFIRMED", f"a person stated the root cause in {h[0]} and independent telemetry from {len(srcs)} sources corroborates this hypothesis"
        return "STRONGLY_SUPPORTED", f"{len(srcs)} independent sources agree via shared identifiers, timing or dependency order; no human confirmation or conflicting evidence"
    why = []
    if len(srcs) < 2: why.append("cited evidence comes from a single source")
    if not linked: why.append("cited evidence is not tied together by IDs, timing or dependency order")
    if not quality_ok: why.append("quality checks failed")
    if rep.conflicts: why.append(f"{len(rep.conflicts)} conflicting observation(s)")
    return "POSSIBLE", "; ".join(why) or "supported by some evidence but not corroborated"


@dataclass
class RCAReport:
    investigation_id: str; title: str; classification: str; reason: str; sections: list[tuple[str, list]]; generated: str

    def markdown(self) -> str:
        out = [f"# {self.title}", f"_Investigation {self.investigation_id} · generated {self.generated} · **{self.classification}**_"]
        for i, (name, blocks) in enumerate(self.sections, 1):
            out.append(f"## {i}. {name}")
            for b in blocks:
                if b[0] in ("p", "note"): out.append(("> " if b[0] == "note" else "") + b[1])
                elif b[0] == "ul": out.append("\n".join(f"- {x}" for x in b[1]))
                elif b[0] == "table":
                    from app.render import md_table
                    out.append(md_table(b[1], b[2]))
        return "\n\n".join(out)

    def html(self) -> str:
        E = lambda x: html.escape(str(x if x is not None else ""))
        def cell(v, col):
            s = str(v if v is not None else "")
            if s.startswith(("http://", "https://")): return f'<a href="{E(s)}" rel="noopener noreferrer">open</a>'
            return re.sub(r"\bE\d+\b|\bR\d+\b", lambda m: f"<code>{m.group(0)}</code>", E(s))
        body = []
        for i, (name, blocks) in enumerate(self.sections, 1):
            body.append(f"<section><h2>{i}. {E(name)}</h2>")
            for b in blocks:
                if b[0] == "p": body.append(f"<p>{cell(b[1], '')}</p>")
                elif b[0] == "note": body.append(f'<p class="note">{cell(b[1], "")}</p>')
                elif b[0] == "ul": body.append("<ul>" + "".join(f"<li>{cell(x, '')}</li>" for x in b[1]) + "</ul>")
                elif b[0] == "table":
                    body.append('<div class="t"><table><thead><tr>' + "".join(f"<th>{E(c)}</th>" for c in b[1]) + "</tr></thead><tbody>" +
                                "".join("<tr>" + "".join(f"<td>{cell(r.get(c), c)}</td>" for c in b[1]) + "</tr>" for r in b[2]) + "</tbody></table></div>" if b[2] else "<p><em>None.</em></p>")
            body.append("</section>")
        badge = {"CONFIRMED": "#1a7f37", "STRONGLY_SUPPORTED": "#2f6fdb", "POSSIBLE": "#b7791f", "UNKNOWN": "#6b7280"}[self.classification]
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{E(self.title)}</title>
<style>:root{{color-scheme:light dark;--bg:#fff;--fg:#1f2328;--mut:#656d76;--line:#d0d7de;--card:#f6f8fa}}@media(prefers-color-scheme:dark){{:root{{--bg:#0d1117;--fg:#e6edf3;--mut:#8b949e;--line:#30363d;--card:#161b22}}}}
body{{font:15px/1.55 system-ui,Segoe UI,sans-serif;background:var(--bg);color:var(--fg);max-width:1100px;margin:2rem auto;padding:0 1rem}}h1{{margin:.2rem 0}}h2{{border-bottom:1px solid var(--line);padding-bottom:.3rem;margin-top:2rem}}
.meta{{color:var(--mut)}}.badge{{display:inline-block;padding:.15rem .6rem;border-radius:1rem;color:#fff;background:{badge};font-weight:600}}.note{{background:var(--card);border-left:4px solid {badge};padding:.6rem .8rem}}
.t{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{border:1px solid var(--line);padding:.35rem .5rem;text-align:left;vertical-align:top}}th{{background:var(--card)}}code{{background:var(--card);padding:0 .25rem;border-radius:3px}}a{{color:#4493f8}}
@media print{{body{{max-width:none}}}}</style></head><body><h1>{E(self.title)}</h1>
<p class="meta">Investigation {E(self.investigation_id)} · generated {E(self.generated)} · <span class="badge">{E(self.classification)}</span></p>{''.join(body)}</body></html>"""


def build_report(*, inv_id, query, mode, window_label, results, store, rep, hyps, analysis, classification, reason, quality, hits, model, route, warnings, tz, service_map, steps_planned, deterministic: bool) -> RCAReport:
    T = lambda dt: fmt_ts(dt, tz)
    ev = sorted(store.items, key=lambda e: (_SEV.get(e.severity, 3), e.ts.timestamp() if e.ts else 9e18))
    ids = lambda xs: ", ".join(xs)
    S: list[tuple[str, list]] = []
    top = hyps[0] if hyps else None

    # 1 executive summary
    ex = [("note", f"**{classification}** — {reason}.")]
    if classification == "UNKNOWN": ex.append(("p", NOT_CONFIRMED))
    elif top: ex.append(("p", f"Leading hypothesis ({top['confidence']} confidence, {'rule-based' if top.get('deterministic') else 'model-proposed'}): {top['text']} [{ids(top['evidence'])}]"))
    srcs = sorted({e.source for e in store.items}); ex.append(("p", f"{len(store.items)} evidence items from {', '.join(srcs) or 'no source'} were analysed" + (f"; {store.duplicates} duplicate observation(s) merged." if store.duplicates else ".")))
    if classification != "CONFIRMED": ex.append(("p", "No root cause is presented as confirmed unless a person stated it in the incident ticket and independent telemetry corroborates it."))
    S.append(("Executive Summary", ex))

    # 2 overview
    tk = next((r for r in results if r.tool == "jira.get_issue" and r.rows), None)
    ov = [("table", ["Field", "Value"], tk.rows)] if tk else [("table", ["Field", "Value"], [{"Field": "Request", "Value": query}, {"Field": "Window", "Value": window_label or "n/a"}])]
    ov[0][2].append({"Field": "Mode / tools", "Value": f"{mode}: {', '.join(sorted({r.tool for r in results}))}"}) if tk is None else None
    S.append(("Incident Overview", ov))

    # 3 impacted services
    by: dict[str, list] = defaultdict(list)
    for e in store.items:
        if e.service: by[e.service].append(e)
    S.append(("Impacted Services", [("table", ["Service", "Evidence", "Sources", "Worst severity", "IDs"],
              [{"Service": s, "Evidence": len(v), "Sources": ", ".join(sorted({x.source for x in v})), "Worst severity": min((x.severity for x in v), key=lambda z: _SEV.get(z, 3)), "IDs": ", ".join(x.id for x in v[:6])} for s, v in sorted(by.items(), key=lambda kv: -len(kv[1]))])]))

    # 4 timeline
    timed = sorted((e for e in store.items if e.ts), key=lambda e: e.ts)
    S.append(("Incident Timeline", [("table", ["Time", "Source", "Service", "ID", "Observation"], [{"Time": T(e.ts), "Source": e.source, "Service": e.service or "-", "ID": e.id, "Observation": e.message.splitlines()[0][:150]} for e in timed[:40]]),
                                    *([("p", f"Timeline shows 40 of {len(timed)} timestamped events.")] if len(timed) > 40 else [])]))

    # 5 alert details
    S.append(("Alert Details", [("table", ["ID", "Time", "Source", "Severity", "Alert", "Environment", "Link"], [{"ID": e.id, "Time": T(e.ts), "Source": e.source, "Severity": e.severity, "Alert": e.message.splitlines()[0][:120], "Environment": e.environment or "-", "Link": e.url or ""} for e in ev if e.kind == "alert"][:30])]))

    # 6 cross-tool evidence
    S.append(("Cross-Tool Evidence", [("table", ["Tool", "Outcome"], [{"Tool": r.tool, "Outcome": ("ERROR: " + r.error[:100]) if r.error else f"{len(r.rows)} rows, {len(r.evidence)} evidence"} for r in results]),
              ("table", ["ID", "Time", "Source", "Service", "Severity", "Trace/Request", "Observation", "Link"], [{"ID": e.id, "Time": T(e.ts), "Source": e.source, "Service": e.service or "-", "Severity": e.severity, "Trace/Request": e.ids.get("trace_id") or e.ids.get("request_id") or "", "Observation": e.message.splitlines()[0][:140], "Link": e.url or ""} for e in ev[:30]])]))

    # 7 dependency analysis
    dep = [("table", ["Upstream", "Downstream", "Observed lag (s)", "Evidence"], [{"Upstream": d["upstream"], "Downstream": d["downstream"], "Observed lag (s)": f"{d['lag_s']:.0f}", "Evidence": ids(d["evidence_ids"])} for d in rep.dependencies])] if rep.dependencies else [("p", "No dependency ordering could be observed between configured services in this evidence." if service_map else "No service dependency map is configured (OBSERVEOPS_SERVICE_MAP).")]
    imp = set(by); cfg = [(u, d) for u, ds in service_map.items() for d in ds if u in imp or d in imp]
    if cfg: dep.append(("ul", [f"Configured relationship {u} → {d}: " + ("; ".join(f"{x} has {len(by[x])} evidence item(s)" if x in imp else f"{x} has no error evidence in this investigation" for x in (u, d))) for u, d in cfg]))
    if rep.id_links: dep.append(("table", ["Shared identifier", "Value", "Seen in", "Evidence"], [{"Shared identifier": l["kind"], "Value": l["value"], "Seen in": ", ".join(l["sources"]), "Evidence": ids(l["evidence_ids"][:6])} for l in rep.id_links[:8]]))
    if rep.conflicts: dep.append(("note", "Conflicting evidence: " + " | ".join(f"{c['text']} [{ids(c['evidence_ids'])}]" for c in rep.conflicts)))
    S.append(("Service Dependency Analysis", dep))

    # 8 root cause / 9 supporting evidence
    if top and classification != "UNKNOWN":
        rc = [("note", f"**{classification}**: {top['text']} [{ids(top['evidence'])}]"), ("p", f"Confidence: {top['confidence']}. Basis: {reason}. This is {'a rule-based reading of event ordering' if top.get('deterministic') else 'a model-proposed hypothesis that passed evidence validation'}; correlation is not causation.")]
    else: rc = [("note", NOT_CONFIRMED), ("p", f"Reason: {reason}.")]
    S.append(("Root Cause", rc))
    sup = [e for e in store.items if top and e.id in top["evidence"]] if top else []
    S.append(("Supporting Evidence", [("table", ["ID", "Time", "Source", "Observation", "Link"], [{"ID": e.id, "Time": T(e.ts), "Source": e.source, "Observation": e.message.splitlines()[0][:160], "Link": e.url or ""} for e in sup]),
              ("ul", [f"{f.text} [{ids(f.evidence_ids)}] ({f.basis})" for f in rep.findings[:8]])] if sup or rep.findings else [("p", "No supporting evidence: no hypothesis could be established.")]))

    # 10 alternatives
    alt = hyps[1:]; used = set(top["evidence"]) if top else set()
    unexpl = [e.id for e in ev if e.is_error_like() and e.id not in used and e.kind not in ("ticket", "message", "doc")][:10]
    S.append(("Alternative Hypotheses", [("ul", [f"({h['confidence']}) {h['text']} [{ids(h['evidence'])}]" for h in alt]) if alt else ("p", "No alternative evidence-backed hypotheses were produced."),
              *([("p", f"Error-like signals not explained by the leading hypothesis: {', '.join(unexpl)}")] if unexpl else [])]))

    # 11 missing evidence
    miss = list(analysis.get("gaps", [])) + [f"{r.tool} failed: {r.error[:100]}" for r in results if r.error] + [f"{t} was planned but not executed" for t in steps_planned if t not in {r.tool for r in results}]
    if not any(e.kind == "log" for e in store.items): miss.append("No application log evidence was collected.")
    if not any(e.kind in ("trace",) or e.ids.get("trace_id") for e in store.items): miss.append("No distributed-trace evidence was collected.")
    S.append(("Missing Evidence", [("ul", miss or ["None identified."])]))

    # 12 corrective / 13 preventive
    steps = analysis.get("next_steps", [])
    S.append(("Corrective Actions", [("note", "Suggested read-only checks and actions — not validated by this platform and never executed automatically."), ("ul", steps or ["None proposed: the evidence does not establish what to correct."])]))
    prev = [f"Precedent R{i + 1} ({h.kind}): {h.title}" + (f" — {h.url}" if h.url else "") for i, h in enumerate(hits)]
    prev += [f"Alert {e.id} had no recovery event; verify monitor thresholds/paging." for e in store.items if e.kind == "alert" and e.data.get("recovered") is False][:3]
    S.append(("Preventive Recommendations", [("ul", prev or ["No historical runbooks or precedents were retrieved."])]))

    # 14 limitations
    lim = ["All collection was read-only; nothing was changed in any system.", "Historical documents are context only, not evidence about this incident.",
           f"Evidence reflects tool results at collection time ({T(datetime.now(timezone.utc))}); cached results may be up to a minute old.",
           f"Reasoning: {'rule-based (no generative model used)' if deterministic or not model else 'model ' + model}; classification is computed deterministically from evidence." ]
    if quality and quality.failed: lim.append("Quality checks not fully satisfied: " + "; ".join(f"{c.id} ({c.detail[:80]})" for c in quality.failed))
    lim += [w for w in warnings][:6]
    if route: lim.append("LLM routing events: " + "; ".join(f"{e['model']} {e['event']}" for e in route if e['event'] not in ('ok', 'note'))[:300] if any(e['event'] not in ('ok', 'note') for e in route) else "LLM routing: no fallbacks were needed.")
    S.append(("Investigation Limitations", [("ul", lim)]))
    title = f"Root Cause Analysis — {query.strip()[:90]}"
    return RCAReport(inv_id, title, classification, reason, S, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
