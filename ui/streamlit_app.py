"""ObserveOps AI — Streamlit front-end. Talks only to the FastAPI backend and holds no credentials except the user's API key."""
import os, time, uuid
import httpx
import streamlit as st

API = os.getenv("OBSERVEOPS_API_URL", "http://localhost:8000").rstrip("/")
KEY = os.getenv("OBSERVEOPS_API_KEY", "")
H = {"X-API-Key": KEY} if KEY else {}
SEV_ORDER = ["critical", "error", "warning", "info"]
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
INTEGRATION_FIELDS = {
    "Datadog": ("datadog", [
        ("DD_API_KEY", "API key", "secret"), ("DD_APP_KEY", "Application key", "secret"),
        ("DD_SITE", "Site", "text"),
    ]),
    "Jira": ("jira", [
        ("JIRA_BASE_URL", "Base URL", "text"), ("JIRA_EMAIL", "Email", "text"),
        ("JIRA_API_TOKEN", "API token", "secret"),
    ]),
    "Confluence": ("confluence", [
        ("CONFLUENCE_BASE_URL", "Base URL", "text"), ("CONFLUENCE_EMAIL", "Email", "text"),
        ("CONFLUENCE_API_TOKEN", "API token", "secret"),
    ]),
    "Grafana": ("grafana", [("GRAFANA_URL", "Base URL", "text"), ("GRAFANA_TOKEN", "API token", "secret")]),
    "Twilio": ("twilio", [("TWILIO_ACCOUNT_SID", "Account SID", "text"), ("TWILIO_AUTH_TOKEN", "Auth token", "secret")]),
    "AWS": ("aws", [
        ("AWS_AUTH_METHOD", "Authentication method", "aws_auth"),
        ("AWS_PROFILE", "Profile name", "text"), ("AWS_DEFAULT_REGION", "Default region", "text"),
        ("AWS_ACCESS_KEY_ID", "Access key ID", "text"), ("AWS_SECRET_ACCESS_KEY", "Secret access key", "secret"),
        ("AWS_SESSION_TOKEN", "Session token", "secret"), ("AWS_ROLE_ARN", "Role ARN (optional)", "text"),
        ("AWS_EXTERNAL_ID", "External ID (optional)", "secret"),
    ]),
    "Azure": ("azure", [
        ("AZURE_TENANT_ID", "Tenant ID", "text"), ("AZURE_CLIENT_ID", "Client ID", "text"),
        ("AZURE_CLIENT_SECRET", "Client secret", "secret"), ("AZURE_SUBSCRIPTION_ID", "Subscription ID", "text"),
        ("AZURE_LOG_ANALYTICS_WORKSPACE_ID", "Log Analytics workspace ID (optional)", "text"),
    ]),
    "MongoDB": ("mongodb", [("MONGO_URI", "Connection URI", "secret"), ("MONGO_ALLOWED", "Allowed collections (JSON)", "json")]),
    "Kubernetes": ("kubernetes", [("OBSERVEOPS_K8S_ENABLED", "Enable cluster access", "k8s_enabled"),
                                  ("OBSERVEOPS_K8S_NAMESPACES", "Allowed namespaces (comma-separated)", "text")]),
}
<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df


def api(method: str, path: str, **kw):
    r = httpx.request(method, f"{API}{path}", headers=H, timeout=kw.pop("timeout", 60), **kw)
    r.raise_for_status()
    return r


def safe(fn, *a, **k):
    try: return fn(*a, **k)
    except httpx.HTTPStatusError as e: st.error(f"API error {e.response.status_code}: {e.response.text[:300]}")
    except Exception as e: st.error(f"Backend not reachable: {e}")


st.set_page_config(page_title="ObserveOps AI", page_icon="🛰️", layout="wide")
for k, v in {"sid": uuid.uuid4().hex, "msgs": [], "inv": None, "last": None}.items(): st.session_state.setdefault(k, v)

routing = None
with st.sidebar:
    st.title("ObserveOps AI")
    try: routing = api("GET", "/routing", timeout=15).json()
    except Exception: st.warning("Backend unreachable or API key missing/invalid.")
    if routing:
        pol = routing["policy"]
        st.markdown(f"**LLM mode:** `{pol['llm_mode']}`")
        st.caption(f"Usable models: {', '.join(routing['usable']) or 'none (deterministic only)'}")
        st.caption(f"Paid allowed: {pol['allow_paid']} · Gemini tier: {pol['gemini_tier']} · Cloud data: {pol['cloud_data_policy']}" + (f" · blocked sources: {', '.join(pol['cloud_blocked_sources'])}" if pol["cloud_blocked_sources"] else ""))
        for e in routing["recent_events"][-3:]:
            if e["event"] not in ("ok", "note"): st.caption(f"⚠ {e['t']} {e['model']}: {e['event']}")
    st.divider()
    page_size = st.select_slider("Rows per page", [10, 25, 50, 100], value=25)
    page = st.number_input("Page", 1, 1000, 1, help="Re-ask your last question after changing the page.")
    deep = st.toggle("Deep investigation", help="Lets the model request up to 3 extra read-only tool calls.")
    st.caption("LLM_MODE / provider settings are server-side (.env). See the LLM routing tab.")
    if st.button("New conversation"): st.session_state.update(msgs=[], sid=uuid.uuid4().hex, inv=None, last=None); st.rerun()

tabs = st.tabs(["💬 Investigation chat", "🔎 Evidence explorer", "🕒 Timeline", "📄 RCA viewer", "📚 Historical search", "🔌 Integrations", "🧭 LLM routing", "⏱ Performance"])


def ask(q: str):
    st.session_state.msgs.append({"role": "user", "content": q})
    with tabs[0]:
        with st.chat_message("user"): st.markdown(q)
        with st.chat_message("assistant"):
            with st.status("Working…", expanded=True) as status:
                job = safe(lambda: api("POST", "/investigate", json={"query": q, "session_id": st.session_state.sid, "page": int(page), "page_size": page_size, "deep": deep}).json())
                if not job: status.update(label="Failed", state="error"); return
                inv, seen, d = job["investigation_id"], 0, {}
                while True:
                    d = api("GET", f"/investigations/{inv}").json()
                    for p in d["progress"][seen:]: st.write(f"`{p['t']:>5.1f}s` **{p['stage']}** {p['detail']}")
                    seen = len(d["progress"])
                    if d["status"] != "running": break
                    time.sleep(0.4)
                status.update(label="Done" if d["status"] == "done" else "Failed", state="complete" if d["status"] == "done" else "error", expanded=False)
            r = d["response"] or {}
            st.markdown(r.get("answer", "_No answer._"), unsafe_allow_html=True)
            with st.expander("How this was answered"):
                llm = r.get("llm") or {}
                c = st.columns(4); c[0].metric("Mode", r.get("mode", "-")); c[1].metric("LLM mode", llm.get("mode", "-")); c[2].metric("Model", llm.get("model") or "none"); c[3].metric("Total", f"{(r.get('timings') or {}).get('total_ms', 0):.0f} ms")
                if llm.get("fallback_events"): st.warning("Fallback events: " + "; ".join(f"{e['model']} → {e['event']}" for e in llm["fallback_events"]))
                if llm.get("degraded"): st.info("The selected model was below the preferred capability for this task; output was validated strictly.")
                st.write("**Timings (ms)**", r.get("timings"))
                if r.get("sources"): st.dataframe([{"tool": s["tool"], "rows": s["rows"], "ms": s["ms"], "cached": s["cached"], "error": s["error"] or ""} for s in r["sources"]], hide_index=True)
                if r.get("quality"): st.write("**Quality checks**"); st.dataframe(r["quality"], hide_index=True)
                for w in r.get("warnings") or []: st.caption(w)
            st.session_state.msgs.append({"role": "assistant", "content": r.get("answer", "")}); st.session_state.inv, st.session_state.last = inv, r


with tabs[0]:
    for m in st.session_state.msgs:
        with st.chat_message(m["role"]): st.markdown(m["content"], unsafe_allow_html=True)

q = st.chat_input("e.g. Show yesterday's Datadog P1 alerts · Investigate NOCOPS-11231 · Why did AWS costs spike yesterday?")
if q: ask(q)


def pick_investigation(key: str):
    items = safe(lambda: api("GET", "/investigations").json()) or []
    if not items: st.info("No investigations yet — ask something in the chat tab."); return None
    ids = [i["id"] for i in items]; default = ids.index(st.session_state.inv) if st.session_state.inv in ids else 0
    return st.selectbox("Investigation", ids, index=default, format_func=lambda i: next(f"{x['query'][:70]} · {x['mode']} · {x['evidence_count']} evidence" for x in items if x["id"] == i), key=f"{key}_{st.session_state.inv}")   # new investigation => selector follows it


with tabs[1]:
    inv = pick_investigation("ev_pick")
    if inv:
        ev = api("GET", f"/investigations/{inv}/evidence").json()
        c = st.columns(3); src = c[0].multiselect("Source", sorted({e["source"] for e in ev})); sev = c[1].multiselect("Severity", [s for s in SEV_ORDER if any(e["severity"] == s for e in ev)]); txt = c[2].text_input("Contains")
        rows = [e for e in ev if (not src or e["source"] in src) and (not sev or e["severity"] in sev) and (not txt or txt.lower() in (e["observation"] or "").lower())]
        st.caption(f"{len(rows)} of {len(ev)} evidence items — normalised schema: evidence_id, source, service, environment, resource_id, timestamp_utc, observation, severity, trace_id, request_id, source_url, raw_reference, collection_time")
        st.dataframe(rows, hide_index=True, column_config={"source_url": st.column_config.LinkColumn("source_url")})

with tabs[2]:
    inv = pick_investigation("tl_pick")
    if inv:
        tl = api("GET", f"/investigations/{inv}/timeline").json()
        if not tl: st.info("No timestamped evidence for this investigation.")
        else:
            st.dataframe(tl, hide_index=True)
            try: st.scatter_chart([{"time": t["time"], "source": t["source"], "n": 1} for t in tl], x="time", y="source", size="n")
            except Exception: pass

with tabs[3]:
    inv = pick_investigation("rca_pick")
    if inv:
        d = api("GET", f"/investigations/{inv}").json()
        if not d["has_report"]: st.info("Reports are produced for investigation / RCA requests (e.g. “RCA for NOCOPS-123”).")
        else:
            st.markdown(f"### Conclusion level: `{d['classification']}`")
            if d["classification"] != "CONFIRMED": st.caption("Root cause is only CONFIRMED when a person stated it in the ticket and independent telemetry corroborates it.")
            md = api("GET", f"/investigations/{inv}/report.md").text; html = api("GET", f"/investigations/{inv}/report.html").text
            c = st.columns(2); c[0].download_button("⬇ Download HTML report", html, f"observeops-{inv}.html", "text/html"); c[1].download_button("⬇ Download Markdown", md, f"observeops-{inv}.md", "text/markdown")
            st.markdown(md)

with tabs[4]:
    st.caption("Search past incidents, RCAs and runbooks you are permitted to see. Historical results are context, never evidence about a current incident.")
    c = st.columns([4, 1, 1, 1]); hq = c[0].text_input("Search", placeholder="API Gateway 5xx incidents · Lambda timeout runbook"); kind = c[1].selectbox("Type", ["any", "incident", "rca", "runbook"]); svc = c[2].text_input("Service"); src = c[3].selectbox("Source", ["any", "jira", "confluence"])
    if hq:
        res = safe(lambda: api("POST", "/rag/search", json={"query": hq, "k": 15, **({"kinds": [kind]} if kind != "any" else {}), **({"service": svc} if svc else {}), **({"source": src} if src != "any" else {})}).json())
        if res is not None:
            st.dataframe([{"type": h["kind"], "title": h["title"], "score": h["score"], "matched via": "+".join(h["via"]), "snippet": h["snippet"], "link": h["url"]} for h in res], hide_index=True, column_config={"link": st.column_config.LinkColumn("link")}) if res else st.info("Nothing found you are permitted to see.")

with tabs[5]:
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
    if st.button("Check integrations"):
        res = safe(lambda: api("GET", "/health/integrations", timeout=120).json())
        if res: st.dataframe([{"integration": r["integration"], "status": "ok" if r["ok"] else ("not configured" if not r["configured"] else "FAILING"), "latency_ms": r.get("latency_ms", ""), "detail": r["detail"]} for r in res], hide_index=True)
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
    if st.button("Check integrations", key="check_integrations"):
        res = safe(lambda: api("GET", "/health/integrations", timeout=120).json())
        if res: st.session_state.integration_health = res
    health = st.session_state.get("integration_health")
    if health:
        columns = st.columns([1.15, 1.15, 0.9, 3.5], vertical_alignment="center")
        for col, label in zip(columns, ("integration", "status", "latency_ms", "detail")):
            col.markdown(f"**{label}**")
        for row in health:
            integration, status, latency, detail = st.columns([1.15, 1.15, 0.9, 3.5], vertical_alignment="center")
            integration.write(row["integration"])
            if row["ok"]:
                status.badge("OK", icon=":material/check_circle:", color="green")
            elif not row["configured"]:
                status.badge("Not configured", icon=":material/pending:", color="gray")
            else:
                status.badge("Failing", icon=":material/error:", color="red")
            latency.write(f"{row.get('latency_ms', '')}" if row.get("latency_ms") is not None else "")
            detail.caption(row["detail"])

    st.subheader("Add integration")
    service = st.selectbox("Service", list(INTEGRATION_FIELDS), key="integration_service")
    integration_name, fields = INTEGRATION_FIELDS[service]
    with st.form("integration_config", border=True):
        values = {}
        for env_name, label, kind in fields:
            key = f"integration_{integration_name}_{env_name.lower()}"
            if kind == "secret":
                values[env_name] = st.text_input(label, type="password", placeholder="Set or replace; leave blank to keep saved value", key=key)
            elif kind == "aws_auth":
                values[env_name] = st.selectbox(label, ["auto", "profile", "keys", "default"],
                                                index=1, key=key) if integration_name == "aws" else ""
            elif kind == "k8s_enabled":
                values[env_name] = str(st.checkbox(label, value=True, key=key)).lower()
            elif kind == "json":
                values[env_name] = st.text_area(label, placeholder='{"database": ["collection"]}', key=key)
            else:
                placeholder = {
                    "DD_SITE": "datadoghq.com",
                    "AWS_PROFILE": "shreyas",
                    "AWS_DEFAULT_REGION": "us-east-1",
                }.get(env_name, "")
                values[env_name] = st.text_input(label, placeholder=placeholder, key=key)
        st.caption("Credentials are never displayed again. Leave secret fields blank to keep their saved values.")
        save_clicked = st.form_submit_button("Save integration", icon=":material/save:", type="primary")
        test_clicked = st.form_submit_button("Test connection", icon=":material/lan:")
    if save_clicked or test_clicked:
        action = "save" if save_clicked else "test"
        result = safe(lambda: api("POST", f"/integrations/{integration_name}/{action}",
                                  json={"values": values}, timeout=120).json())
        if result:
            if test_clicked:
                if result.get("ok"):
                    st.success(f"{service} connection successful: {result['detail']}")
                elif not result.get("configured"):
                    st.warning("This integration is not configured yet. Enter the required settings and try again.")
                else:
                    st.error(f"{service} connection failed: {result['detail']}")
                st.session_state.integration_last_test = result
            else:
                st.success(f"{service} settings saved and applied. Configured: {result['configured']}.")
                st.caption("Changes are also saved in the backend .env file.")
<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
=======
    if st.button("Check integrations"):
        res = safe(lambda: api("GET", "/health/integrations", timeout=120).json())
        if res: st.dataframe([{"integration": r["integration"], "status": "ok" if r["ok"] else ("not configured" if not r["configured"] else "FAILING"), "latency_ms": r.get("latency_ms", ""), "detail": r["detail"]} for r in res], hide_index=True)
<<<<<<< HEAD
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df

with tabs[6]:
    if routing:
        st.write("**Policy**", routing["policy"])
        st.write("**Providers**"); st.dataframe([{"provider": p, **v} for p, v in routing["providers"].items()], hide_index=True)
        st.write("**Models**"); st.dataframe([{"model": m, **{k: v for k, v in i.items()}} for m, i in routing["models"].items()], hide_index=True)
        st.write("**Recent fallback / routing events**"); st.dataframe([e for e in routing["recent_events"] if e["event"] != "note"][::-1] or [{"info": "none yet"}], hide_index=True)
        st.write("**Retrieval (RAG)**", routing["rag"])
        st.code("# Windows PowerShell — change mode, then restart the API\n$env:LLM_MODE = \"local\"   # hybrid | auto | paid | free | local | builtin\nuvicorn app.main:app_factory --factory --port 8000", language="powershell")

with tabs[7]:
    m = safe(lambda: api("GET", "/metrics").json())
    if m: st.dataframe([{"mode": k, "requests": v["count"], "p50 ms": v["total_ms"]["p50"], "p95 ms": v["total_ms"]["p95"], "max ms": v["total_ms"]["max"], "tools p50": v["tools_ms_p50"], "llm p50": v["llm_ms_p50"], "plan p95": v["plan_ms_p95"], "tool cache hit": v["tool_cache_hit_rate"]} for k, v in m.items()], hide_index=True)
    else: st.info("Measurements appear after you run some queries. All numbers are real timings from this server process.")
    if st.session_state.last: st.write("**Last request**", st.session_state.last.get("timings"))
