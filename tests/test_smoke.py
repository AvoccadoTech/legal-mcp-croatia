"""Smoke tests for e-Oglasna.

The offline tests guard the one thing that fails silently: query building.
The live tests need no credentials — e-Oglasna is open — so they are marked
rather than skipped, and CI can select them or not.
"""

from __future__ import annotations

from datetime import date

import pytest

from croatia_legal_mcp.eoglasna.client import (
    ANY_NOTICE,
    COMPANY_BANKRUPTCY,
    COURT_NOTICE,
    PERSONAL_BANKRUPTCY,
    EOglasnaClient,
)
from croatia_legal_mcp.eoglasna.models import NoticeSource, Page, SearchNotices, SortOrder


def test_query_is_flat_not_a_json_filter():
    """The regression that matters.

    A JSON-encoded `filter=` parameter is accepted by the API and then
    ignored, returning the entire corpus for any term. If this test starts
    failing because someone reintroduced `filter`, every search is silently
    wrong.
    """
    q = SearchNotices(
        text="HEP",
        published_from=date(2026, 1, 1),
        published_to=date(2026, 8, 29),
    ).to_query()

    assert "filter" not in q
    assert q["text"] == "HEP"
    assert q["datePublishedFrom"] == "2026-01-01"
    assert q["datePublishedTo"] == "2026-08-29"


def test_blank_text_is_dropped():
    assert "text" not in SearchNotices(text="   ").to_query()


def test_sort_orders():
    assert SearchNotices().to_query()["sort"] == "datePublished,desc"
    assert (
        SearchNotices(sort=SortOrder.EXPIRING_FIRST).to_query()["sort"]
        == "expirationDate,asc"
    )


def test_sources_map_to_distinct_endpoints():
    """Only /court-notice returns court, caseNumber and caseType, and the
    bankruptcy views are endpoints rather than filters — caseType is another
    parameter the API accepts and ignores."""
    from croatia_legal_mcp.eoglasna.tools import _endpoint

    assert _endpoint(NoticeSource.COURTS) == COURT_NOTICE
    assert _endpoint(NoticeSource.ALL) == ANY_NOTICE
    assert _endpoint(NoticeSource.COMPANY_BANKRUPTCIES) == COMPANY_BANKRUPTCY
    assert _endpoint(NoticeSource.PERSONAL_BANKRUPTCIES) == PERSONAL_BANKRUPTCY
    assert len({_endpoint(s) for s in NoticeSource}) == len(NoticeSource)


@pytest.mark.live
async def test_live_company_bankruptcies_have_only_corporate_debtors():
    """What this view actually guarantees — corrected 2026-08-31.

    Every *debtor* here is a legal person; the view is filtered on
    LEGAL_PERSON_BANKRUPTCY and that part holds. But other participants are
    not filtered, and a natural person does appear: on a sample of 12 pages
    the debtors were 100% corporate while one participant was a
    `Zakonski zastupnik` — the bankrupt company's legal representative,
    named, with an OIB.

    The earlier assertion here (`kinds == {"LEGAL_PERSON"}`) passed for
    months and then failed, because page 0 of a live board is whatever was
    published in the last few minutes. It was asserting a coincidence.
    """
    async with EOglasnaClient() as client:
        page = Page.model_validate(
            await client.get_json(
                COMPANY_BANKRUPTCY,
                SearchNotices(source=NoticeSource.COMPANY_BANKRUPTCIES).to_query(),
            )
        )
    assert page.content
    case_types = {n.caseType for n in page.content if n.caseType}
    assert case_types <= {"LEGAL_PERSON_BANKRUPTCY"}, f"unexpected: {case_types}"

    debtor_kinds = {
        p.participantType
        for n in page.content
        for p in n.participants
        if p.debtor and p.participantType
    }
    assert debtor_kinds <= {"LEGAL_PERSON", "NON_LEGAL_ENTITY"}, (
        f"a natural person appears as debtor in the corporate view: {debtor_kinds}"
    )


@pytest.mark.live
async def test_live_courts():
    async with EOglasnaClient() as client:
        courts = await client.get_json("/api/v1/court/all")
    assert len(courts) > 20
    assert all("name" in c and "code" in c for c in courts)


@pytest.mark.live
async def test_live_search_narrows():
    """A term must reduce the result count. If it doesn't, the filter broke."""
    async with EOglasnaClient() as client:
        everything = Page.model_validate(
            await client.get_json(COURT_NOTICE, {"page": 0})
        )
        narrowed = Page.model_validate(
            await client.get_json(COURT_NOTICE, SearchNotices(text="HEP").to_query())
        )
        nonsense = Page.model_validate(
            await client.get_json(
                COURT_NOTICE, SearchNotices(text="zzzqwertyzzz").to_query()
            )
        )

    assert narrowed.totalElements < everything.totalElements
    assert nonsense.totalElements == 0


@pytest.mark.live
async def test_live_notice_roundtrip():
    async with EOglasnaClient() as client:
        page = Page.model_validate(
            await client.get_json(COURT_NOTICE, SearchNotices().to_query())
        )
        assert page.content
        first = page.content[0]
        full = await client.get_json(f"{COURT_NOTICE}/{first.uuid}")

    assert full["uuid"] == first.uuid
