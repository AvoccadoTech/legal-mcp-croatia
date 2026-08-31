"""Rendering results for an agent to read.

Two rules shape everything here.

Context discipline: a search can match hundreds of thousands of notices, so
list output stays narrow and the detail view is a separate call.

Data minimisation: notices name natural persons and carry their OIB and home
address. Addresses appear only in the single-notice view, where someone has
deliberately asked for one specific notice — never in bulk list output.
"""

from __future__ import annotations

from .models import Notice, Page

EXPIRY_NOTE = (
    "`expires` is the date the notice comes off the board. It is not a "
    "procedural deadline and must not be reported as one."
)


def _people(notice: Notice, limit: int = 4) -> str:
    if not notice.participants:
        return "—"
    shown = []
    for p in notice.participants[:limit]:
        label = p.display_name
        if p.oib:
            label += f" (OIB {p.oib})"
        if p.titles:
            label += f" — {p.titles}"
        shown.append(label)
    if len(notice.participants) > limit:
        shown.append(f"…and {len(notice.participants) - limit} more")
    return "; ".join(shown)


def _published(notice: Notice) -> str:
    return (notice.datePublished or "")[:10] or "—"


def render_page(page: Page, query_summary: str) -> str:
    if not page.content:
        return (
            f"No notices found for {query_summary}.\n\n"
            "If you expected results, widen the date range — the board holds "
            "notices only until they expire."
        )

    lines = [
        f"**{page.totalElements:,} notices** match {query_summary} — "
        f"showing page {page.number + 1} of {page.totalPages:,}.",
        "",
    ]
    for n in page.content:
        head = n.title or "(untitled)"
        lines.append(f"### {head}")
        bits = [f"`{n.uuid}`"]
        if n.court and n.court.name:
            bits.append(n.court.name)
        if n.caseNumber:
            bits.append(f"case {n.caseNumber}")
        lines.append(" · ".join(bits))
        lines.append(f"published {_published(n)} · expires {n.expirationDate or '—'}")
        lines.append(f"parties: {_people(n)}")
        if n.noticeDocuments:
            lines.append(f"documents: {len(n.noticeDocuments)}")
        if n.publicUrl:
            lines.append(n.publicUrl)
        lines.append("")

    if not page.last:
        lines.append(f"More results: request page {page.number + 1}.")
    lines.append("")
    lines.append(EXPIRY_NOTE)
    return "\n".join(lines)


def render_notice(notice: Notice) -> str:
    lines = [f"# {notice.title or '(untitled)'}", ""]
    lines.append(f"- uuid: `{notice.uuid}`")
    if notice.court and notice.court.name:
        lines.append(f"- court: {notice.court.name} ({notice.court.code or '—'})")
    if notice.caseNumber:
        lines.append(f"- case number: {notice.caseNumber}")
    if notice.caseType:
        lines.append(f"- case type: {notice.caseType}")
    lines.append(f"- published: {_published(notice)}")
    lines.append(f"- expires: {notice.expirationDate or '—'}")
    if notice.publicUrl:
        lines.append(f"- public page: {notice.publicUrl}")

    if notice.participants:
        lines += ["", "## Parties", ""]
        for p in notice.participants:
            row = f"- **{p.display_name}**"
            if p.titles:
                row += f" — {p.titles}"
            details = []
            if p.oib:
                details.append(f"OIB {p.oib}")
            if p.participantType:
                details.append(p.participantType)
            if p.address:
                details.append(p.address)
            if details:
                row += f" ({'; '.join(details)})"
            lines.append(row)

    if notice.noticeDocuments:
        lines += ["", "## Documents", ""]
        for d in notice.noticeDocuments:
            lines.append(f"- {d.fileName or '(unnamed)'}")
            if d.downloadUrl:
                lines.append(f"  `{d.downloadUrl}`")

    lines += ["", EXPIRY_NOTE]
    return "\n".join(lines)


def render_courts(courts: list[dict]) -> str:
    lines = [f"**{len(courts)} courts and bodies publishing to e-Oglasna.**", ""]
    for c in courts:
        lines.append(f"- {c.get('name', '—')} — `{c.get('code', '—')}` ({c.get('courtType', '—')})")
    return "\n".join(lines)
