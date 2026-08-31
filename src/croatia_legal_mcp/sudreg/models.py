"""Pydantic models for the Sudski registar public API.

Tool inputs are models because FastMCP derives each tool's JSON schema from
the signature — so these models *are* the published contract. Response
models are permissive: the register adds columns, and an unknown field
should never break a lawyer's lookup.

Field names stay Croatian. They are the register's own column names, they
appear in the OpenAPI document a reader may check us against, and
translating them would invent a second vocabulary for the same thing.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class IdentifierType(str, Enum):
    """How to address a subject.

    OIB is the 11-digit tax identifier everyone quotes. MBS is the court
    register number, and the one GLEIF and the register itself treat as the
    primary key. A subject always has an MBS; very old deleted subjects may
    have no OIB at all, because OIB was introduced after the register.
    """

    OIB = "oib"
    MBS = "mbs"


def normalise_mbs(mbs: str | int) -> str:
    """Zero-pad an MBS to its canonical 9-digit form (`potpuni_mbs`)."""
    digits = "".join(c for c in str(mbs) if c.isdigit())
    return digits.zfill(9) if digits else ""


def oib_is_valid(oib: str | int) -> bool:
    """ISO 7064 MOD 11,10 — the check digit built into every Croatian OIB.

    Checked locally so a mistyped OIB is caught as a typo instead of coming
    back as "no such company", which reads like a fact about the world.
    """
    digits = "".join(c for c in str(oib) if c.isdigit())
    if len(digits) != 11:
        return False
    remainder = 10
    for digit in digits[:10]:
        remainder = (remainder + int(digit)) % 10 or 10
        remainder = (remainder * 2) % 11
    check = (11 - remainder) % 10
    return check == int(digits[10])


class WatchEntry(BaseModel):
    """One line of the firm's watchlist.

    `last_seen_scn` is what makes this a monitor rather than a lookup, and
    the caller owns it. Nothing about who is being watched is stored here —
    which companies a firm watches is its client list.
    """

    model_config = ConfigDict(extra="forbid")

    identifier: str = Field(
        description="OIB (11 digits) or MBS (court register number)."
    )
    identifier_type: IdentifierType = Field(
        default=IdentifierType.OIB,
        description="Which identifier was given, 'oib' or 'mbs'.",
    )
    last_seen_scn: int | None = Field(
        default=None,
        description=(
            "The scn_zadnje_izmjene recorded the last time this subject was "
            "checked. Omit on the first run — the answer then reports the "
            "current SCN as the baseline to store."
        ),
    )
    label: str | None = Field(
        default=None,
        description=(
            "Optional name for this entry, used only to make the report "
            "readable. Never sent to the register."
        ),
    )


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: int | None = None
    timestamp: str | None = None
    available_until: str | None = None
    staleness: int | None = None
    description: str | None = None


class SubjectSummary(BaseModel):
    """A row of /subjekti.

    Note what is *not* here: the company name. Names live in a separate
    table (/tvrtke), so a name search returns identifiers and the name has
    to be resolved per subject.
    """

    model_config = ConfigDict(extra="allow")

    mbs: int | None = None
    status: int | None = None
    oib: int | None = None
    mb: int | None = None
    postupak: int | None = None
    datum_osnivanja: str | None = None
    datum_brisanja: str | None = None
    tvrtka_kod_brisanja: str | None = None


class Change(BaseModel):
    """One entry of a subject's change history (`promjene`)."""

    model_config = ConfigDict(extra="allow")

    id: int | None = None
    vrijeme: str | None = None
    scn: int | None = None


class Subject(BaseModel):
    """A /detalji_subjekta record, read with expand_relations=true.

    The nested objects arrive as dictionaries and are read through helpers
    rather than fully typed: they are code-list joins whose shape depends on
    expand_relations, and pinning all of them down would add a hundred lines
    of model for output we render as prose anyway.
    """

    model_config = ConfigDict(extra="allow")

    mbs: int | None = None
    potpuni_mbs: str | None = None
    oib: int | None = None
    potpuni_oib: str | None = None
    mb: int | None = None
    status: int | None = None
    datum_osnivanja: str | None = None
    datum_brisanja: str | None = None
    tvrtka_kod_brisanja: str | None = None
    vrijeme_zadnje_izmjene: str | None = None
    scn_zadnje_izmjene: int | None = None
    stecajna_masa: int | None = None
    likvidacijska_masa: int | None = None
    ino_podruznica: int | None = None

    tvrtka: dict[str, Any] | None = None
    skracena_tvrtka: dict[str, Any] | None = None
    sjediste: dict[str, Any] | None = None
    pravni_oblik: dict[str, Any] | None = None
    postupak: dict[str, Any] | None = None
    pretezita_djelatnost: dict[str, Any] | None = None
    sud_nadlezan: dict[str, Any] | None = None
    sud_sluzba: dict[str, Any] | None = None
    email_adrese: Any = None
    temeljni_kapitali: list[dict[str, Any]] = []
    statusni_postupci: list[dict[str, Any]] = []
    predmeti_poslovanja: Any = None
    podruznice: list[dict[str, Any]] = []
    gfi: list[dict[str, Any]] = []
    promjene: list[Change] = []

    @field_validator(
        "temeljni_kapitali",
        "statusni_postupci",
        "podruznice",
        "gfi",
        "promjene",
        mode="before",
    )
    @classmethod
    def _null_is_empty(cls, v: Any) -> Any:
        """Nulls and bare objects both appear where a list is documented."""
        if v is None:
            return []
        if isinstance(v, dict):
            return [v]
        return v

    # -- reading the joined code lists -------------------------------------

    @property
    def name(self) -> str:
        """The full registered name.

        Only `ime`. `naznaka_imena` is *not* a suffix to append — it is the
        distinguishing designation, and it repeats part of the name: for
        MBS 010000162 the pair is
        ("KOESTLIN dioničko društvo,tvornica keksa i vafla", "KOESTLIN").
        Joining them produces a name no register ever issued.
        """
        if not self.tvrtka:
            return self.tvrtka_kod_brisanja or "—"
        return self.tvrtka.get("ime") or self.tvrtka_kod_brisanja or "—"

    @property
    def designation(self) -> str | None:
        """`naznaka_imena` — the distinguishing part of the name."""
        return (self.tvrtka or {}).get("naznaka_imena") or None

    @property
    def short_name(self) -> str | None:
        """The registered short name (skraćena tvrtka), e.g. KOESTLIN d.d."""
        if not self.skracena_tvrtka:
            return None
        return self.skracena_tvrtka.get("ime") or None

    @property
    def is_active(self) -> bool:
        return self.status == 1

    @property
    def proceeding(self) -> str | None:
        """Bankruptcy, liquidation or pre-bankruptcy, if one is running.

        `postupak` is always present and code 1 reads "Bez postupka" — no
        proceeding. Returning that string as if it were one would put a
        bold alarm on every healthy company, so it maps to None.

        The live code list (/vrste_postupaka) is: 1 Bez postupka, 2 Stečaj,
        3 Likvidacija, 4 Pokrenuta predstečajna nagodba, 5 Odobrena
        predstečajna nagodba, 6 Otvoren predstečaj, 7 Potvrđen predstečajni
        sporazum.
        """
        if not self.postupak:
            return None
        kind = self.postupak.get("postupak")
        if isinstance(kind, dict):
            kind = kind.get("znacenje") or kind.get("naziv")
        if not kind or str(kind).strip().lower() == "bez postupka":
            return None
        date = (self.postupak.get("datum_stecaja") or "")[:10]
        return f"{kind} (od {date})" if date else str(kind)

    @property
    def legal_form(self) -> str | None:
        if not self.pravni_oblik:
            return None
        vrsta = self.pravni_oblik.get("vrsta_pravnog_oblika")
        if not isinstance(vrsta, dict):
            return str(vrsta) if vrsta else None
        # The live shape is {sifra, naziv, kratica}; `znacenje` is what the
        # other code lists use, so accept either.
        naziv = vrsta.get("naziv") or vrsta.get("znacenje")
        kratica = vrsta.get("kratica")
        if naziv and kratica and kratica not in naziv:
            return f"{naziv} ({kratica})"
        return naziv or kratica

    @property
    def emails(self) -> list[str]:
        rows = self.email_adrese
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return []
        return [r["adresa"] for r in rows if isinstance(r, dict) and r.get("adresa")]

    @property
    def seat(self) -> str | None:
        s = self.sjediste
        if not s:
            return None
        # kucni_podbroj is the letter in "Slavonska cesta 2a" — it joins the
        # house number without a space.
        number = f"{s.get('kucni_broj') or ''}{s.get('kucni_podbroj') or ''}".strip()
        street = " ".join(part for part in (s.get("ulica"), number) if part)
        place = " ".join(
            str(part)
            for part in (s.get("postanski_broj"), s.get("naziv_naselja"))
            if part
        )
        return ", ".join(part for part in (street, place) if part) or None

    @property
    def court(self) -> str | None:
        for candidate in (self.sud_sluzba, self.sud_nadlezan):
            if candidate and candidate.get("naziv"):
                return candidate["naziv"]
        return None

    def fingerprint(self) -> int | None:
        """The value a caller stores to detect the next change."""
        return self.scn_zadnje_izmjene
