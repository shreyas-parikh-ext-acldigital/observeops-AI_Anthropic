"""Drives the real Streamlit script with AppTest against the real FastAPI app (fake integrations)."""
import json, pathlib
import httpx, pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest
from tests.test_api2 import KEYS, client

UI = str(pathlib.Path(__file__).resolve().parents[1] / "ui" / "streamlit_app.py")


def run_ui(tmp_path, monkeypatch, queries):
    with client(tmp_path) as tc:
        monkeypatch.setattr(httpx, "request", lambda method, url, **kw: tc.request(method, url.replace("http://localhost:8000", ""), **{k: v for k, v in kw.items() if k != "timeout"}))
        monkeypatch.setenv("OBSERVEOPS_API_KEY", "alice")
        at = AppTest.from_file(UI, default_timeout=30).run()
        for q in queries: at.chat_input[0].set_value(q).run()
        return at


def test_ui_renders_all_tabs_and_answers_simple_and_rca_queries(tmp_path, monkeypatch):
    at = run_ui(tmp_path, monkeypatch, ["show datadog alerts today", "RCA for NOCOPS-1"])
    assert not at.exception, at.exception
    assert len(at.tabs) == 8 and [t.label for t in at.tabs][3] == "📄 RCA viewer"
    text = " ".join(m.value for m in at.markdown)
    assert "orders 5xx" in text and "Root Cause Analysis" in text and "STRONGLY_SUPPORTED" in text                 # fast table + RCA report + conclusion level
    assert "LLM mode:" in " ".join(m.value for m in at.sidebar.markdown)
    rca = at.tabs[3]; md = " ".join(m.value for m in rca.markdown)
    assert "Conclusion level: `STRONGLY_SUPPORTED`" in md and "## 8. Root Cause" in md and "Investigation Limitations" in md          # RCA viewer shows the stored 14-section report
    assert any(type(c).__name__ == "Block" and len(c.children) == 2 for c in rca.children.values())                                     # HTML + Markdown download buttons


def test_ui_survives_unreachable_backend(monkeypatch):
    def boom(*a, **k): raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "request", boom)
    at = AppTest.from_file(UI, default_timeout=30).run()
    assert not at.exception and any("unreachable" in w.value.lower() for w in at.sidebar.warning)
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df


def test_integration_form_switches_services_and_shows_save_and_test(monkeypatch):
    def boom(*a, **k): raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "request", boom)
    at = AppTest.from_file(UI, default_timeout=30).run()
    assert not at.exception
    assert at.selectbox(key="integration_service").options == [
        "Datadog", "Jira", "Confluence", "Grafana", "Twilio", "AWS", "Azure", "MongoDB", "Kubernetes"
    ]

    at.selectbox(key="integration_service").select("AWS").run()

    assert not at.exception
    assert at.selectbox(key="integration_aws_aws_auth_method").value == "profile"
    assert {item.label for item in at.text_input} >= {"Profile name", "Default region", "Secret access key"}
    assert {item.label for item in at.form_submit_button} == {"Save integration", "Test connection"}
<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
