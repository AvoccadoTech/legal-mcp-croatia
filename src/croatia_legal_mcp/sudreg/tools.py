"""MCP tools over the Sudski registar (Croatian company register).

The monitor is the point of this module, and its design is one decision:
**the watchlist lives on the firm's side, not here.** Which companies a law
firm watches is its client list. So `sudreg_check_watchlist` is a pure
function — you pass the identifiers and the SCNs you last saw, it tells you
what moved, and it hands the new SCNs back for you to store. This server
keeps no list, no ledger and no log.
"""

from __future__ import annotations

import asyncio
import logging

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import format as fmt
from .client import (
    SNAPSHOTS,
    SUBJECT_DETAIL,
    SUBJECTS,
    SudregClient,
    SudregError,
)
from .models import (
    IdentifierType,
    Snapshot,
    Subject,
    SubjectSummary,
    WatchEntry,
    normalise_mbs,
    oib_is_valid,
)

logger = logging.getLogger(__name__)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)

# A watchlist run is one API call per entry. The cap keeps a careless call
# from turning into a thousand requests against a public service.
MAX_WATCHLIST = 100
MAX_CANDIDATES = 25
# Name search resolves each candidate's name with a second call, so it is
# deliberately more concurrent than it is large.
_CONCURRENCY = 4

_client: SudregClient | None = None


def _get_client() -> SudregClient:
    global _client
    if _client is None:
        _client = SudregClient()
    return _client


def _identifier_for(value: str, kind: IdentifierType) -> str:
    """Normalise, and reject a typo before it becomes 'no such company'."""
    if kind is IdentifierType.MBS:
        mbs = normalise_mbs(value)
        if not mbs:
            raise ValueError(f"{value!r} is not an MBS — it contains no digits.")
        return mbs
    digits = "".join(c for c in str(value) if c.isdigit())
    if len(digits) != 11:
        raise ValueError(
            f"{value!r} is not an OIB. An OIB is exactly 11 digits. If this "
            "is a court register number, set identifier_type to 'mbs'."
        )
    if not oib_is_valid(digits):
        raise ValueError(
            f"{digits} fails the OIB check digit, so it is mistyped rather "
            "than unknown. Check the number before treating it as absent "
            "from the register."
        )
    return digits


def _rows(body: object) -> list[dict]:
    """Normalise a table response to a list of rows.

    The methods here are documented as bare JSON arrays and that is what
    they send. ORDS also has a habit of wrapping collections in `items`, so
    accept that shape rather than iterating a dictionary's keys if a future
    release starts doing it.
    """
    if body is None:
        return []
    if isinstance(body, dict):
        body = body.get("items") or []
    if not isinstance(body, list):
        return []
    return [row for row in body if isinstance(row, dict)]


async def _fetch_subject(
    client: SudregClient,
    identifier: str,
    kind: IdentifierType,
    snapshot_id: int | None = None,
) -> Subject | None:
    body, _ = await client.get(
        SUBJECT_DETAIL,
        {
            "tip_identifikatora": kind.value,
            "identifikator": identifier,
            "expand_relations": "true",
            "snapshot_id": snapshot_id,
        },
    )
    if not body:
        return None
    if isinstance(body, list):
        body = body[0] if body else None
    if not isinstance(body, dict) or not body:
        return None
    return Subject.model_validate(body)


async def _latest_snapshot(client: SudregClient) -> tuple[int | None, str | None]:
    """Pin a run to one snapshot so every line of it describes one state."""
    try:
        body, _ = await client.get(SNAPSHOTS)
    except SudregError:
        return None, None
    rows = [Snapshot.model_validate(r) for r in _rows(body)]
    latest = min(
        (s for s in rows if s.id is not None),
        key=lambda s: s.staleness if s.staleness is not None else 99,
        default=None,
    )
    return (latest.id, latest.timestamp) if latest else (None, None)


# ----------------------------------------------------------------------
# Tools
# ----------------------------------------------------------------------


async def get_subject(
    identifier: str,
    identifier_type: IdentifierType = IdentifierType.OIB,
    include_history: bool = False,
) -> str:
    normalised = _identifier_for(identifier, identifier_type)
    subject = await _fetch_subject(_get_client(), normalised, identifier_type)
    if subject is None:
        return (
            f"No subject in the Sudski registar for {identifier_type.value.upper()} "
            f"{normalised}.\n\nThe register covers entities entered in the court "
            "register — companies, branches, institutions. Sole traders (obrt) "
            "are in the Obrtni registar, which is a different register, and "
            "associations are in the Registar udruga."
        )
    return fmt.render_subject(subject, history=include_history)


def _name_pattern(name: str) -> str:
    """Turn a name fragment into what `tvrtka_naziv` actually wants.

    Verified against the live API on 2026-08-31: `tvrtka_naziv` is a SQL
    LIKE pattern with **no implicit wildcards**. `KOESTLIN` returns nothing;
    `%KOESTLIN%` returns the company. Matching is case-insensitive, so only
    the wildcards need adding.

    This is the same class of trap as the e-Oglasna filter, failing the
    other way: instead of returning everything it returns nothing, and
    "no such company" about a company that exists is the worse answer of
    the two. A term that already contains % is passed through, so a caller
    who knows what it is doing can anchor a search.
    """
    return name if "%" in name else f"%{name}%"


async def find_subject(
    name: str,
    only_active: bool = True,
    limit: int = 10,
) -> str:
    name = name.strip()
    if not name:
        raise ValueError("Give a name fragment to search for.")
    limit = max(1, min(limit, MAX_CANDIDATES))

    client = _get_client()
    body, _ = await client.get(
        SUBJECTS,
        {
            "tvrtka_naziv": _name_pattern(name),
            "only_active": 1 if only_active else 0,
            "limit": limit + 1,
        },
    )
    rows = [SubjectSummary.model_validate(r) for r in _rows(body)]
    truncated = len(rows) > limit
    rows = rows[:limit]

    # /subjekti carries identifiers but not the name — names are a separate
    # table with no per-subject filter — so each candidate is resolved.
    semaphore = asyncio.Semaphore(_CONCURRENCY)

    async def resolve(summary: SubjectSummary) -> dict:
        if summary.mbs is None:
            return {"summary": summary, "subject": None}
        async with semaphore:
            try:
                subject = await _fetch_subject(
                    client, normalise_mbs(summary.mbs), IdentifierType.MBS
                )
            except SudregError as exc:
                logger.debug("could not resolve MBS %s: %s", summary.mbs, exc)
                subject = None
        return {"summary": summary, "subject": subject}

    resolved = await asyncio.gather(*(resolve(row) for row in rows))
    return fmt.render_candidates(list(resolved), name, truncated)


async def check_watchlist(entries: list[WatchEntry]) -> str:
    if not entries:
        raise ValueError("Pass at least one watchlist entry.")
    if len(entries) > MAX_WATCHLIST:
        raise ValueError(
            f"{len(entries)} entries is more than this tool checks in one "
            f"call (limit {MAX_WATCHLIST}). Split the watchlist."
        )

    client = _get_client()
    snapshot_id, snapshot_time = await _latest_snapshot(client)
    semaphore = asyncio.Semaphore(_CONCURRENCY)

    async def check(entry: WatchEntry) -> tuple[WatchEntry, Subject | None, str | None]:
        try:
            normalised = _identifier_for(entry.identifier, entry.identifier_type)
        except ValueError as exc:
            return entry, None, str(exc)
        async with semaphore:
            try:
                subject = await _fetch_subject(
                    client, normalised, entry.identifier_type, snapshot_id
                )
            except SudregError as exc:
                return entry, None, str(exc)
        if subject is None:
            return entry, None, "not in the register under this identifier"
        return entry, subject, None

    results = await asyncio.gather(*(check(entry) for entry in entries))
    return fmt.render_watchlist(
        list(results), str(snapshot_id) if snapshot_id else None, snapshot_time
    )


async def list_snapshots() -> str:
    body, _ = await _get_client().get(SNAPSHOTS)
    rows = [Snapshot.model_validate(r) for r in _rows(body)]
    if not rows:
        return "The register reported no available snapshots."
    return fmt.render_snapshots(rows)


def register(mcp: FastMCP) -> None:
    mcp.add_tool(
        get_subject,
        name="sudreg_get_subject",
        annotations=READ_ONLY,
        description=(
            "Look up one company in the Croatian company register (Sudski "
            "registar) by OIB or MBS. Returns the registered name, legal "
            "form, seat, registry court, share capital, whether it is active "
            "or struck off, whether a bankruptcy or liquidation is running, "
            "which annual accounts were filed, and the SCN of its last "
            "change.\n\n"
            "The public register API publishes no directors, board members "
            "or beneficial owners. Do not answer questions about who may "
            "sign for a company from this tool."
        ),
    )
    mcp.add_tool(
        find_subject,
        name="sudreg_find_subject",
        annotations=READ_ONLY,
        description=(
            "Find companies in the Croatian company register by registered "
            "name, returning each candidate's MBS and OIB so it can be "
            "looked up or watched. Matches the registered name (tvrtka), not "
            "a trading name or brand. When an OIB is known, "
            "sudreg_get_subject is exact and cheaper."
        ),
    )
    mcp.add_tool(
        check_watchlist,
        name="sudreg_check_watchlist",
        annotations=READ_ONLY,
        description=(
            "Check a list of watched companies against the Croatian company "
            "register and report which ones changed since they were last "
            "checked.\n\n"
            "Pass each entry with the SCN recorded on the previous run "
            "(last_seen_scn). The answer says which subjects moved, what "
            "their state is now — struck off, in bankruptcy, in liquidation "
            "— and returns the new SCNs to store. On the first run, omit "
            "last_seen_scn and store the baseline it reports.\n\n"
            "This server holds no watchlist. The list and the SCNs stay with "
            "the caller, because which companies a firm watches is its "
            "client list.\n\n"
            "The register reports *that* a subject changed, not which field. "
            "Use sudreg_get_subject to see the current record."
        ),
    )
    mcp.add_tool(
        list_snapshots,
        name="sudreg_list_snapshots",
        annotations=READ_ONLY,
        description=(
            "List the daily snapshots of the Croatian company register that "
            "the open-data service currently serves, with the time each was "
            "taken. Useful for saying how fresh an answer is."
        ),
    )
