"""Tests for the Sudski registar monitor.

The offline tests guard the two things that fail quietly: a mistyped OIB
being reported as "not in the register", and the change comparison being
inverted so a monitor says nothing moved.

The live tests need credentials — Sudreg is free but not open — so they are
skipped unless SUDREG_CLIENT_ID and SUDREG_CLIENT_SECRET are set.
"""

from __future__ import annotations

import os

import pytest

from croatia_legal_mcp.sudreg import format as fmt
from croatia_legal_mcp.sudreg.client import SUBJECTS, SudregClient
from croatia_legal_mcp.sudreg.models import (
    IdentifierType,
    Subject,
    WatchEntry,
    normalise_mbs,
    oib_is_valid,
)
from croatia_legal_mcp.sudreg.tools import _fetch_subject, _identifier_for

CREDENTIALS = bool(
    os.environ.get("SUDREG_CLIENT_ID") and os.environ.get("SUDREG_CLIENT_SECRET")
)
needs_credentials = pytest.mark.skipif(
    not CREDENTIALS, reason="set SUDREG_CLIENT_ID and SUDREG_CLIENT_SECRET"
)


# ---------------------------------------------------------------------
# Identifiers
# ---------------------------------------------------------------------


def test_oib_check_digit():
    """Real OIBs pass; a number of the right length does not.

    Without this, a typo returns an empty answer that reads like a fact
    about the company rather than about the input.
    """
    assert oib_is_valid("75399377119")
    assert oib_is_valid("46830600751")
    assert not oib_is_valid("12345678901")
    assert not oib_is_valid("00000000000")
    assert not oib_is_valid("7539937711")  # ten digits


def test_mbs_is_padded_to_nine():
    assert normalise_mbs(80000604) == "080000604"
    assert normalise_mbs("080000604") == "080000604"
    assert normalise_mbs("") == ""


def test_identifier_rejects_a_typo_before_calling_the_api():
    with pytest.raises(ValueError, match="check digit"):
        _identifier_for("12345678901", IdentifierType.OIB)
    with pytest.raises(ValueError, match="11 digits"):
        _identifier_for("080000604", IdentifierType.OIB)
    assert _identifier_for("80000604", IdentifierType.MBS) == "080000604"


# ---------------------------------------------------------------------
# The monitor comparison
# ---------------------------------------------------------------------


def _subject(scn: int) -> Subject:
    return Subject.model_validate(
        {
            "mbs": 80000604,
            "potpuni_mbs": "080000604",
            "oib": 75399377119,
            "status": 1,
            "scn_zadnje_izmjene": scn,
            "vrijeme_zadnje_izmjene": "2026-08-28T09:12:00Z",
            "tvrtka": {"ime": "PRIMJER", "naznaka_imena": "d.o.o."},
        }
    )


def test_change_is_detected_only_when_the_scn_advances():
    entry = WatchEntry(identifier="75399377119", last_seen_scn=100)
    assert fmt._is_changed(entry, _subject(101))
    assert not fmt._is_changed(entry, _subject(100))
    # SCN is monotonic, so a lower value means a stale read, not a change.
    assert not fmt._is_changed(entry, _subject(99))


def test_first_run_reports_a_baseline_not_a_change():
    entry = WatchEntry(identifier="75399377119", last_seen_scn=None)
    assert not fmt._is_changed(entry, _subject(100))

    report = fmt.render_watchlist([(entry, _subject(100), None)], "42", "2026-08-31")
    assert "First check" in report
    assert "0 of 1 watched subjects changed" in report


def test_watchlist_report_hands_back_the_scns_to_store():
    """The server keeps no state, so the report has to carry it."""
    entries = [
        (WatchEntry(identifier="75399377119", last_seen_scn=100), _subject(140), None),
        (
            WatchEntry(identifier="46830600751", last_seen_scn=7),
            None,
            "not in the register under this identifier",
        ),
    ]
    report = fmt.render_watchlist(entries, "42", "2026-08-31T04:00:00Z")

    assert "1 of 2 watched subjects changed" in report
    assert "`100` → `140`" in report
    assert "## SCNs to store" in report
    assert "| 75399377119 | oib | 140 |" in report
    assert "Not checked" in report


def test_subject_reads_the_joined_code_lists():
    subject = Subject.model_validate(
        {
            "mbs": 80000604,
            "status": 0,
            "tvrtka": {"ime": "PRIMJER", "naznaka_imena": "d.o.o."},
            "postupak": {"postupak": {"znacenje": "Stečaj"}, "datum_stecaja": "2026-02-01"},
            "pravni_oblik": {"vrsta_pravnog_oblika": {"znacenje": "d.o.o."}},
            "sjediste": {
                "ulica": "Ilica",
                "kucni_broj": 1,
                "postanski_broj": 10000,
                "naziv_naselja": "Zagreb",
            },
            "temeljni_kapitali": None,
        }
    )
    assert subject.name == "PRIMJER d.o.o."
    assert not subject.is_active
    assert subject.proceeding == "Stečaj (od 2026-02-01)"
    assert subject.seat == "Ilica 1, 10000 Zagreb"
    assert subject.temeljni_kapitali == []


def test_rendered_subject_refuses_to_imply_it_knows_the_directors():
    """The public API publishes no officers. The output must say so."""
    rendered = fmt.render_subject(_subject(100))
    assert "no officers" in rendered
    assert "SCN `100`" in rendered


# ---------------------------------------------------------------------
# Live
# ---------------------------------------------------------------------


@pytest.mark.live
@needs_credentials
async def test_live_token_and_snapshots():
    async with SudregClient() as client:
        body, headers = await client.get("/snapshots")
    assert body
    assert any(row.get("staleness") == 1 for row in body)


@pytest.mark.live
@needs_credentials
async def test_live_name_search_actually_narrows():
    """The e-Oglasna lesson, applied here.

    `tvrtka_naziv` is the only server-side text filter this API offers. If
    it were accepted and ignored — as e-Oglasna's documented `filter` is —
    every name search would return the head of the whole register and look
    entirely plausible.
    """
    async with SudregClient() as client:
        matched, _ = await client.get(
            SUBJECTS, {"tvrtka_naziv": "HRVATSK", "only_active": 1, "limit": 5}
        )
        nonsense, _ = await client.get(
            SUBJECTS, {"tvrtka_naziv": "ZZZQWERTYZZZ", "only_active": 1, "limit": 5}
        )

    assert matched, "expected matches for a common name fragment"
    assert not nonsense, "a nonsense name returned rows — the filter is ignored"


@pytest.mark.live
@needs_credentials
async def test_live_subject_roundtrip_carries_an_scn():
    """Whatever else changes, the monitor needs scn_zadnje_izmjene."""
    async with SudregClient() as client:
        rows, _ = await client.get(
            SUBJECTS, {"tvrtka_naziv": "HRVATSK", "only_active": 1, "limit": 1}
        )
        assert rows
        mbs = normalise_mbs(rows[0]["mbs"])
        subject = await _fetch_subject(client, mbs, IdentifierType.MBS)

    assert subject is not None
    assert subject.scn_zadnje_izmjene is not None
    assert subject.vrijeme_zadnje_izmjene
    assert subject.name != "—"


@pytest.mark.live
@needs_credentials
async def test_live_unknown_oib_is_empty_not_an_error():
    """no_data_error=0 — an absent subject must not read as a failure."""
    async with SudregClient() as client:
        # Valid check digit, no such subject.
        subject = await _fetch_subject(client, "12345678903", IdentifierType.OIB)
    assert subject is None
