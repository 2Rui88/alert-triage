"""Small helpers for invoking MCP server handlers in-process."""

from __future__ import annotations

import json
from typing import Any

from mcp.server import Server
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ListToolsRequest,
    ListToolsResult,
    Tool,
)


async def call_tool(server: Server, name: str, arguments: Any) -> CallToolResult:
    """Invoke the server's registered ``tools/call`` handler directly."""

    handler = server.request_handlers[CallToolRequest]
    request = CallToolRequest(params=CallToolRequestParams(name=name, arguments=arguments))
    result = await handler(request)
    root = result.root
    assert isinstance(root, CallToolResult)
    return root


async def list_tools(server: Server) -> list[Tool]:
    handler = server.request_handlers[ListToolsRequest]
    result = await handler(ListToolsRequest())
    root = result.root
    assert isinstance(root, ListToolsResult)
    return list(root.tools)


def decode_success(result: CallToolResult) -> dict[str, Any]:
    assert result.isError is False
    assert len(result.content) == 1
    block = result.content[0]
    assert getattr(block, "type", None) == "text"
    parsed = json.loads(block.text)
    assert isinstance(parsed, dict)
    return parsed


def decode_error(result: CallToolResult) -> dict[str, Any]:
    assert result.isError is True
    assert len(result.content) == 1
    block = result.content[0]
    assert getattr(block, "type", None) == "text"
    parsed = json.loads(block.text)
    assert isinstance(parsed, dict)
    error = parsed.get("error")
    assert isinstance(error, dict)
    return error
