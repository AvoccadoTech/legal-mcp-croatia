"""HTTP access to the e-Oglasna ploča sudova public API.

The API needs no key and publishes no documented rate limit, but it does
return 429. We stay deliberately well under whatever it tolerates rather
than discovering the ceiling in production.
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

import httpx

BASE_URL = "https://e-oglasna.pravosudje.hr"
USER_AGENT = (
    "legal-mcp-croatia/0.1 "
    "(+https://github.com/AvoccadoTech/legal-mcp-croatia)"
)

# Endpoints. /court-notice carries court, caseNumber and caseType, which
# /notice does not — so court searches use the richer endpoint.
#
# The bankruptcy paths are separate endpoints rather than a filter: caseType
# is accepted as a query parameter on /court-notice and ignored, exactly like
# the JSON `filter` object. These paths are the only way to narrow by type.
COURT_NOTICE = "/api/v1/court-notice"
ANY_NOTICE = "/api/v1/notice"
COMPANY_BANKRUPTCY = "/api/v1/court-notice/legal-person-bankruptcy"
PERSONAL_BANKRUPTCY = "/api/v1/court-notice/natural-person-bankruptcy"
COURTS = "/api/v1/court/all"


class RateLimiter:
    """Token bucket, shared by every request this process makes."""

    def __init__(self, rate_per_sec: float = 2.0, burst: int = 2) -> None:
        self._rate = rate_per_sec
        self._capacity = float(burst)
        self._tokens = float(burst)
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                elapsed = now - self._updated
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._updated = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                await asyncio.sleep((1.0 - self._tokens) / self._rate)


class EOglasnaError(RuntimeError):
    """Raised with a message an agent can act on, not just a status code."""


class EOglasnaClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        timeout: float = 30.0,
        max_retries: int = 4,
        rate_per_sec: float = 2.0,
    ) -> None:
        self._limiter = RateLimiter(rate_per_sec=rate_per_sec)
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "EOglasnaClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            await self._limiter.acquire()
            try:
                response = await self._client.request(method, path, **kw)
            except httpx.RequestError as exc:  # network-level, worth retrying
                last_exc = exc
                await self._backoff(attempt)
                continue

            if response.status_code == 429 or response.status_code >= 500:
                last_exc = EOglasnaError(
                    f"e-Oglasna returned {response.status_code} for {path}"
                )
                await self._backoff(attempt, response)
                continue

            if response.status_code == 404:
                raise EOglasnaError(
                    f"Not found: {path}. Check the UUID — it must come from a "
                    f"previous search result, not be constructed by hand."
                )
            if response.status_code >= 400:
                raise EOglasnaError(
                    f"e-Oglasna rejected the request ({response.status_code}) "
                    f"for {path}: {response.text[:300]}"
                )
            return response

        raise EOglasnaError(
            f"e-Oglasna unreachable after {self._max_retries} attempts: {last_exc}"
        )

    async def _backoff(self, attempt: int, response: httpx.Response | None = None) -> None:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                await asyncio.sleep(min(float(retry_after), 30.0))
                return
        await asyncio.sleep(min(2.0**attempt, 16.0) + random.uniform(0, 0.5))

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        clean = {k: v for k, v in (params or {}).items() if v not in (None, "", [])}
        response = await self._request("GET", path, params=clean)
        return response.json()

    async def get_bytes(self, url: str) -> tuple[bytes, str | None]:
        response = await self._request("GET", url)
        return response.content, response.headers.get("Content-Type")
