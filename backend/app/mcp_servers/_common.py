"""Shared plumbing for the built-in read-only MCP stdio servers.

The servers are deliberately independent processes: they read their own YAML
source configuration, never import the gateway, and never write to stdout except
for MCP protocol frames (all logging goes to stderr).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SOURCES_DIR = PROJECT_ROOT / "config" / "sources"

# Error categories understood by the tool gateway; they map to ToolInvocationStatus.
CATEGORY_INVALID_ARGUMENTS = "invalid_arguments"
CATEGORY_NOT_CONFIGURED = "not_configured"
CATEGORY_UNAVAILABLE = "unavailable"
CATEGORY_TIMEOUT = "timeout"
CATEGORY_UPSTREAM = "upstream_error"
CATEGORY_NOT_FOUND = "not_found"
CATEGORY_FAILED = "failed"


class ToolFault(Exception):
    """A safe, structured error returned to the MCP client as an isError result."""

    def __init__(self, code: str, message: str, *, category: str = CATEGORY_FAILED) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.category = category

    def to_envelope(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "category": self.category,
            }
        }


class ServerConfigError(Exception):
    """Raised when a server's YAML configuration cannot be loaded."""


def parse_config_path(default_filename: str) -> Path:
    """Resolve ``--config`` (or the default ``config/sources/<name>``) from argv."""

    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--config", dest="config", default=None)
    args, _unknown = parser.parse_known_args(sys.argv[1:])
    if args.config:
        return Path(args.config).expanduser().resolve()
    return (DEFAULT_SOURCES_DIR / default_filename).resolve()


def load_source_config(path: Path, environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Load a source YAML file and expand ``${ENV}`` / ``${ENV:-fallback}`` placeholders.

    Only this config-loading boundary reads the process environment.
    """

    # Imported lazily so the modules can be unit-imported even without settings deps.
    from app.settings import ConfigurationError, resolve_env_placeholders

    if not path.exists():
        raise ServerConfigError(f"Source configuration file does not exist: {path}")
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ServerConfigError(f"Invalid YAML in {path}: {exc}") from exc
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ServerConfigError(f"Top-level YAML in {path} must be a mapping")
    try:
        return resolve_env_placeholders(loaded, dict(environ) if environ is not None else None)
    except ConfigurationError as exc:
        raise ServerConfigError(str(exc)) from exc


def require_str(value: Any, *, field: str, code: str = "INVALID_CONFIG") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ServerConfigError(f"Configuration field {field} must be a non-empty string")
    return value


def require_int(value: Any, *, field: str, minimum: int = 1, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ServerConfigError(f"Configuration field {field} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        raise ServerConfigError(f"Configuration field {field} is out of range")
    return value


def require_mapping(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ServerConfigError(f"Configuration field {field} must be a mapping")
    return value


def require_number(value: Any, *, field: str, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
        raise ServerConfigError(f"Configuration field {field} must be a number >= {minimum}")
    return float(value)


def now_utc() -> datetime:
    return datetime.now(UTC)


def iso_utc(value: datetime | None = None) -> str:
    moment = value or now_utc()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_iso_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def success_result(payload: dict[str, Any]) -> CallToolResult:
    """Return one JSON text content block (structured text, parsed by the gateway)."""

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return CallToolResult(content=[TextContent(type="text", text=text)], isError=False)


def error_result(fault: ToolFault) -> CallToolResult:
    text = json.dumps(fault.to_envelope(), ensure_ascii=False, separators=(",", ":"))
    return CallToolResult(content=[TextContent(type="text", text=text)], isError=True)


def readonly_tool(
    name: str,
    description: str,
    input_schema: dict[str, Any],
) -> Tool:
    return Tool(
        name=name,
        description=description,
        inputSchema=input_schema,
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )


def json_object_schema(
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


def strict_int(value: Any, *, field: str, minimum: int, maximum: int) -> int:
    """Validate an integer argument exactly (booleans and floats are rejected)."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolFault(
            "INVALID_ARGUMENT_TYPE",
            f"{field} must be an integer",
            category=CATEGORY_INVALID_ARGUMENTS,
        )
    if value < minimum or value > maximum:
        raise ToolFault(
            "ARGUMENT_OUT_OF_RANGE",
            f"{field} must be between {minimum} and {maximum}",
            category=CATEGORY_INVALID_ARGUMENTS,
        )
    return value


def strict_str(
    value: Any,
    *,
    field: str,
    minimum: int = 1,
    maximum: int = 200,
    forbidden_chars: str = "",
) -> str:
    """Validate a string argument; control characters are always rejected."""

    if not isinstance(value, str):
        raise ToolFault(
            "INVALID_ARGUMENT_TYPE",
            f"{field} must be a string",
            category=CATEGORY_INVALID_ARGUMENTS,
        )
    if len(value) < minimum or len(value) > maximum:
        raise ToolFault(
            "ARGUMENT_OUT_OF_RANGE",
            f"{field} length must be between {minimum} and {maximum}",
            category=CATEGORY_INVALID_ARGUMENTS,
        )
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ToolFault(
            "ARGUMENT_INVALID_CHARACTERS",
            f"{field} contains control characters",
            category=CATEGORY_INVALID_ARGUMENTS,
        )
    if forbidden_chars and any(char in forbidden_chars for char in value):
        raise ToolFault(
            "ARGUMENT_INVALID_CHARACTERS",
            f"{field} contains forbidden characters",
            category=CATEGORY_INVALID_ARGUMENTS,
        )
    return value


def log_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    """Emit one structured-ish log line to stderr without leaking raw arguments."""

    extra = " ".join(f"{key}={value!r}" for key, value in sorted(fields.items()))
    logger.info("%s %s", event, extra)


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )


def build_server(name: str, instructions: str, version: str = "1.0.0") -> Server:
    return Server(name, version=version, instructions=instructions)


async def run_stdio(server: Server) -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )
