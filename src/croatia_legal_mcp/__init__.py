"""MCP server for Croatian public legal data."""

__version__ = "0.2.0"

# Both registers are public services run by the state. Identify ourselves,
# so an operator who sees the traffic can find out what it is.
USER_AGENT = (
    f"legal-mcp-croatia/{__version__} "
    "(+https://github.com/AvoccadoTech/legal-mcp-croatia)"
)
