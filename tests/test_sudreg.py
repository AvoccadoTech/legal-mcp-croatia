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
from croatia_legal_mcp.sudreg.tools import (
    _fetch_subject,
    _identifier_for,
    _name_pattern,
)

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


def test_name_needs_wildcards_added():
    """tvrtka_naziv is a LIKE pattern with no implicit wildcards."""
    assert _name_pattern("KOESTLIN") == "%KOESTLIN%"
    assert _name_pattern("%KOESTLIN") == "%KOESTLIN"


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
            "tvrtka": {
                "ime": "PRIMJER društvo s ograničenom odgovornošću",
                "naznaka_imena": "PRIMJER",
            },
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
    """Shapes taken from a live record, not from the OpenAPI examples."""
    subject = Subject.model_validate(
        {
            "mbs": 80000604,
            "status": 0,
            "tvrtka": {
                "ime": "PRIMJER društvo s ograničenom odgovornošću",
                "naznaka_imena": "PRIMJER",
            },
            "skracena_tvrtka": {"ime": "PRIMJER d.o.o."},
            "postupak": {
                "postupak": {"znacenje": "Stečaj"},
                "datum_stecaja": "2026-02-01T00:00:00",
            },
            "pravni_oblik": {
                "vrsta_pravnog_oblika": {
                    "sifra": 5,
                    "naziv": "društvo s ograničenom odgovornošću",
                    "kratica": "d.o.o.",
                }
            },
            "sjediste": {
                "ulica": "Ilica",
                "kucni_broj": 1,
                "kucni_podbroj": "a",
                "postanski_broj": 10000,
                "naziv_naselja": "Zagreb",
            },
            "email_adrese": [{"email_adresa_rbr": 1, "adresa": "ured@primjer.hr"}],
            "temeljni_kapitali": None,
        }
    )
    # naznaka_imena is the designation, not a suffix — appending it would
    # produce a name the register never issued.
    assert subject.name == "PRIMJER društvo s ograničenom odgovornošću"
    assert subject.designation == "PRIMJER"
    assert subject.short_name == "PRIMJER d.o.o."
    assert not subject.is_active
    assert subject.proceeding == "Stečaj (od 2026-02-01)"
    assert subject.legal_form == "društvo s ograničenom odgovornošću (d.o.o.)"
    # kucni_podbroj is the letter in "Ilica 1a", not a separate word.
    assert subject.seat == "Ilica 1a, 10000 Zagreb"
    assert subject.emails == ["ured@primjer.hr"]
    assert subject.temeljni_kapitali == []


def test_no_proceeding_is_not_rendered_as_a_proceeding():
    """Code 1 reads "Bez postupka" and is on every healthy company."""
    subject = Subject.model_validate(
        {"mbs": 1, "status": 1, "postupak": {"postupak": {"znacenje": "Bez postupka"}}}
    )
    assert subject.proceeding is None
    assert "proceeding" not in fmt.render_subject(subject)


def test_a_company_in_bankruptcy_is_not_described_as_active():
    """status=1 means entered in the register, not trading and not solvent.

    A company in stečaj keeps status 1 for years. Rendering that as
    "active" beside "proceeding: Stečaj" is the wrong read to hand a
    lawyer, so the label says what the field means.
    """
    subject = Subject.model_validate(
        {
            "mbs": 10001874,
            "status": 1,
            "tvrtka": {"ime": "DOMUS d.o.o. u stečaju"},
            "postupak": {
                "postupak": {"znacenje": "Stečaj"},
                "datum_stecaja": "2022-06-03T00:00:00",
            },
        }
    )
    rendered = fmt.render_subject(subject)
    assert "register status: registered" in rendered
    assert "active" not in rendered
    assert "**proceeding: Stečaj (od 2022-06-03)**" in rendered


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
async def test_live_name_search_needs_explicit_wildcards():
    """The regression that would make this tool lie by omission.

    `tvrtka_naziv` is a SQL LIKE pattern with no implicit wildcards, so a
    bare term matches nothing at all. The failure is silent and reads as a
    fact about the world: "no such company" about a company that exists.
    Verified live 2026-08-31 — matching is case-insensitive, so wildcards
    are the whole fix.
    """
    async with SudregClient() as client:
        bare, _ = await client.get(
            SUBJECTS, {"tvrtka_naziv": "KOESTLIN", "only_active": 1, "limit": 5}
        )
        wrapped, _ = await client.get(
            SUBJECTS,
            {"tvrtka_naziv": _name_pattern("KOESTLIN"), "only_active": 1, "limit": 5},
        )
        lowercase, _ = await client.get(
            SUBJECTS,
            {"tvrtka_naziv": _name_pattern("koestlin"), "only_active": 1, "limit": 5},
        )
        nonsense, _ = await client.get(
            SUBJECTS,
            {
                "tvrtka_naziv": _name_pattern("ZZZQWERTYZZZ"),
                "only_active": 1,
                "limit": 5,
            },
        )

    assert not bare, "a bare term matched — the wildcard rule changed, simplify"
    assert wrapped, "the wrapped pattern matched nothing"
    assert lowercase, "matching became case-sensitive"
    assert not nonsense, "a nonsense name returned rows — the filter is ignored"


@pytest.mark.live
@needs_credentials
async def test_live_subject_roundtrip_carries_an_scn():
    """Whatever else changes, the monitor needs scn_zadnje_izmjene."""
    async with SudregClient() as client:
        rows, _ = await client.get(
            SUBJECTS,
            {"tvrtka_naziv": _name_pattern("KOESTLIN"), "only_active": 1, "limit": 1},
        )
        assert rows
        mbs = normalise_mbs(rows[0]["mbs"])
        subject = await _fetch_subject(client, mbs, IdentifierType.MBS)

    assert subject is not None
    assert subject.scn_zadnje_izmjene is not None
    assert subject.vrijeme_zadnje_izmjene
    assert subject.name != "—"
    # naznaka_imena repeats part of the name and must not be appended to it.
    assert subject.name == "KOESTLIN dioničko društvo,tvornica keksa i vafla"
    assert subject.designation == "KOESTLIN"
    assert subject.short_name == "KOESTLIN d.d."
    # Code 1 is "Bez postupka" and must not render as a live proceeding.
    assert subject.proceeding is None


@pytest.mark.live
@needs_credentials
async def test_live_unknown_oib_is_empty_not_an_error():
    """no_data_error=0 — an absent subject must not read as a failure."""
    async with SudregClient() as client:
        # Valid check digit, no such subject.
        subject = await _fetch_subject(client, "12345678903", IdentifierType.OIB)
    assert subject is None
