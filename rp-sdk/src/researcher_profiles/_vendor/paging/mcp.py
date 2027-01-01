"""Refuse MCP (Model Context Protocol) tool arguments a tool does not declare.

The MCP SDK ignores unknown arguments: a call with ``limit=200`` and
``cursor="..."`` to a tool that takes ``page_size`` and ``page_token`` quietly
returns page 1 at the default size. ``refuse_unknown_arguments`` turns that
into a tool error that names the new argument. The SDK also hides the text of
any exception but ``ToolError``, so the same guard passes a ``PagingError``
raised in a tool on as a ``ToolError`` with its message, hint and code. A
server not built on the MCP SDK calls ``unknown_arguments_message`` itself.
Needs the MCP SDK.
"""

from collections.abc import Iterable, Mapping
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
except ImportError as e:
    raise ImportError(
        "paging.mcp needs the MCP SDK: add mcp>=2.3 to your app's dependencies"
    ) from e

from .errors import PagingError, unknown_names_message


def unknown_arguments_message(arguments: Mapping[str, Any], allowed: Iterable[str]) -> str | None:
    """Write the tool error for arguments a tool does not take.

    Example:
        >>> print(unknown_arguments_message({"limit": 5}, ["page_size", "q"]))
        400: unknown argument(s): limit (use page_size). This tool takes: page_size,
        q (invalid_argument)

    Args:
        arguments: The arguments the caller sent.
        allowed: The arguments the tool declares.

    Returns:
        The message, or ``None`` when every argument is declared.
    """
    allowed = set(allowed)
    message = unknown_names_message(arguments, allowed, "argument")
    if message is None:
        return None
    takes = ", ".join(sorted(allowed)) or "no arguments"
    return str(PagingError(message, hint=f"This tool takes: {takes}"))


def refuse_unknown_arguments(server: MCPServer) -> None:
    """Make every tool on a server refuse arguments it does not declare.

    Call it once, before or after the tools are registered: each call is
    checked against its tool's schema when it arrives. A tool whose schema
    sets ``additionalProperties`` is left alone. A ``PagingError`` the tool
    raises reaches the caller with its message, hint and code.

    Example:
        >>> mcp = MCPServer("lab")
        >>> refuse_unknown_arguments(mcp)

    Args:
        server: The MCP SDK server. Its ``call_tool`` is wrapped in place.
    """
    call_tool = server.call_tool

    async def checked(name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        for tool in await server.list_tools():
            if tool.name == name:
                schema = tool.input_schema or {}
                if not schema.get("additionalProperties"):
                    message = unknown_arguments_message(
                        arguments or {}, (schema.get("properties") or {}).keys()
                    )
                    if message:
                        raise ToolError(message)
                break
        try:
            return await call_tool(name, arguments, context)
        except UnexpectedToolError as e:
            if isinstance(e.__cause__, PagingError):
                raise ToolError(str(e.__cause__)) from e.__cause__
            raise

    server.call_tool = checked


__all__: list[str] = ["refuse_unknown_arguments", "unknown_arguments_message"]
