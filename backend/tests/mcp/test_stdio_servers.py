"""Self-contained stdio tests: spawn the real MCP server processes with mock sources.

No real credentials or external services are used. The "success" tests point the servers at a
loopback HTTP mock; the remaining tests only exercise structured "not configured" /
"invalid arguments" paths.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.mcp_servers._common import PROJECT_ROOT

pytestmark = pytest.mark.mcp_integration

RUNBOOK = "\n".join(
    [
        "# Payment Service Runbook",
        "Intro line.",
        "## Diagnosis",
        "Check connection pool waiting.",
        "## Rollback",
        "Revert the last deployment.",
    ]
)


def _server_params(module: str, config_path: Path) -> StdioServerParameters:
    env = dict(os.environ)
    backend_dir = str(PROJECT_ROOT / "backend")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = backend_dir + (os.pathsep + existing if existing else "")
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", module, "--config", str(config_path)],
        env=env,
        cwd=str(PROJECT_ROOT),
        encoding="utf-8",
    )


def _write_config(tmp_path: Path, name: str, raw: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


async def _stdio_exchange(
    module: str, config_path: Path, calls: list[tuple[str, dict[str, Any]]]
) -> tuple[str, list[str], list[Any]]:
    params = _server_params(module, config_path)
    async with (
        asyncio.timeout(45),
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        init = await session.initialize()
        tools = await session.list_tools()
        results = [await session.call_tool(name, arguments) for name, arguments in calls]
        return init.serverInfo.name, [tool.name for tool in tools.tools], results


def _error_of(result: Any) -> dict[str, Any]:
    assert result.isError is True
    assert len(result.content) == 1
    parsed = json.loads(result.content[0].text)
    error = parsed["error"]
    assert set(error) == {"code", "message", "category"}
    return error


def _logs_unconfigured_config() -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "base_url": "",
        "token": "",
        "tenant_id": "",
        "timeout_seconds": 8,
        "verify_tls": True,
        "templates": {
            "all_logs": '{service="{{service}}",environment="{{environment}}"}',
        },
        "limits": {"default": 2, "maximum": 3, "max_minutes": 60, "max_response_bytes": 65536},
    }


def _feishu_unconfigured_config() -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "api_base_url": "https://open.feishu.test/open-apis",
        "app_id": "",
        "app_secret": "",
        "timeout_seconds": 8,
        "documents": {
            "payment_service_runbook": {
                "document_id": "",
                "title": "Payment Service Runbook",
            }
        },
        "limits": {"max_content_chars": 1000, "max_section_chars": 500},
    }


async def _start_mock_http(
    responder: Callable[[str, str, dict[str, str], bytes], dict[str, Any]],
) -> tuple[asyncio.Server, int, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            method, target, _version = request_line.decode("latin-1").strip().split(" ", 2)
            headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                name, value = line.decode("latin-1").split(":", 1)
                headers[name.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0") or "0")
            body = await reader.readexactly(length) if length else b""
            recorded.append({"method": method, "target": target, "headers": headers, "body": body})
            payload = responder(method, target, headers, body)
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(data)).encode("ascii")
                + b"\r\nConnection: close\r\n\r\n"
                + data
            )
            await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    sockets = server.sockets
    assert sockets
    port = sockets[0].getsockname()[1]
    return server, port, recorded


# ---------------------------------------------------------------------------
# Structured errors over real stdio
# ---------------------------------------------------------------------------


async def test_stdio_mongo_server_reports_unconfigured_and_denied_filters(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        "mongo.yaml",
        {
            "version": "1.0.0",
            "uri": "",
            "server_selection_timeout_ms": 100,
            "max_time_ms": 200,
            "datasets": {
                "payment-service": {
                    "production": {
                        "database": "payments_readonly",
                        "collections": {
                            "connection_stats": [
                                "service",
                                "environment",
                                "timestamp",
                                "active",
                            ]
                        },
                    }
                }
            },
            "limits": {
                "default": 2,
                "maximum": 3,
                "max_filter_depth": 4,
                "max_filter_keys": 6,
                "max_string_chars": 40,
            },
        },
    )
    base = {
        "service": "payment-service",
        "environment": "production",
        "dataset": "connection_stats",
    }

    server_name, tool_names, results = await _stdio_exchange(
        "app.mcp_servers.mongo_server",
        config_path,
        [
            ("query", {**base, "filter": {"$where": "this.active > 0"}}),
            ("query", {**base, "filter": {"active": {"$gte": 5}}}),
        ],
    )

    assert server_name == "mongo-readonly"
    assert tool_names == ["query"]
    first = _error_of(results[0])
    assert first["code"] == "MONGO_FILTER_DENIED"
    assert first["category"] == "invalid_arguments"
    second = _error_of(results[1])
    assert second["code"] == "MONGO_NOT_CONFIGURED"
    assert second["category"] == "not_configured"


# ---------------------------------------------------------------------------
# Successful calls over real stdio against a loopback HTTP mock
# ---------------------------------------------------------------------------


async def test_stdio_logs_success_against_loopback_mock(tmp_path: Path) -> None:
    end_ns = int(datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC).timestamp() * 1_000_000_000)

    def responder(method: str, target: str, headers: dict[str, str], body: bytes) -> dict[str, Any]:
        return {
            "status": "success",
            "data": {
                "resultType": "streams",
                "result": [
                    {
                        "stream": {
                            "service": "payment-service",
                            "environment": "production",
                            "pod": "pod-a",
                        },
                        "values": [[str(end_ns), "timeout observed over stdio"]],
                    }
                ],
            },
        }

    http_server, port, recorded = await _start_mock_http(responder)
    try:
        raw = _logs_unconfigured_config()
        raw["base_url"] = f"http://127.0.0.1:{port}"
        raw["token"] = "stdio-secret-token"
        raw["tenant_id"] = "tenant-x"
        config_path = _write_config(tmp_path, "logs.yaml", raw)

        _server_name, _tools, results = await _stdio_exchange(
            "app.mcp_servers.logs_server",
            config_path,
            [
                (
                    "search",
                    {
                        "service": "payment-service",
                        "environment": "production",
                        "template": "all_logs",
                        "minutes": 15,
                    },
                )
            ],
        )
    finally:
        http_server.close()
        await http_server.wait_closed()

    assert results[0].isError is False
    payload = json.loads(results[0].content[0].text)
    assert payload["source_system"] == "logs"
    assert payload["count"] == 1
    assert payload["entries"][0]["line"] == "timeout observed over stdio"
    assert payload["entries"][0]["labels"]["pod"] == "pod-a"
    assert payload["query"] == '{service="payment-service",environment="production"}'
    assert payload["resource"] == "logs:payment-service:production:all_logs"
    assert "stdio-secret-token" not in json.dumps(payload)

    assert len(recorded) == 1
    request = recorded[0]
    assert request["method"] == "GET"
    split = urlsplit(request["target"])
    assert split.path == "/loki/api/v1/query_range"
    query = parse_qs(split.query)
    assert query["query"] == ['{service="payment-service",environment="production"}']
    assert query["direction"] == ["backward"]
    assert query["limit"] == ["3"]
    assert int(query["end"][0]) - int(query["start"][0]) == 15 * 60 * 1_000_000_000
    assert request["headers"]["authorization"] == "Bearer stdio-secret-token"
    assert request["headers"]["x-scope-orgid"] == "tenant-x"


async def test_stdio_feishu_success_against_loopback_mock(tmp_path: Path) -> None:
    def responder(method: str, target: str, headers: dict[str, str], body: bytes) -> dict[str, Any]:
        if method == "POST":
            return {
                "code": 0,
                "msg": "ok",
                "tenant_access_token": "t-stdio-token",
                "expire": 7200,
            }
        return {"code": 0, "msg": "success", "data": {"content": RUNBOOK}}

    http_server, port, recorded = await _start_mock_http(responder)
    try:
        raw = _feishu_unconfigured_config()
        raw["api_base_url"] = f"http://127.0.0.1:{port}/open-apis"
        raw["app_id"] = "cli_stdio_app"
        raw["app_secret"] = "stdio-app-secret"
        raw["documents"]["payment_service_runbook"]["document_id"] = "doccnStdio123"
        config_path = _write_config(tmp_path, "feishu.yaml", raw)

        _server_name, _tools, results = await _stdio_exchange(
            "app.mcp_servers.feishu_server",
            config_path,
            [
                (
                    "get_document",
                    {"document": "payment_service_runbook", "section": "Diagnosis"},
                )
            ],
        )
    finally:
        http_server.close()
        await http_server.wait_closed()

    assert results[0].isError is False
    payload = json.loads(results[0].content[0].text)
    assert payload["source_system"] == "feishu"
    assert payload["content"] == "## Diagnosis\nCheck connection pool waiting."
    assert payload["matched_section"] == "## Diagnosis"
    assert payload["document"] == "payment_service_runbook"
    serialized = json.dumps(payload)
    assert "t-stdio-token" not in serialized
    assert "stdio-app-secret" not in serialized
    assert "doccnStdio123" not in serialized

    assert len(recorded) == 2
    token_request, raw_request = recorded
    assert token_request["method"] == "POST"
    assert token_request["target"] == "/open-apis/auth/v3/tenant_access_token/internal"
    assert json.loads(token_request["body"]) == {
        "app_id": "cli_stdio_app",
        "app_secret": "stdio-app-secret",
    }
    assert raw_request["method"] == "GET"
    assert raw_request["target"] == "/open-apis/docx/v1/documents/doccnStdio123/raw_content"
    assert raw_request["headers"]["authorization"] == "Bearer t-stdio-token"
