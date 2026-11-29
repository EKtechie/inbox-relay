"""Local MCP server exposing the agent's action tools over stdio.

The calendar backend is chosen by CALENDAR_BACKEND; the agent only sees tool names,
so swapping backends (or replacing this with a real third-party MCP server) needs no
graph changes. Debug standalone:  python -m inbox_agent.mcp_server
"""
from mcp.server.fastmcp import FastMCP

from . import tools_impl

mcp = FastMCP("inbox-tools")


@mcp.tool()
def create_task(title: str, due: str | None = None, notes: str | None = None) -> str:
    """Add a to-do item. `due` is YYYY-MM-DD."""
    return tools_impl.create_task(title, due, notes)


@mcp.tool()
def add_calendar_event(
    title: str,
    start: str,
    end: str | None = None,
    location: str | None = None,
    notes: str | None = None,
    recurrence: str | None = None,
    calendar_backend: str | None = None,
    calendar_id: str | None = None,
) -> str:
    """Create a calendar event (falls back to an .ics file). start/end are ISO 8601."""
    return tools_impl.add_calendar_event(
        title, start, end, location, notes, recurrence, calendar_backend, calendar_id
    )


@mcp.tool()
def list_busy(start: str, end: str) -> str:
    """List busy slots between two ISO 8601 datetimes. JSON: {supported, busy:[{start,end,title}]}."""
    return tools_impl.list_busy(start, end)


if __name__ == "__main__":
    mcp.run()  # stdio transport; never print to stdout here
