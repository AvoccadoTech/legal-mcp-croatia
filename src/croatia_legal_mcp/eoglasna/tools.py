"""MCP tools over the Croatian court noticeboard (e-Oglasna ploča sudova).

Read-only by construction: there is no code path here that writes to
e-Oglasna, stores a search, or keeps a record of what was looked up.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from . import format as fmt
from .client import (
    ANY_NOTICE,
    COMPANY_BANKRUPTCY,
    COURT_NOTICE,
    COURTS,
    PERSONAL_BANKRUPTCY,
    EOglasnaClient,
    EOglasnaError,
)
from .models import (
    DownloadDocument,
    GetNotice,
    Notice,
    NoticeSource,
    Page,
    SearchNotices,
    SortOrder,
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)

_client: EOglasnaClient | None = None


def _get_client() -> EOglasnaClient:
    global _client
    if _client is None:
        _client = EOglasnaClient()
    return _client


_ENDPOINTS = {
    NoticeSource.COURTS: COURT_NOTICE,
    NoticeSource.ALL: ANY_NOTICE,
    NoticeSource.COMPANY_BANKRUPTCIES: COMPANY_BANKRUPTCY,
    NoticeSource.PERSONAL_BANKRUPTCIES: PERSONAL_BANKRUPTCY,
}


def _endpoint(source: NoticeSource) -> str:
    return _ENDPOINTS[source]


def _download_root() -> Path:
    """Downloads are confined to one directory, set by the operator.

    Defaults to ./eoglasna-downloads under the working directory rather than
    anywhere the model names, so a bad path cannot write outside it.
    """
    root = Path(os.environ.get("EOGLASNA_DOWNLOAD_ROOT", "eoglasna-downloads"))
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


async def search_notices(
    text: str | None = None,
    published_from: date | None = None,
    published_to: date | None = None,
    source: NoticeSource = NoticeSource.COURTS,
    page: int = 0,
    sort: SortOrder = SortOrder.NEWEST_FIRST,
) -> str:
    args = SearchNotices(
        text=text,
        published_from=published_from,
        published_to=published_to,
        source=source,
        page=page,
        sort=sort,
    )
    client = _get_client()
    data = await client.get_json(_endpoint(args.source), args.to_query())
    result = Page.model_validate(data)

    described = []
    if args.text:
        described.append(f'"{args.text}"')
    if args.published_from or args.published_to:
        described.append(
            f"published {args.published_from or 'any'} to {args.published_to or 'any'}"
        )
    summary = ", ".join(described) if described else "the whole board"
    return fmt.render_page(result, summary)


async def get_notice(uuid: str, source: NoticeSource = NoticeSource.COURTS) -> str:
    args = GetNotice(uuid=uuid, source=source)
    client = _get_client()
    try:
        data = await client.get_json(f"{_endpoint(args.source)}/{args.uuid}")
    except EOglasnaError:
        # A notice found via /notice may not exist under /court-notice.
        other = ANY_NOTICE if args.source is NoticeSource.COURTS else COURT_NOTICE
        data = await client.get_json(f"{other}/{args.uuid}")
    return fmt.render_notice(Notice.model_validate(data))


async def download_notice_document(
    document_url: str, filename: str | None = None
) -> str:
    args = DownloadDocument(document_url=document_url, filename=filename)
    if not args.document_url.startswith("https://e-oglasna.pravosudje.hr/"):
        raise ValueError(
            "document_url must be an e-oglasna.pravosudje.hr URL taken from a "
            "notice record."
        )

    client = _get_client()
    content, content_type = await client.get_bytes(args.document_url)

    root = _download_root()
    name = args.filename or args.document_url.rstrip("/").split("/")[-2]
    # e-Oglasna serves documents as octet-stream, so the content type is no
    # help. The magic bytes are.
    looks_pdf = content[:5] == b"%PDF-" or "pdf" in (content_type or "")
    if looks_pdf and not name.lower().endswith(".pdf"):
        name += ".pdf"
    target = (root / Path(name).name).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Refusing to write outside {root}.")

    target.write_bytes(content)
    return (
        f"Saved {len(content):,} bytes to `{target}`.\n\n"
        "This document is a public court publication that may name natural "
        "persons. Handle it under the firm's own retention rules."
    )


async def list_courts() -> str:
    client = _get_client()
    data = await client.get_json(COURTS)
    return fmt.render_courts(data)


def register(mcp: FastMCP) -> None:
    mcp.add_tool(
        search_notices,
        name="eoglasna_search_notices",
        annotations=READ_ONLY,
        description=(
            "Search the Croatian court noticeboard (e-Oglasna ploča sudova) "
            "for published notices — enforcement, bankruptcy, land-registry "
            "and other court publications. Search by company name, personal "
            "name, case number or OIB, optionally within a publication date "
            "range.\n\n"
            "Returns the notice UUID, court, case number, publication date, "
            "expiry date, the parties named, and a link to the public page. "
            "Use eoglasna_get_notice for the full record of one result.\n\n"
            "Set source to 'company_bankruptcies' to see only corporate "
            "insolvency proceedings — useful for checking whether a client's "
            "counterparty or debtor has entered bankruptcy.\n\n"
            "The expiry date is when the notice leaves the board. It is not a "
            "procedural deadline and must never be presented as one."
        ),
    )
    mcp.add_tool(
        get_notice,
        name="eoglasna_get_notice",
        annotations=READ_ONLY,
        description=(
            "Retrieve one notice from the Croatian court noticeboard in full, "
            "by its UUID, including every party named and the list of "
            "attached documents with their download URLs. The UUID must come "
            "from a previous search result."
        ),
    )
    mcp.add_tool(
        download_notice_document,
        name="eoglasna_download_notice_document",
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, openWorldHint=True
        ),
        description=(
            "Download one document attached to a notice and save it locally, "
            "returning the file path so it can be read. Pass the downloadUrl "
            "exactly as returned by eoglasna_get_notice. Files are written "
            "only inside the configured download directory."
        ),
    )
    mcp.add_tool(
        list_courts,
        name="eoglasna_list_courts",
        annotations=READ_ONLY,
        description=(
            "List every Croatian court and body that publishes to e-Oglasna, "
            "with its short code and type. Useful for resolving a court's "
            "name before referring to it."
        ),
    )
