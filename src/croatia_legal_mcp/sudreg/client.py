"""HTTP access to the Sudski registar open-data API (sudreg_javni v3).

Two things about this API decide the whole design of the monitor.

**It is a replication API, not a lookup API.** Of its 39 methods, exactly
one — `/detalji_subjekta` — takes an identifier. Every other table
(`/tvrtke`, `/sjedista`, `/temeljni_kapitali`, `/promjene`, …) is a full
dump with `offset`/`limit` and no way to filter by MBS. It is built for
someone mirroring the register nightly, not for someone asking about one
company. A watchlist check therefore goes one entity at a time through
`/detalji_subjekta`, which is cheap and precise, rather than paging the
whole `/promjene` table and intersecting it.

**Every subject carries an SCN.** `scn_zadnje_izmjene` is an Oracle system
change number: monotonically increasing, per-subject, returned on every
read. That is what makes a stateless monitor possible — the caller keeps
the last SCN it saw, we compare, and nobody has to store a watchlist here.

Credentials are free but not open: register at https://sudreg-data.gov.hr/
and set SUDREG_CLIENT_ID and SUDREG_CLIENT_SECRET. Both values end in two
literal dots. They are part of the credential — do not trim them.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from typing import Any

import httpx

from .. import USER_AGENT
from ..ratelimit import RateLimiter

BASE_URL = "https://sudreg-data.gov.hr/api/javni"
TOKEN_URL = "https://sudreg-data.gov.hr/api/oauth/token"

# The one identifier-keyed method.
SUBJECT_DETAIL = "/detalji_subjekta"
# Full-table methods used here. `tvrtka_naziv` on /subjekti is the only
# server-side text filter the public API offers.
SUBJECTS = "/subjekti"
SNAPSHOTS = "/snapshots"
COURTS = "/sudovi"

REGISTRATION_URL = "https://sudreg-data.gov.hr/"

CREDENTIALS_MISSING = (
    "Sudski registar needs credentials. Register free at "
    f"{REGISTRATION_URL} and set SUDREG_CLIENT_ID and SUDREG_CLIENT_SECRET "
    "in the environment of the MCP server. Both values end in two dots — "
    "keep them."
)


class SudregError(RuntimeError):
    """Raised with a message an agent can act on, not just a status code."""


class SudregClient:
    def __init__(
        self,
        base_url: str = BASE_URL,
        token_url: str = TOKEN_URL,
        client_id: str | None = None,
        client_secret: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 4,
        rate_per_sec: float = 3.0,
    ) -> None:
        # Read at call time rather than import time: an MCP host may set the
        # environment after this module is imported.
        self._client_id = (
            client_id
            if client_id is not None
            else os.environ.get("SUDREG_CLIENT_ID", "")
        )
        self._client_secret = (
            client_secret
            if client_secret is not None
            else os.environ.get("SUDREG_CLIENT_SECRET", "")
        )
        self._token_url = token_url
        self._limiter = RateLimiter(rate_per_sec=rate_per_sec, burst=3)
        self._max_retries = max_retries
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
        )

    @property
    def configured(self) -> bool:
        return bool(self._client_id and self._client_secret)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "SudregClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------
    # OAuth2 client credentials
    # ------------------------------------------------------------------

    async def _access_token(self) -> str:
        """Fetch and cache a bearer token.

        The token lasts six hours. We refresh a minute early rather than
        discover expiry halfway through a watchlist run.
        """
        if not self.configured:
            raise SudregError(CREDENTIALS_MISSING)

        async with self._token_lock:
            if self._token and time.monotonic() < self._token_expires_at:
                return self._token

            await self._limiter.acquire()
            try:
                response = await self._client.post(
                    self._token_url,
                    auth=(self._client_id, self._client_secret),
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    content="grant_type=client_credentials",
                )
            except httpx.RequestError as exc:
                raise SudregError(
                    f"Sudski registar token endpoint unreachable: {exc}"
                ) from exc

            if response.status_code in (400, 401, 403):
                raise SudregError(
                    "Sudski registar rejected the credentials "
                    f"({response.status_code}). Check SUDREG_CLIENT_ID and "
                    "SUDREG_CLIENT_SECRET — both end in two dots, which are "
                    "part of the value and are easily lost when copying."
                )
            if response.status_code >= 400:
                raise SudregError(
                    f"Sudski registar token request failed ({response.status_code})."
                )

            payload = response.json()
            self._token = payload["access_token"]
            ttl = int(payload.get("expires_in", 21600))
            self._token_expires_at = time.monotonic() + ttl - 60
            return self._token

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------

    async def get(
        self, path: str, params: dict[str, Any] | None = None
    ) -> tuple[Any, httpx.Headers]:
        """GET one method, returning the parsed body and the response headers.

        Headers matter here: X-Snapshot-Id and X-Timestamp say which daily
        snapshot answered, and a watchlist run pins itself to one snapshot so
        every line of its report describes the same state of the register.
        """
        query = {k: v for k, v in (params or {}).items() if v not in (None, "", [])}
        # 0 = an empty result comes back as an empty body rather than HTTP
        # 400. The default is the opposite, which turns "no such company"
        # into an error.
        query.setdefault("no_data_error", 0)

        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            token = await self._access_token()
            await self._limiter.acquire()
            try:
                response = await self._client.get(
                    path,
                    params=query,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.RequestError as exc:
                last_exc = exc
                await self._backoff(attempt)
                continue

            if response.status_code == 401:
                # Token rejected mid-flight; drop it and take another turn.
                self._token = None
                self._token_expires_at = 0.0
                last_exc = SudregError("token rejected")
                continue

            if response.status_code == 429 or response.status_code >= 500:
                last_exc = SudregError(
                    f"Sudski registar returned {response.status_code} for {path}"
                )
                await self._backoff(attempt, response)
                continue

            if response.status_code >= 400:
                raise SudregError(
                    f"Sudski registar rejected the request ({response.status_code}) "
                    f"for {path}: {response.text[:300]}"
                )

            if not response.content:
                return None, response.headers

            body = response.json()
            # Some failures arrive as HTTP 200 with an error-shaped body.
            error = _error_in(body)
            if error is not None:
                raise SudregError(f"Sudski registar: {error}")
            return body, response.headers

        raise SudregError(
            f"Sudski registar unreachable after {self._max_retries} attempts: {last_exc}"
        )

    async def _backoff(
        self, attempt: int, response: httpx.Response | None = None
    ) -> None:
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                await asyncio.sleep(min(float(retry_after), 30.0))
                return
        await asyncio.sleep(min(2.0**attempt, 16.0) + random.uniform(0, 0.5))


def _error_in(body: Any) -> str | None:
    """Sudreg reports some failures as HTTP 200 with an error object.

    The documented example is a bare object; the same shape is also served
    wrapped in a single-element array, so check both.
    """
    candidate = body[0] if isinstance(body, list) and body else body
    if isinstance(candidate, dict) and "error_code" in candidate:
        return str(candidate.get("error_message") or candidate["error_code"])
    return None
