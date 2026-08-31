"""The MCP server: one process, one register package per Croatian source.

Each register owns its client, its models, its rendering and its tools, and
exposes a single register(mcp) function. This module only composes them, so
adding the next source touches nothing that already works.
"""

from __future__ import annotations

import logging

from mcp.server.fastmcp import FastMCP

from . import eoglasna, sudreg

# httpx logs every request at INFO. Those lines carry the search terms and
# the identifiers looked up, which are the one thing this server exists not
# to record.
logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = FastMCP("croatia-legal")

eoglasna.register(mcp)
sudreg.register(mcp)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
