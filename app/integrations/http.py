from __future__ import annotations
import asyncio
from typing import Any, Iterable
import httpx
from app.models import IntegrationError
from app.security import mask


class ReadOnlyHTTP:
    """httpx wrapper that can only GET, plus POST to explicitly allow-listed *read* endpoints (e.g. Datadog log search).
    Retries timeouts / 429 / 5xx with exponential backoff. Error text is credential-masked."""
    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(self, base_url: str, *, headers: dict | None = None, auth: tuple[str, str] | None = None,
                 timeout: float = 20.0, retries: int = 2, post_allow: Iterable[str] = (),
                 transport: httpx.AsyncBaseTransport | None = None, backoff: float = 0.4):
        self.post_allow = set(post_allow)
        self.retries, self.backoff = retries, backoff
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/"), headers=headers, auth=auth,
                                        timeout=timeout, transport=transport, follow_redirects=False)

    async def get(self, path: str, params: dict | None = None, headers: dict | None = None) -> Any:
        return await self._send("GET", path, params=params, headers=headers)

    async def post_read(self, path: str, json: dict, headers: dict | None = None) -> Any:
        if path not in self.post_allow:
            raise IntegrationError(f"POST {path} is not an allow-listed read-only endpoint")
        return await self._send("POST", path, json=json, headers=headers)

    async def _send(self, method: str, path: str, **kw) -> Any:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                r = await self.client.request(method, path, **kw)
                if r.status_code in self.RETRY_STATUS and attempt < self.retries:
                    ra = r.headers.get("Retry-After")
                    await asyncio.sleep(min(float(ra), 5) if ra and ra.replace(".", "").isdigit() else self.backoff * 2 ** attempt)
                    continue
                if r.status_code >= 400:
                    raise IntegrationError(f"{method} {path} -> HTTP {r.status_code}: {mask(r.text[:200])}", r.status_code)
                return r.json() if r.content else {}
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = e
                if attempt < self.retries:
                    await asyncio.sleep(self.backoff * 2 ** attempt); continue
                raise IntegrationError(f"{method} {path} failed: {type(e).__name__}: {mask(e)}") from e
        raise IntegrationError(f"{method} {path} failed: {mask(last)}")

    async def aclose(self):
        await self.client.aclose()
