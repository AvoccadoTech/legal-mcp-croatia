"""Rendering register results for an agent to read.

The monitor's output has a job beyond being readable: it has to hand back
the SCNs the caller must store, because this server keeps none. So every
watchlist report ends with the line the caller writes to its own file.
"""

from __future__ import annotations

from .models import Subject, WatchEntry

NOT_A_LAWYER = (
    "The register records what was filed. It does not say whether a filing "
    "was correct, nor what any of it means for a matter."
)

NO_PERSONS = (
    "The public register API publishes no officers, board members or "
    "beneficial owners — that data was withdrawn from the open service. "
    "Representation has to be read from a court extract (izvadak) or the "
    "Registar stvarnih vlasnika."
)


def _identity(subject: Subject) -> list[str]:
    lines = []
    ids = []
    if subject.potpuni_mbs or subject.mbs:
        ids.append(f"MBS {subject.potpuni_mbs or subject.mbs}")
    if subject.potpuni_oib or subject.oib:
        ids.append(f"OIB {subject.potpuni_oib or subject.oib}")
    if subject.mb:
        ids.append(f"MB {subject.mb}")
    if ids:
        lines.append(f"- {' · '.join(ids)}")
    if subject.legal_form:
        lines.append(f"- legal form: {subject.legal_form}")
    lines.append(
        f"- status: {'active' if subject.is_active else 'inactive / struck off'}"
    )
    if subject.proceeding:
        lines.append(f"- **proceeding: {subject.proceeding}**")
    if subject.stecajna_masa:
        lines.append("- this subject is a bankruptcy estate (stečajna masa)")
    if subject.likvidacijska_masa:
        lines.append("- this subject is a liquidation estate (likvidacijska masa)")
    if subject.seat:
        lines.append(f"- seat: {subject.seat}")
    if subject.court:
        lines.append(f"- registry court: {subject.court}")
    if subject.datum_osnivanja:
        lines.append(f"- founded: {subject.datum_osnivanja}")
    if subject.datum_brisanja:
        lines.append(f"- struck off: {subject.datum_brisanja}")
    return lines


def render_subject(subject: Subject, *, history: bool = False) -> str:
    lines = [f"# {subject.name}", ""]
    if subject.short_name:
        lines.append(f"*{subject.short_name}*")
        lines.append("")
    lines += _identity(subject)

    if subject.temeljni_kapitali:
        lines += ["", "## Share capital", ""]
        for capital in subject.temeljni_kapitali:
            amount = capital.get("iznos")
            currency = capital.get("valuta")
            if isinstance(currency, dict):
                currency = currency.get("valuta") or currency.get("znacenje")
            lines.append(f"- {amount:,} {currency or ''}".rstrip())

    if subject.statusni_postupci:
        lines += ["", "## Status proceedings (mergers, divisions, transformations)", ""]
        for proceeding in subject.statusni_postupci:
            kind = proceeding.get("vrsta_statusnog_postupka")
            if isinstance(kind, dict):
                kind = kind.get("znacenje") or kind.get("naziv")
            bits = [str(kind or "—")]
            if proceeding.get("datum_rjesenja"):
                bits.append(f"decision {proceeding['datum_rjesenja']}")
            if proceeding.get("poslovni_broj_rjesenja"):
                bits.append(proceeding["poslovni_broj_rjesenja"])
            lines.append(f"- {' · '.join(bits)}")

    if subject.gfi:
        lines += ["", "## Annual accounts filed", ""]
        for filing in sorted(
            subject.gfi, key=lambda f: f.get("godina_izvjestaja") or 0, reverse=True
        )[:6]:
            kind = filing.get("vrsta_dokumenta")
            if isinstance(kind, dict):
                kind = kind.get("znacenje") or kind.get("naziv")
            lines.append(
                f"- {filing.get('godina_izvjestaja', '—')}: {kind or 'filing'}"
                f" (delivered {filing.get('datum_dostave', '—')})"
            )
        lines.append("")
        lines.append(
            "The register records *that* accounts were filed, not the figures. "
            "Those are in the Fina RGFI."
        )

    if subject.podruznice:
        lines += ["", f"## Branches ({len(subject.podruznice)})", ""]

    lines += ["", "## Last change", ""]
    lines.append(
        f"- {subject.vrijeme_zadnje_izmjene or '—'} · SCN "
        f"`{subject.scn_zadnje_izmjene}`"
    )
    lines.append(
        "- store that SCN to detect the next change with "
        "`sudreg_check_watchlist`"
    )

    if history and subject.promjene:
        lines += ["", "## Change history", ""]
        for change in sorted(
            subject.promjene, key=lambda c: c.scn or 0, reverse=True
        )[:20]:
            lines.append(f"- {change.vrijeme or '—'} · SCN `{change.scn}`")

    lines += ["", NO_PERSONS, "", NOT_A_LAWYER]
    return "\n".join(lines)


def render_candidates(rows: list[dict], name: str, truncated: bool) -> str:
    """A name search returns identifiers; names are resolved separately."""
    if not rows:
        return (
            f'No subject matches "{name}".\n\n'
            "The register matches on the registered name, not a trading name "
            "or a brand. Try a distinctive fragment of the full name, or "
            "search by OIB instead."
        )
    lines = [
        f'**{len(rows)} subject(s)** whose registered name matches "{name}".',
        "",
    ]
    for row in rows:
        subject: Subject | None = row.get("subject")
        summary = row["summary"]
        title = subject.name if subject else "(name not resolved)"
        lines.append(f"### {title}")
        bits = [f"MBS {summary.mbs}"]
        if summary.oib:
            bits.append(f"OIB {summary.oib}")
        bits.append("active" if summary.status == 1 else "inactive")
        lines.append(" · ".join(bits))
        if subject and subject.proceeding:
            lines.append(f"**proceeding: {subject.proceeding}**")
        if subject and subject.seat:
            lines.append(subject.seat)
        if subject and subject.scn_zadnje_izmjene:
            lines.append(f"SCN `{subject.scn_zadnje_izmjene}`")
        lines.append("")
    if truncated:
        lines.append(
            "More subjects matched than were resolved. Narrow the name or "
            "raise `limit`."
        )
    return "\n".join(lines)


def render_watchlist(
    results: list[tuple[WatchEntry, Subject | None, str | None]],
    snapshot_id: str | None,
    snapshot_time: str | None,
) -> str:
    """The monitor report.

    Ordered so the answer to "is there anything I need to look at" is the
    first thing on the screen.
    """
    changed = [r for r in results if r[1] and _is_changed(r[0], r[1])]
    baselined = [r for r in results if r[1] and r[0].last_seen_scn is None]
    unchanged = [
        r
        for r in results
        if r[1] and r[0].last_seen_scn is not None and not _is_changed(r[0], r[1])
    ]
    failed = [r for r in results if r[2]]

    header = f"**{len(changed)} of {len(results)} watched subjects changed.**"
    if snapshot_id:
        header += (
            f"\n\nRegister snapshot `{snapshot_id}`"
            f"{f' taken {snapshot_time}' if snapshot_time else ''}. "
            "The register is copied for open data once each working day, so "
            "a change filed today may not appear until tomorrow."
        )
    lines = [header, ""]

    if changed:
        lines += ["## Changed", ""]
        for entry, subject, _ in changed:
            assert subject is not None
            lines.append(f"### {entry.label or subject.name}")
            lines.append(
                f"MBS {subject.potpuni_mbs or subject.mbs}"
                f"{f' · OIB {subject.potpuni_oib or subject.oib}' if subject.oib else ''}"
            )
            lines.append(
                f"changed {subject.vrijeme_zadnje_izmjene or '—'} · SCN "
                f"`{entry.last_seen_scn}` → `{subject.scn_zadnje_izmjene}`"
            )
            state = ["active" if subject.is_active else "**inactive / struck off**"]
            if subject.proceeding:
                state.append(f"**{subject.proceeding}**")
            lines.append("now: " + " · ".join(state))
            lines.append(
                "What changed is not in this answer — the register reports "
                "that a subject changed, not which field. Call "
                "`sudreg_get_subject` and compare against your own record."
            )
            lines.append("")

    if baselined:
        lines += ["## First check — nothing to compare against yet", ""]
        for entry, subject, _ in baselined:
            assert subject is not None
            lines.append(
                f"- {entry.label or subject.name} — MBS "
                f"{subject.potpuni_mbs or subject.mbs}, SCN "
                f"`{subject.scn_zadnje_izmjene}`"
            )
        lines.append("")

    if unchanged:
        lines += [f"## Unchanged ({len(unchanged)})", ""]
        for entry, subject, _ in unchanged:
            assert subject is not None
            lines.append(f"- {entry.label or subject.name}")
        lines.append("")

    if failed:
        lines += ["## Not checked", ""]
        for entry, _, error in failed:
            lines.append(f"- {entry.label or entry.identifier}: {error}")
        lines.append("")

    lines += ["## SCNs to store", ""]
    lines.append("| identifier | type | scn |")
    lines.append("|---|---|---|")
    for entry, subject, _ in results:
        if subject and subject.scn_zadnje_izmjene:
            lines.append(
                f"| {entry.identifier} | {entry.identifier_type.value} | "
                f"{subject.scn_zadnje_izmjene} |"
            )
    lines.append("")
    lines.append(
        "This server stores nothing. Write these back to the firm's own "
        "watchlist file, or the next run reports everything as a first check."
    )
    lines.append("")
    lines.append(
        "A change here is a register filing. For notices served in court "
        "proceedings against the same parties, search e-Oglasna by OIB."
    )
    return "\n".join(lines)


def _is_changed(entry: WatchEntry, subject: Subject) -> bool:
    if entry.last_seen_scn is None or subject.scn_zadnje_izmjene is None:
        return False
    return subject.scn_zadnje_izmjene > entry.last_seen_scn


def render_snapshots(snapshots: list) -> str:
    lines = [
        "**Available register snapshots.** Open data is copied from the live "
        "register once each working day; old snapshots are kept for a while "
        "so a reader can pin a run to one consistent state.",
        "",
    ]
    for snapshot in snapshots:
        lines.append(
            f"- `{snapshot.id}` — taken {snapshot.timestamp or '—'}, available "
            f"until {snapshot.available_until or '—'}"
            f"{' (latest)' if snapshot.staleness == 1 else ''}"
        )
    return "\n".join(lines)
