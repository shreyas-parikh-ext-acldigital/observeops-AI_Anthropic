import httpx, pytest
<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
import sys, types
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
import sys, types
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
from app.llm.router import LLMRouter, LLMUnavailable
from app.llm.routing import Mode, Task
from tests.helpers import mk_settings, transport

OK_G = {"candidates": [{"content": {"parts": [{"text": '{"ok":1}'}]}}]}
OK_O = {"message": {"content": '{"ok":1}'}}
OK_P = {"choices": [{"message": {"content": '{"ok":1}'}}]}
BASE = dict(GEMINI_API_KEY="gk", gemini_models="gem-flash,gem-flash-lite", ollama_models="qwen2.5:3b,qwen2.5:7b,llama3.1:8b", llm_retries=1)
PAID = dict(PAID_LLM_BASE_URL="https://paid.test/v1", PAID_LLM_API_KEY="pk", PAID_LLM_MODELS="big-model")
async def nosleep(_): ...


def router(tmp_path, routes=None, **kw):
    t = transport({"/v1beta/models/": OK_G, "/api/chat": OK_O, "/v1/chat/completions": OK_P, **(routes or {})})
    return LLMRouter(mk_settings(tmp_path, **{**BASE, **kw}), t, sleep=nosleep), t


def hosts(t): return {("gemini" if "/v1beta" in str(r.url.path) else "ollama" if "/api/" in str(r.url.path) else "paid") for r in t.seen}


async def test_builtin_never_calls_any_model(tmp_path):
    r, t = router(tmp_path, **PAID, llm_mode="builtin")
    assert r.any_available() is False and r.chain() == []
    with pytest.raises(LLMUnavailable, match="builtin"): await r.generate_task(Task.RCA, "s", "p")
    assert t.seen == []


async def test_local_mode_only_ollama(tmp_path):
    r, t = router(tmp_path, **PAID, llm_mode="local", allow_paid=True)
    for task in (Task.CLASSIFY, Task.RCA): assert (await r.generate_task(task, "s", "p")).provider == "ollama"
    assert hosts(t) == {"ollama"}


async def test_free_mode_never_pays(tmp_path):
    r, t = router(tmp_path, **PAID, llm_mode="free", ollama_models="")
    assert (await r.generate_task(Task.RCA, "s", "p")).provider == "gemini" and hosts(t) == {"gemini"}       # free-tier Gemini is allowed
    r2, t2 = router(tmp_path, **PAID, llm_mode="free", gemini_tier="paid", ollama_models="")                 # same key, but billed => not free
    with pytest.raises(LLMUnavailable): await r2.generate_task(Task.RCA, "s", "p")
    assert t2.seen == []


async def test_paid_mode_only_paid(tmp_path):
    r, t = router(tmp_path, **PAID, llm_mode="paid")
    res = await r.generate_task(Task.RCA, "s", "p"); assert (res.provider, res.model) == ("paid", "big-model") and hosts(t) == {"paid"}
    r2, _ = router(tmp_path, llm_mode="paid")
    with pytest.raises(LLMUnavailable): await r2.generate_task(Task.RCA, "s", "p")                            # nothing paid configured


<<<<<<< HEAD
<<<<<<< HEAD
<<<<<<< HEAD
=======
=======
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
async def test_copilot_sdk_provider_uses_explicit_token_and_disables_tools(tmp_path, monkeypatch):
    instances = []
    class AssistantMessageData:
        def __init__(self, content): self.content = content

    class FakeSession:
        async def send_and_wait(self, prompt, **kwargs):
            self.request = (prompt, kwargs)
            return types.SimpleNamespace(data=AssistantMessageData('{"copilot":true}'))
        async def disconnect(self): self.disconnected = True

    class FakeCopilotClient:
        def __init__(self, **kwargs):
            self.options, self.sessions = kwargs, []
            instances.append(self)
        async def start(self): self.started = True
        async def list_models(self): return [types.SimpleNamespace(id="copilot-model")]
        async def create_session(self, **kwargs):
            self.session_options = kwargs
            session = FakeSession(); self.sessions.append(session)
            return session
        async def stop(self): self.stopped = True

    class FakeInProcessRuntimeConnection:
        def __init__(self, base_directory=None): self.base_directory = base_directory

    sdk = types.ModuleType("copilot")
    sdk.CopilotClient = FakeCopilotClient
    sdk.InProcessRuntimeConnection = FakeInProcessRuntimeConnection
    events = types.ModuleType("copilot.session_events"); events.AssistantMessageData = AssistantMessageData
    monkeypatch.setitem(sys.modules, "copilot", sdk)
    monkeypatch.setitem(sys.modules, "copilot.session_events", events)

    r, _ = router(tmp_path, llm_mode="paid", COPILOT_GITHUB_TOKEN="github_pat_test",
                  COPILOT_MODELS="copilot-model", ollama_models="", GEMINI_API_KEY=None)
    verified = await r.verify()
    assert verified["copilot"]["models"]["copilot-model"]["available"] is True
    result = await r.generate_task(Task.RCA, "system instructions", "prompt")

    client = instances[0]; session = client.sessions[0]
    assert result.provider == "copilot" and result.model == "copilot-model"
    assert client.options["mode"] == "empty"
    assert client.options["github"] == {"token": "github_pat_test", "use_logged_in_user": False}
    assert client.options["runtime"].base_directory == str((tmp_path / "copilot").resolve())
    assert client.session_options["tools"] == {"available_tools": []}
    assert client.session_options["system_message"] == {"mode": "append", "content": "system instructions"}
    assert session.request == ("prompt", {"timeout": r.s.llm_timeout, "response_schema": {"type": "object"}})
    await r.aclose()
    assert session.disconnected and client.stopped


async def test_copilot_verification_explains_unsupported_personal_access_token(tmp_path, monkeypatch):
    class FakeInProcessRuntimeConnection:
        def __init__(self, base_directory=None): self.base_directory = base_directory

    class FakeCopilotClient:
        def __init__(self, **kwargs): pass
        async def start(self): pass
        async def list_models(self):
            raise RuntimeError("Personal Access Tokens are not supported for this endpoint")
        async def stop(self): pass

    sdk = types.ModuleType("copilot")
    sdk.CopilotClient = FakeCopilotClient
    sdk.InProcessRuntimeConnection = FakeInProcessRuntimeConnection
    monkeypatch.setitem(sys.modules, "copilot", sdk)

    r, _ = router(tmp_path, COPILOT_GITHUB_TOKEN="github_pat_test",
                  COPILOT_MODELS="copilot-model", ollama_models="", GEMINI_API_KEY=None)
    verified = await r.verify()

    assert verified["copilot"]["models"]["copilot-model"]["reason"] == (
        "Personal Access Tokens are not accepted; configure a GitHub OAuth access token"
    )
    await r.aclose()


async def test_copilot_model_is_paid_and_requires_paid_opt_in(tmp_path):
    r, _ = router(tmp_path, llm_mode="hybrid", COPILOT_GITHUB_TOKEN="github_pat_test",
                  COPILOT_MODELS="copilot-model", ollama_models="", GEMINI_API_KEY=None)
    assert r.provider_usable("copilot") == (True, "")
    assert not r.any_available()  # A Copilot subscription provider is never enabled as free.
    r2, _ = router(tmp_path, llm_mode="hybrid", allow_paid=True, COPILOT_GITHUB_TOKEN="github_pat_test",
                   COPILOT_MODELS="copilot-model", ollama_models="", GEMINI_API_KEY=None)
    assert r2._rank(Task.RCA)[0][0].provider == "copilot"


<<<<<<< HEAD
>>>>>>> ef839b9 (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
>>>>>>> 6ee5cfe (Initial ObserveOps project Enthropic ( Smart NLP + Agentic AI))
=======
=======
>>>>>>> 6ee5cfe8f9d8d9fe49535d58ae10a67eef5a13a8
>>>>>>> b4d2cd434137cf1b75e1d1585637570b1c8aa7df
async def test_hybrid_is_task_aware_and_paid_needs_permission(tmp_path):
    r, t = router(tmp_path, **PAID, llm_mode="hybrid")
    light, notes = r._rank(Task.CLASSIFY); heavy, _ = r._rank(Task.RCA)
    assert light[0].provider == "ollama" and light[0].model == "qwen2.5:3b"                # lightweight work stays local
    assert heavy[0].provider == "gemini" and heavy[0].model == "gem-flash"                 # heavy reasoning -> free cloud
    assert all(m.provider != "paid" for m in light + heavy)                                # paid not allowed
    r2, _ = router(tmp_path, **PAID, llm_mode="hybrid", allow_paid=True)
    assert [m.provider for m in r2._rank(Task.RCA)[0]][-1] == "paid"                       # allowed, but last resort
    assert "paid" not in {m.provider for m in router(tmp_path, **PAID, llm_mode="auto")[0]._rank(Task.RCA)[0]}


async def test_capability_awareness_and_degraded_flag(tmp_path):
    r, _ = router(tmp_path, llm_mode="local", ollama_models="qwen2.5:3b", GEMINI_API_KEY=None)
    assert (await r.generate_task(Task.RCA, "s", "p")).degraded is True                    # only a 3b model exists -> best effort, flagged
    assert (await r.generate_task(Task.CLASSIFY, "s", "p")).degraded is False
    with pytest.raises(LLMUnavailable): await r.generate_task(Task.RCA, "s", "p", degrade="none")


async def test_ollama_down_falls_back_to_free_cloud_then_reports(tmp_path):
    def down(req): raise httpx.ConnectError("refused")
    r, t = router(tmp_path, {"/api/chat": down}, llm_mode="hybrid", llm_retries=0)
    res = await r.generate_task(Task.CLASSIFY, "s", "p")
    assert res.provider == "gemini" and [e["event"] for e in res.route if e["model"].startswith("ollama")][0] == "failed"
    r2, _ = router(tmp_path, {"/api/chat": down, "/v1beta/models/": httpx.Response(500)}, llm_mode="hybrid", llm_retries=0)
    with pytest.raises(LLMUnavailable) as e: await r2.generate_task(Task.CLASSIFY, "s", "p")
    assert len(e.value.route) >= 4 and "failed" in {x["event"] for x in e.value.route}


async def test_quota_exhaustion_is_remembered_not_hammered(tmp_path):
    quota = httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel-FreeTier"}})
    r, t = router(tmp_path, {"/v1beta/models/": quota}, llm_mode="free")
    a = await r.generate_task(Task.RCA, "s", "p")
    gem_calls = sum("/v1beta" in str(x.url.path) for x in t.seen)
    assert a.provider == "ollama" and gem_calls == 2 and any(e["event"] == "quota_exhausted" for e in a.route)    # one call per gemini model, zero retries
    assert r.provider_usable("gemini")[0] is False and "quota" in r.provider_usable("gemini")[1]                  # 2 models dry => provider cooling down
    await r.generate_task(Task.RCA, "s", "p"); await r.generate_task(Task.RCA, "s", "p")
    assert sum("/v1beta" in str(x.url.path) for x in t.seen) == gem_calls                                         # no more Gemini calls


async def test_quota_expires_after_cooldown(tmp_path):
    now = {"t": 1000.0}
    r = LLMRouter(mk_settings(tmp_path, **BASE, llm_mode="free", quota_cooldown=100), transport({"/v1beta/models/": httpx.Response(429, text="PerDay quota"), "/api/chat": OK_O}), sleep=nosleep, clock=lambda: now["t"])
    await r.generate_task(Task.RCA, "s", "p"); assert r.provider_usable("gemini")[0] is False
    now["t"] += 101; assert r.provider_usable("gemini")[0] is True


async def test_auth_error_not_retried_and_provider_blocked(tmp_path):
    r, t = router(tmp_path, {"/v1beta/models/": httpx.Response(401, json={"error": {"message": "API key expired"}})}, llm_mode="free")
    res = await r.generate_task(Task.RCA, "s", "p"); assert res.provider == "ollama" and any(e["event"] == "auth_failed" for e in res.route)
    assert sum("/v1beta" in str(x.url.path) for x in t.seen) == 1                                     # one attempt, no retry, other gemini model skipped
    ok, why = r.provider_usable("gemini"); assert not ok and "credentials unchanged" in why
    await r.generate_task(Task.RCA, "s", "p"); assert sum("/v1beta" in str(x.url.path) for x in t.seen) == 1
    r.reset_provider("gemini"); assert r.provider_usable("gemini")[0] is True


async def test_rate_limit_retries_with_retry_delay_then_succeeds(tmp_path):
    n = {"c": 0}; slept = []
    def g(req):
        n["c"] += 1
        return httpx.Response(429, text='{"error":{"message":"Quota exceeded ... PerMinute","details":[{"retryDelay":"3s"}]}}') if n["c"] == 1 else httpx.Response(200, json=OK_G)
    async def sleep(d): slept.append(d)
    r = LLMRouter(mk_settings(tmp_path, **{**BASE, "ollama_models": ""}, llm_mode="free"), transport({"/v1beta/models/": g}), sleep=sleep)
    assert (await r.generate_task(Task.RCA, "s", "p")).provider == "gemini" and slept == [3.0]


async def test_context_exceeded_skips_to_next_model(tmp_path):
    def g(req): return httpx.Response(400, text="The input token count exceeds the maximum number of tokens allowed")
    r, _ = router(tmp_path, {"/v1beta/models/": g}, llm_mode="free")
    res = await r.generate_task(Task.RCA, "s", "p"); assert res.provider == "ollama" and any(e["event"] == "context_exceeded" for e in res.route)
    big = "x" * 200_000                                           # ~50k tokens: no local model (8k window) fits, cloud blocked => explicit context failure
    r2, _ = router(tmp_path, llm_mode="local")
    with pytest.raises(LLMUnavailable) as e: await r2.generate_task(Task.RCA, "s", big)
    assert e.value.context_exceeded is True


async def test_cloud_data_policy_blocks_and_redacts(tmp_path):
    r, t = router(tmp_path, llm_mode="hybrid", cloud_blocked_sources="jira")
    res = await r.generate_task(Task.RCA, "s", "ticket text", sources={"jira", "datadog"}); assert res.provider == "ollama" and hosts(t) == {"ollama"}
    r2, t2 = router(tmp_path, llm_mode="free", ollama_models="")
    await r2.generate_task(Task.RCA, "s", "contact ann@corp.com from 10.1.2.3 phone +1 555 123 4567 key=sk-abcdef123456", sources={"datadog"})
    body = t2.seen[0].content.decode(); assert "ann@corp.com" not in body and "10.1.2.3" not in body and "555 123 4567" not in body and "<email>" in body
    r3, t3 = router(tmp_path, llm_mode="free", cloud_data_policy="none")
    assert (await r3.generate_task(Task.RCA, "s", "p", sources={"datadog"})).provider == "ollama" and "gemini" not in hosts(t3)


def test_invalid_mode_rejected():
    with pytest.raises(ValueError): Mode.parse("turbo")
