"""Pydantic models for e-Oglasna.

Tool inputs are models because FastMCP derives each tool's JSON schema from
the signature — so these models *are* the published contract, not just
validation. Response models are permissive on purpose: the API is a public
service that may add fields, and an unknown field should never break a
lawyer's search.
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class NoticeSource(str, Enum):
    """Which board to search.

    COURTS uses /court-notice, the only endpoint returning court, case number
    and case type. ALL uses /notice, which also spans FINA and notary notices
    but omits those three fields.

    The two bankruptcy values are separate endpoints, not filters — caseType
    is silently ignored as a query parameter. COMPANY_BANKRUPTCIES names only
    legal persons, which also makes it the safe choice when results will be
    shown on a screen.
    """

    COURTS = "courts"
    ALL = "all"
    COMPANY_BANKRUPTCIES = "company_bankruptcies"
    PERSONAL_BANKRUPTCIES = "personal_bankruptcies"


class SortOrder(str, Enum):
    NEWEST_FIRST = "newest_first"
    EXPIRING_FIRST = "expiring_first"


class SearchNotices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(
        default=None,
        description=(
            "Free-text term. The API matches it against case number "
            "(oznaka spisa), notice title, the subject the notice concerns, "
            "and OIB. An OIB is the most precise input available."
        ),
    )
    published_from: date | None = Field(
        default=None, description="Earliest publication date, YYYY-MM-DD."
    )
    published_to: date | None = Field(
        default=None, description="Latest publication date, YYYY-MM-DD."
    )
    source: NoticeSource = Field(
        default=NoticeSource.COURTS,
        description=(
            "'courts' returns court, case number and case type. 'all' also "
            "covers FINA and notary notices but without those fields."
        ),
    )
    page: int = Field(default=0, ge=0, description="Zero-based page number.")
    sort: SortOrder = Field(default=SortOrder.NEWEST_FIRST)

    @field_validator("text")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    def to_query(self) -> dict[str, Any]:
        """Flat query parameters.

        The published OpenAPI document describes `filter` as an object, and
        a JSON-encoded `filter=` parameter is accepted and then **silently
        ignored** — every term returns the entire ~900k-notice corpus,
        newest first, which looks like a plausible result. Spring binds the
        filter from flat parameters instead. Do not "simplify" this back.
        """
        sort = (
            "datePublished,desc"
            if self.sort is SortOrder.NEWEST_FIRST
            else "expirationDate,asc"
        )
        query: dict[str, Any] = {"page": self.page, "sort": sort}
        if self.text:
            query["text"] = self.text
        if self.published_from:
            query["datePublishedFrom"] = self.published_from.isoformat()
        if self.published_to:
            query["datePublishedTo"] = self.published_to.isoformat()
        return query


class GetNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uuid: str = Field(
        description="Notice UUID, taken from a previous search result.",
    )
    source: NoticeSource = Field(default=NoticeSource.COURTS)


class DownloadDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_url: str = Field(
        description=(
            "The downloadUrl of a document, exactly as returned by a notice "
            "lookup. Not a URL assembled by hand."
        )
    )
    filename: str | None = Field(
        default=None,
        description="Optional filename. Defaults to the name e-Oglasna gives.",
    )


class Participant(BaseModel):
    model_config = ConfigDict(extra="allow")

    participantType: str | None = None
    titles: str | None = None
    fullName: str | None = None
    name: str | None = None
    surname: str | None = None
    oib: str | None = None
    address: str | None = None
    debtor: bool | None = None

    @property
    def display_name(self) -> str:
        return self.fullName or " ".join(filter(None, [self.name, self.surname])) or "—"


class NoticeDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    uuid: str | None = None
    fileName: str | None = None
    ordinal: int | None = None
    downloadUrl: str | None = None


class Court(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    courtType: str | None = None
    code: str | None = None


class Notice(BaseModel):
    model_config = ConfigDict(extra="allow")

    uuid: str
    publicUrl: str | None = None
    noticeType: str | None = None
    noticeSourceType: str | None = None
    title: str | None = None
    datePublished: str | None = None
    expirationDate: str | None = None
    noticeDocuments: list[NoticeDocument] = []
    participants: list[Participant] = []
    # Present only on /court-notice.
    court: Court | None = None
    caseNumber: str | None = None
    caseType: str | None = None

    @field_validator("noticeDocuments", "participants", mode="before")
    @classmethod
    def _null_is_empty(cls, v: Any) -> Any:
        """The API sends explicit nulls for these, not just missing keys."""
        return [] if v is None else v


class Page(BaseModel):
    """Spring Data page envelope."""

    model_config = ConfigDict(extra="allow")

    content: list[Notice] = []
    totalElements: int = 0
    totalPages: int = 0
    number: int = 0
    size: int = 0
    last: bool = True

    @field_validator("content", mode="before")
    @classmethod
    def _null_is_empty(cls, v: Any) -> Any:
        return [] if v is None else v
