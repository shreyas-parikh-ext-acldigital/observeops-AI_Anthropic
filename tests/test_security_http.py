import json, httpx, pytest
from app.cache import TTLCache
from app.integrations.http import ReadOnlyHTTP
from app.integrations.mongodb import validate_filter
from app.models import IntegrationError
from app.security import AuditLog, mask, mask_obj, mask_phone, authenticate
from fastapi import HTTPException
from tests.helpers import mk_settings, transport


def test_masking():
    s = "Authorization: Bearer abcdefghijklmnop key AKIAABCDEFGHIJKLMNOP mongodb+srv://u:p@h/db api_key=supersecret123 AIza" + "a" * 35
    m = mask(s)
    for leak in ("abcdefghijklmnop", "AKIAABCDEFGHIJKLMNOP", "u:p@h", "supersecret123", "AIza" + "a" * 35): assert leak not in m
    d = mask_obj({"dd_api_key": "x", "nested": {"token": "y", "ok": "fine"}, "msg": "password=hunter22 here"})
    assert d["dd_api_key"] == "***" and d["nested"]["token"] == "***" and d["nested"]["ok"] == "fine" and "hunter22" not in d["msg"]
    assert mask_phone("+15551234567") == "+*******4567"


def test_audit_log_masks(tmp_path):
    a = AuditLog(tmp_path / "a.jsonl"); a.write(event="tool_call", args={"token": "SECRET-VALUE", "q": "ok"}, error="Bearer zzzzzzzzzzzz")
    txt = (tmp_path / "a.jsonl").read_text(); assert "SECRET-VALUE" not in txt and "zzzzzzzzzzzz" not in txt and '"q": "ok"' in txt


def test_auth(tmp_path):
    s = mk_settings(tmp_path, auth_disabled=False, api_keys=json.dumps({"k1": {"user": "a", "integrations": ["jira"]}}))
    assert authenticate(s, "k1").allows("jira") and not authenticate(s, "k1").allows("datadog")
    for bad in (None, "nope"):
        with pytest.raises(HTTPException) as e: authenticate(s, bad)
        assert e.value.status_code == 401


async def test_http_is_read_only_and_retries():
    n = {"c": 0}
    def flaky(req):
        n["c"] += 1
        return httpx.Response(503) if n["c"] == 1 else httpx.Response(200, json={"ok": True})
    h = ReadOnlyHTTP("https://x.test", transport=transport({"/g": flaky, "/search": {"ok": 1}}), retries=2, backoff=0, post_allow={"/search"})
    assert await h.get("/g") == {"ok": True} and n["c"] == 2
    assert await h.post_read("/search", {}) == {"ok": 1}
    with pytest.raises(IntegrationError): await h.post_read("/delete-everything", {})
    with pytest.raises(IntegrationError) as e: await ReadOnlyHTTP("https://x.test", transport=transport({}), retries=0).get("/missing")
    assert "404" in str(e.value)


def test_mongo_filter_validation():
    assert validate_filter({"status": {"$in": ["a"]}, "$or": [{"n": {"$gt": 1}}]})
    for bad in ({"$where": "sleep(1000)"}, {"a": {"$function": {}}}, {"$or": [{"$expr": {}}]}):
        with pytest.raises(IntegrationError): validate_filter(bad)


async def test_cache_dedupes_inflight():
    import asyncio
    c, calls = TTLCache(30), {"n": 0}
    async def slow(): calls["n"] += 1; await asyncio.sleep(0.05); return 42
    r = await asyncio.gather(*(c.get_or_set("k", slow) for _ in range(5)))
    assert calls["n"] == 1 and all(v == 42 for v, _ in r)
    assert (await c.get_or_set("k", slow))[1] is True
