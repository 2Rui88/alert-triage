"""Read-only MongoDB MCP server.

Security model:
- the only database operation is a bounded ``find`` on a collection listed in
  ``config/sources/mongo.yaml`` for the requested service/environment/dataset;
- projection is fixed to the configured field whitelist, so ``_id`` and every other field are
  never returned even if a driver ignores the projection;
- filters are validated against an allowlist of plain fields and read-only operators.
  Update/aggregation/write-capable operators such as ``$out``, ``$merge``, ``$where``,
  ``$function``, ``$accumulator`` and ``$expr`` are rejected, and filter depth, key count and
  string length are bounded;
- the filter is always conjoined with the bound ``service`` and ``environment`` values, and a
  filter that explicitly tries to widen that scope is rejected;
- the connection uses the dedicated read-only URI from configuration, never a caller-supplied
  URI; server selection, per-query ``maxTimeMS``, wall-clock and result counts are bounded;
- documents are returned as untrusted data; credentials and raw driver errors never leak.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mcp.types import CallToolResult, Tool
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import (
    ConfigurationError as MongoConfigurationError,
)
from pymongo.errors import (
    ConnectionFailure,
    ExecutionTimeout,
    InvalidURI,
    NetworkTimeout,
    OperationFailure,
    PyMongoError,
    ServerSelectionTimeoutError,
)

from app.mcp_servers._common import (
    CATEGORY_FAILED,
    CATEGORY_INVALID_ARGUMENTS,
    CATEGORY_NOT_CONFIGURED,
    CATEGORY_TIMEOUT,
    CATEGORY_UNAVAILABLE,
    CATEGORY_UPSTREAM,
    ServerConfigError,
    ToolFault,
    build_server,
    configure_logging,
    error_result,
    iso_utc,
    json_object_schema,
    load_source_config,
    now_utc,
    parse_config_path,
    readonly_tool,
    require_int,
    require_mapping,
    require_str,
    run_stdio,
    strict_int,
    strict_str,
    success_result,
)

logger = logging.getLogger("app.mcp_servers.mongo_server")

MAX_OUTPUT_BYTES = 2 * 1024 * 1024
_TOTAL_TIMEOUT_GRACE_SECONDS = 0.25
_SHA256_PLACEHOLDER = "sha256:" + ("0" * 64)

_SERVICE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ENVIRONMENT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
_DATASET_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DATABASE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")

_LOGICAL_OPERATORS = frozenset({"$and", "$or", "$nor"})
_FIELD_OPERATORS = frozenset({"$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$nin", "$exists", "$not"})
_SCOPE_FIELDS = ("service", "environment")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MongoLimits:
    default: int
    maximum: int
    max_filter_depth: int
    max_filter_keys: int
    max_string_chars: int


@dataclass(frozen=True)
class MongoDatasetConfig:
    """One whitelisted collection for a service/environment (the tool calls it ``dataset``)."""

    name: str
    database: str
    fields: tuple[str, ...]


@dataclass(frozen=True)
class MongoSourceConfig:
    version: str
    uri: str
    server_selection_timeout_ms: int
    max_time_ms: int
    datasets: dict[str, dict[str, dict[str, MongoDatasetConfig]]]
    limits: MongoLimits

    def services(self) -> list[str]:
        return sorted(self.datasets)

    def environments(self) -> list[str]:
        return sorted({env for envs in self.datasets.values() for env in envs})

    def dataset_names(self) -> list[str]:
        return sorted(
            {name for envs in self.datasets.values() for collections in envs.values() for name in collections}
        )


def _optional_text(value: Any, *, field: str, maximum: int = 4096) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ServerConfigError(f"Configuration field {field} must be a string")
    if len(value) > maximum:
        raise ServerConfigError(f"Configuration field {field} is too long")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ServerConfigError(f"Configuration field {field} contains control characters")
    return value.strip()


def _validate_uri(value: Any) -> str:
    uri = _optional_text(value, field="uri")
    if not uri:
        return ""
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise ServerConfigError("Configuration field uri must be a mongodb:// or mongodb+srv:// URI")
    if any(char.isspace() for char in uri):
        raise ServerConfigError("Configuration field uri must not contain whitespace")
    return uri


def parse_mongo_config(raw: dict[str, Any]) -> MongoSourceConfig:
    """Validate raw YAML into a typed MongoDB source configuration."""

    if not isinstance(raw, dict):
        raise ServerConfigError("Mongo source configuration must be a mapping")
    version = require_str(raw.get("version"), field="version")
    uri = _validate_uri(raw.get("uri", ""))
    server_selection_timeout_ms = require_int(
        raw.get("server_selection_timeout_ms"),
        field="server_selection_timeout_ms",
        minimum=1,
        maximum=60000,
    )
    max_time_ms = require_int(raw.get("max_time_ms"), field="max_time_ms", minimum=1, maximum=60000)

    raw_datasets = require_mapping(raw.get("datasets"), field="datasets")
    if not raw_datasets:
        raise ServerConfigError("Configuration field datasets must not be empty")
    datasets: dict[str, dict[str, dict[str, MongoDatasetConfig]]] = {}
    for service, raw_environments in raw_datasets.items():
        if not isinstance(service, str) or not _SERVICE_PATTERN.fullmatch(service):
            raise ServerConfigError("Dataset service keys must be safe lowercase slugs")
        environments = require_mapping(raw_environments, field=f"datasets.{service}")
        if not environments:
            raise ServerConfigError(f"datasets.{service} must not be empty")
        parsed_environments: dict[str, dict[str, MongoDatasetConfig]] = {}
        for environment, raw_dataset in environments.items():
            if not isinstance(environment, str) or not _ENVIRONMENT_PATTERN.fullmatch(environment):
                raise ServerConfigError(f"datasets.{service} environment keys must be safe lowercase slugs")
            dataset = require_mapping(raw_dataset, field=f"datasets.{service}.{environment}")
            database = require_str(
                dataset.get("database"), field=f"datasets.{service}.{environment}.database"
            )
            if not _DATABASE_PATTERN.fullmatch(database):
                raise ServerConfigError(
                    f"datasets.{service}.{environment}.database contains unsupported characters"
                )
            raw_collections = require_mapping(
                dataset.get("collections"), field=f"datasets.{service}.{environment}.collections"
            )
            if not raw_collections:
                raise ServerConfigError(f"datasets.{service}.{environment}.collections must not be empty")
            collections: dict[str, MongoDatasetConfig] = {}
            for name, raw_fields in raw_collections.items():
                if not isinstance(name, str) or not _DATASET_PATTERN.fullmatch(name):
                    raise ServerConfigError("Dataset/collection names must be lowercase slugs")
                if not isinstance(raw_fields, list) or not raw_fields:
                    raise ServerConfigError(f"Collections.{name} fields must be a non-empty list")
                fields: list[str] = []
                for raw_field in raw_fields:
                    if not isinstance(raw_field, str) or not _FIELD_PATTERN.fullmatch(raw_field):
                        raise ServerConfigError(f"Collections.{name} contains an invalid field name")
                    if raw_field in fields:
                        raise ServerConfigError(f"Collections.{name} lists a duplicate field")
                    fields.append(raw_field)
                collections[name] = MongoDatasetConfig(name=name, database=database, fields=tuple(fields))
            parsed_environments[environment] = collections
        datasets[service] = parsed_environments

    raw_limits = require_mapping(raw.get("limits"), field="limits")
    limits = MongoLimits(
        default=require_int(raw_limits.get("default"), field="limits.default", minimum=1),
        maximum=require_int(raw_limits.get("maximum"), field="limits.maximum", minimum=1),
        max_filter_depth=require_int(
            raw_limits.get("max_filter_depth"),
            field="limits.max_filter_depth",
            minimum=1,
            maximum=1000,
        ),
        max_filter_keys=require_int(
            raw_limits.get("max_filter_keys"),
            field="limits.max_filter_keys",
            minimum=1,
            maximum=10000,
        ),
        max_string_chars=require_int(
            raw_limits.get("max_string_chars"),
            field="limits.max_string_chars",
            minimum=1,
            maximum=100000,
        ),
    )
    if limits.default > limits.maximum:
        raise ServerConfigError("Configuration field limits.default must not exceed limits.maximum")
    return MongoSourceConfig(
        version=version,
        uri=uri,
        server_selection_timeout_ms=server_selection_timeout_ms,
        max_time_ms=max_time_ms,
        datasets=datasets,
        limits=limits,
    )


def load_mongo_config(path: Any = None) -> MongoSourceConfig:
    config_path = path or parse_config_path("mongo.yaml")
    raw = load_source_config(config_path)
    try:
        return parse_mongo_config(raw)
    except ServerConfigError as exc:
        raise ServerConfigError(f"Invalid mongo source configuration {config_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Filter validation
# ---------------------------------------------------------------------------


def _filter_fault(code: str, message: str) -> ToolFault:
    return ToolFault(code, message, category=CATEGORY_INVALID_ARGUMENTS)


class _FilterValidator:
    """Allowlist-based validation of a MongoDB filter document.

    Only plain whitelisted fields, comparison/range operators and logical combinators are
    accepted. Aggregation pipeline stages and JavaScript/expression operators are not part of
    the grammar at all, so ``$out``/``$merge``/``$where``/``$expr``/``$function`` and friends are
    rejected before any database call is made.
    """

    def __init__(self, fields: tuple[str, ...], limits: MongoLimits) -> None:
        self._fields = frozenset(fields)
        self._limits = limits
        self._keys = 0

    def validate(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise _filter_fault("MONGO_INVALID_FILTER", "filter must be an object")
        self._measure(value, depth=1)
        self._validate_mapping(value)
        return value

    # -- structural bounds (applied before the grammar walk) --------------------------------

    def _measure(self, node: Any, *, depth: int) -> None:
        limits = self._limits
        if isinstance(node, (dict, list)) and depth > limits.max_filter_depth:
            raise _filter_fault("MONGO_FILTER_TOO_DEEP", "filter exceeds the configured depth limit")
        if isinstance(node, dict):
            self._keys += len(node)
            if self._keys > limits.max_filter_keys:
                raise _filter_fault("MONGO_FILTER_TOO_MANY_KEYS", "filter exceeds the configured key limit")
            for key, child in node.items():
                if not isinstance(key, str) or "\x00" in key:
                    raise _filter_fault("MONGO_INVALID_FILTER", "filter keys must be strings")
                if len(key) > limits.max_string_chars:
                    raise _filter_fault(
                        "MONGO_FILTER_VALUE_TOO_LONG", "filter string exceeds the configured limit"
                    )
                self._measure(child, depth=depth + 1)
            return
        if isinstance(node, list):
            if len(node) > limits.max_filter_keys:
                raise _filter_fault(
                    "MONGO_FILTER_TOO_MANY_KEYS", "filter exceeds the configured list-length limit"
                )
            for item in node:
                # Lists do not add a level for normal operator operands, but nested lists are
                # still bounded so a deeply nested array cannot exhaust the Python stack.
                self._measure(item, depth=depth + 1 if isinstance(item, list) else depth)
            return
        self._check_scalar(node)

    def _check_scalar(self, value: Any) -> None:
        limits = self._limits
        if value is None or isinstance(value, (bool, int)):
            return
        if isinstance(value, float):
            if not math.isfinite(value):
                raise _filter_fault("MONGO_INVALID_FILTER", "filter numbers must be finite")
            return
        if isinstance(value, str):
            if len(value) > limits.max_string_chars:
                raise _filter_fault(
                    "MONGO_FILTER_VALUE_TOO_LONG", "filter string exceeds the configured limit"
                )
            if "\x00" in value:
                raise _filter_fault("MONGO_INVALID_FILTER", "filter strings must not contain NUL")
            return
        raise _filter_fault("MONGO_INVALID_FILTER", "filter values must be scalar JSON values")

    # -- grammar -----------------------------------------------------------------------------

    def _validate_mapping(self, mapping: dict[str, Any]) -> None:
        for key, value in mapping.items():
            if key.startswith("$"):
                if key not in _LOGICAL_OPERATORS:
                    raise _filter_fault(
                        "MONGO_FILTER_DENIED",
                        "filter uses an operator that is not allowed for read-only queries",
                    )
                if not isinstance(value, list) or not value:
                    raise _filter_fault("MONGO_INVALID_FILTER", f"{key} requires a non-empty list of filters")
                for item in value:
                    if not isinstance(item, dict):
                        raise _filter_fault("MONGO_INVALID_FILTER", f"{key} entries must be filter objects")
                    self._validate_mapping(item)
                continue
            if key not in self._fields:
                raise _filter_fault(
                    "MONGO_FILTER_FIELD_DENIED",
                    "filter references a field that is not whitelisted for this dataset",
                )
            self._validate_field_condition(value, allow_not=True)

    def _validate_field_condition(self, value: Any, *, allow_not: bool) -> None:
        if not isinstance(value, dict):
            self._check_scalar(value)
            return
        if not value:
            raise _filter_fault("MONGO_INVALID_FILTER", "filter operator objects must not be empty")
        if "$not" in value:
            if not allow_not or len(value) != 1:
                raise _filter_fault(
                    "MONGO_FILTER_DENIED", "$not is only allowed once at field-operator level"
                )
            inner = value["$not"]
            if not isinstance(inner, dict) or not inner:
                raise _filter_fault("MONGO_INVALID_FILTER", "$not requires a non-empty operator object")
            self._validate_field_condition(inner, allow_not=False)
            return
        for operator, operand in value.items():
            self._validate_operator(operator, operand)

    def _validate_operator(self, operator: str, operand: Any) -> None:
        if not isinstance(operator, str) or operator not in _FIELD_OPERATORS:
            raise _filter_fault(
                "MONGO_FILTER_DENIED",
                "filter uses an operator that is not allowed for read-only queries",
            )
        if operator == "$not":
            raise _filter_fault("MONGO_FILTER_DENIED", "nested $not is not allowed")
        if operator == "$exists":
            if not isinstance(operand, bool):
                raise _filter_fault("MONGO_INVALID_FILTER", "$exists requires a boolean")
            return
        if operator in ("$in", "$nin"):
            if not isinstance(operand, list):
                raise _filter_fault("MONGO_INVALID_FILTER", f"{operator} requires a list")
            for item in operand:
                if isinstance(item, (dict, list)):
                    raise _filter_fault("MONGO_INVALID_FILTER", f"{operator} only accepts scalar values")
                self._check_scalar(item)
            return
        if isinstance(operand, (dict, list)):
            raise _filter_fault("MONGO_INVALID_FILTER", f"{operator} only accepts a scalar value")
        self._check_scalar(operand)


def _scope_condition_matches(value: Any, expected: str) -> bool:
    if isinstance(value, str):
        return value == expected
    if isinstance(value, dict):
        if set(value) == {"$eq"}:
            return value["$eq"] == expected
        if set(value) == {"$in"} and isinstance(value["$in"], list):
            return expected in value["$in"]
    return False


def validate_filter(
    raw_filter: Any,
    *,
    fields: tuple[str, ...],
    limits: MongoLimits,
    service: str,
    environment: str,
) -> dict[str, Any]:
    """Validate a caller filter and return the effective scope-enforced filter."""

    user_filter = _FilterValidator(fields, limits).validate(raw_filter)
    expected_scope = {"service": service, "environment": environment}
    for field, expected in expected_scope.items():
        if field in user_filter and not _scope_condition_matches(user_filter[field], expected):
            raise _filter_fault(
                "MONGO_FILTER_SCOPE_DENIED",
                "filter must not widen or contradict the bound service/environment scope",
            )
    effective = dict(user_filter)
    effective.update(expected_scope)
    return effective


# ---------------------------------------------------------------------------
# Result helpers
# ---------------------------------------------------------------------------


def _json_safe(value: Any, depth: int = 0) -> Any:
    """Convert BSON values into strict JSON values without exposing extra fields."""

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return iso_utc(value)
    if depth >= 4:
        return str(value)[:500]
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth + 1) for item in value[:100]]
    if isinstance(value, dict):
        return {str(key): _json_safe(item, depth + 1) for key, item in list(value.items())[:100]}
    return str(value)


def _documents_digest(documents: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        documents, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def _fit_documents(
    base_payload: dict[str, Any],
    documents: list[dict[str, Any]],
    *,
    truncated: bool,
    max_bytes: int,
) -> tuple[list[dict[str, Any]], bool]:
    current = list(documents)
    trimmed = False

    def _size(candidate_documents: list[dict[str, Any]], is_truncated: bool) -> int:
        candidate = {
            **base_payload,
            "documents": candidate_documents,
            "count": len(candidate_documents),
            "truncated": is_truncated,
        }
        encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"), default=str)
        return len(encoded.encode("utf-8"))

    while _size(current, truncated or trimmed) > max_bytes:
        if current:
            current.pop()
            trimmed = True
            continue
        raise ToolFault(
            "MONGO_OUTPUT_TOO_LARGE",
            "MongoDB result cannot fit within the output size limit",
            category=CATEGORY_FAILED,
        )
    return current, truncated or trimmed


def _create_client(config: MongoSourceConfig) -> Any:
    """Create a Motor client with bounded selection/connect/socket timeouts."""

    return AsyncIOMotorClient(
        config.uri,
        serverSelectionTimeoutMS=config.server_selection_timeout_ms,
        connectTimeoutMS=config.server_selection_timeout_ms,
        socketTimeoutMS=max(config.max_time_ms, config.server_selection_timeout_ms),
        maxPoolSize=1,
        appname="alert-triage-mongo-readonly",
        retryWrites=False,
    )


# ---------------------------------------------------------------------------
# Read-only MongoDB backend
# ---------------------------------------------------------------------------


class MongoReadOnlyBackend:
    def __init__(
        self,
        config: MongoSourceConfig,
        *,
        clock: Callable[[], datetime] = now_utc,
        client_factory: Callable[[MongoSourceConfig], Any] | None = None,
    ) -> None:
        self._config = config
        self._clock = clock
        self._client_factory = client_factory or _create_client

    @property
    def config(self) -> MongoSourceConfig:
        return self._config

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(UTC)

    def _validate_arguments(self, arguments: dict[str, Any]) -> tuple[str, str, str, dict[str, Any], int]:
        limits = self._config.limits
        allowed = {"service", "environment", "dataset", "filter", "limit"}
        if any(key not in allowed for key in arguments):
            raise ToolFault(
                "MONGO_UNSUPPORTED_ARGUMENT",
                "request contains an unsupported argument",
                category=CATEGORY_INVALID_ARGUMENTS,
            )
        service = strict_str(arguments.get("service"), field="service", minimum=1, maximum=64)
        if not _SERVICE_PATTERN.fullmatch(service):
            raise _filter_fault("MONGO_INVALID_ARGUMENT", "service contains unsupported characters")
        environment = strict_str(arguments.get("environment"), field="environment", minimum=1, maximum=32)
        if not _ENVIRONMENT_PATTERN.fullmatch(environment):
            raise _filter_fault("MONGO_INVALID_ARGUMENT", "environment contains unsupported characters")
        dataset = strict_str(arguments.get("dataset"), field="dataset", minimum=1, maximum=64)
        raw_filter = arguments.get("filter")
        if not isinstance(raw_filter, dict):
            raise _filter_fault("MONGO_INVALID_FILTER", "filter must be an object")
        limit = strict_int(
            arguments.get("limit", limits.default),
            field="limit",
            minimum=1,
            maximum=limits.maximum,
        )
        return service, environment, dataset, raw_filter, limit

    def _resolve_dataset(self, service: str, environment: str, dataset: str) -> MongoDatasetConfig:
        environments = self._config.datasets.get(service)
        if environments is None:
            raise _filter_fault(
                "MONGO_UNKNOWN_SCOPE", "service/environment is not in the read-only dataset whitelist"
            )
        collections = environments.get(environment)
        if collections is None:
            raise _filter_fault(
                "MONGO_UNKNOWN_SCOPE", "service/environment is not in the read-only dataset whitelist"
            )
        dataset_config = collections.get(dataset)
        if dataset_config is None:
            raise _filter_fault("MONGO_UNKNOWN_DATASET", "dataset is not in the read-only whitelist")
        return dataset_config

    async def query(self, arguments: dict[str, Any]) -> dict[str, Any]:
        service, environment, dataset, raw_filter, limit = self._validate_arguments(arguments)
        dataset_config = self._resolve_dataset(service, environment, dataset)
        # Validate the filter before touching configuration/connection state so a dangerous
        # filter is always rejected with an argument error, independent of connectivity.
        effective_filter = validate_filter(
            raw_filter,
            fields=dataset_config.fields,
            limits=self._config.limits,
            service=service,
            environment=environment,
        )
        if not self._config.uri:
            raise ToolFault(
                "MONGO_NOT_CONFIGURED",
                "MongoDB read-only source is not configured (no URI)",
                category=CATEGORY_NOT_CONFIGURED,
            )
        projection = {field: 1 for field in dataset_config.fields}
        # MongoDB includes ``_id`` by default even for inclusion projections; exclude it unless
        # the configuration explicitly whitelists it.
        projection.setdefault("_id", 0)
        now = self._now()
        config = self._config
        total_timeout = (
            config.server_selection_timeout_ms + config.max_time_ms
        ) / 1000.0 + _TOTAL_TIMEOUT_GRACE_SECONDS
        client: Any = None
        try:
            client = self._client_factory(config)
            async with asyncio.timeout(total_timeout):
                collection = client[dataset_config.database][dataset_config.name]
                cursor = (
                    collection.find(effective_filter, projection)
                    .limit(limit + 1)
                    .max_time_ms(config.max_time_ms)
                )
                raw_documents = await cursor.to_list(length=limit + 1)
        except ToolFault:
            raise
        except (InvalidURI, MongoConfigurationError) as exc:
            logger.warning("mongo client configuration is invalid: %s", type(exc).__name__)
            raise ToolFault(
                "MONGO_NOT_CONFIGURED",
                "MongoDB read-only connection is misconfigured",
                category=CATEGORY_NOT_CONFIGURED,
            ) from exc
        except (ExecutionTimeout, NetworkTimeout, TimeoutError) as exc:
            logger.warning("mongo query timed out: %s", type(exc).__name__)
            raise ToolFault("MONGO_TIMEOUT", "MongoDB query timed out", category=CATEGORY_TIMEOUT) from exc
        except ServerSelectionTimeoutError as exc:
            logger.warning("mongo server selection failed: %s", type(exc).__name__)
            raise ToolFault(
                "MONGO_UNAVAILABLE", "MongoDB is unavailable", category=CATEGORY_UNAVAILABLE
            ) from exc
        except ConnectionFailure as exc:
            logger.warning("mongo connection failed: %s", type(exc).__name__)
            raise ToolFault(
                "MONGO_UNAVAILABLE", "MongoDB is unavailable", category=CATEGORY_UNAVAILABLE
            ) from exc
        except OperationFailure as exc:
            logger.warning("mongo operation failed: %s", type(exc).__name__)
            raise ToolFault(
                "MONGO_UPSTREAM_ERROR",
                "MongoDB rejected the read-only query",
                category=CATEGORY_UPSTREAM,
            ) from exc
        except PyMongoError as exc:
            logger.warning("mongo driver error: %s", type(exc).__name__)
            raise ToolFault(
                "MONGO_UPSTREAM_ERROR", "MongoDB read failed", category=CATEGORY_UPSTREAM
            ) from exc
        finally:
            if client is not None:
                close = getattr(client, "close", None)
                if callable(close):
                    with suppress(Exception):
                        close()

        if not isinstance(raw_documents, list):
            raise ToolFault(
                "MONGO_INVALID_RESPONSE",
                "MongoDB driver returned an unexpected result",
                category=CATEGORY_UPSTREAM,
            )
        truncated = len(raw_documents) > limit
        documents: list[dict[str, Any]] = []
        for raw_document in raw_documents[:limit]:
            if not isinstance(raw_document, dict):
                raise ToolFault(
                    "MONGO_INVALID_RESPONSE",
                    "MongoDB driver returned a non-document result",
                    category=CATEGORY_UPSTREAM,
                )
            document: dict[str, Any] = {}
            for field in dataset_config.fields:
                if field in raw_document:
                    document[field] = _json_safe(raw_document[field])
            documents.append(document)

        base_payload: dict[str, Any] = {
            "source_system": "mongo",
            "resource": f"mongo:{service}:{environment}:{dataset}",
            "resource_version": _SHA256_PLACEHOLDER,
            "observed_at": iso_utc(now),
            "is_simulated": False,
            "service": service,
            "environment": environment,
            "dataset": dataset,
            "filter": effective_filter,
            "fields": list(dataset_config.fields),
            "documents": [],
            "count": 0,
            "limit": limit,
            "truncated": False,
        }
        fitted, final_truncated = _fit_documents(
            base_payload, documents, truncated=truncated, max_bytes=MAX_OUTPUT_BYTES
        )
        payload = {
            **base_payload,
            "resource_version": _documents_digest(fitted),
            "documents": fitted,
            "count": len(fitted),
            "truncated": final_truncated,
        }
        logger.info(
            "mongo.query service=%s environment=%s dataset=%s limit=%s documents=%s truncated=%s",
            service,
            environment,
            dataset,
            limit,
            len(fitted),
            final_truncated,
        )
        return payload

    async def dispatch(self, remote_tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if remote_tool != "query":
            raise ToolFault("MONGO_UNKNOWN_TOOL", "unknown mongo tool", category=CATEGORY_INVALID_ARGUMENTS)
        if not isinstance(arguments, dict):
            raise ToolFault(
                "INVALID_ARGUMENTS",
                "arguments must be an object",
                category=CATEGORY_INVALID_ARGUMENTS,
            )
        return await self.query(arguments)


# ---------------------------------------------------------------------------
# MCP wiring
# ---------------------------------------------------------------------------


def _tool_definitions(config: MongoSourceConfig) -> list[Tool]:
    limits = config.limits
    return [
        readonly_tool(
            "query",
            (
                "Read-only find against a whitelisted MongoDB dataset (collection) for a bound "
                "service and environment. Only whitelisted fields and read-only filter operators "
                "(comparison, membership, $exists, $and/$or/$nor/$not) are accepted; write or "
                "aggregation/JavaScript operators are rejected. Results are projection-limited, "
                "bounded and untrusted data."
            ),
            json_object_schema(
                {
                    "service": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "enum": config.services(),
                    },
                    "environment": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 32,
                        "enum": config.environments(),
                    },
                    "dataset": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "enum": config.dataset_names(),
                        "description": (
                            "Whitelisted dataset/collection name for this service and environment."
                        ),
                    },
                    "filter": {
                        "type": "object",
                        "description": (
                            "Read-only MongoDB filter object. Keys must be whitelisted fields or "
                            "$and/$or/$nor; field operators are limited to $eq/$ne/$gt/$gte/$lt/"
                            "$lte/$in/$nin/$exists/$not. service/environment must match the bound "
                            "arguments; $out/$merge/$where/$expr/$function and other operators are "
                            "rejected."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": limits.maximum,
                        "default": limits.default,
                    },
                },
                ["service", "environment", "dataset", "filter"],
            ),
        )
    ]


def create_server(config: MongoSourceConfig, *, backend: MongoReadOnlyBackend | None = None) -> Any:
    server = build_server(
        "mongo-readonly",
        "Read-only MongoDB find over whitelisted datasets/fields with allowlisted filters. Never "
        "accepts a URI, collection name, projection or write/aggregation operation.",
    )
    active_backend = backend or MongoReadOnlyBackend(config)

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return _tool_definitions(config)

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
        if not isinstance(arguments, dict):
            return error_result(
                ToolFault(
                    "INVALID_ARGUMENTS",
                    "arguments must be an object",
                    category=CATEGORY_INVALID_ARGUMENTS,
                )
            )
        try:
            payload = await active_backend.dispatch(name, arguments)
            return success_result(payload)
        except ToolFault as fault:
            logger.info("mongo tool=%s rejected code=%s", name, fault.code)
            return error_result(fault)
        except Exception:  # noqa: BLE001 - never leak raw exception details to the client
            logger.exception("mongo tool=%s internal error", name)
            return error_result(
                ToolFault("MONGO_INTERNAL_ERROR", "internal mongo tool error", category=CATEGORY_FAILED)
            )

    return server


def main() -> None:
    configure_logging()
    logging.getLogger("pymongo").setLevel(logging.WARNING)
    logging.getLogger("motor").setLevel(logging.WARNING)
    config_path = parse_config_path("mongo.yaml")
    try:
        config = load_mongo_config(config_path)
    except (ServerConfigError, ValueError, OSError) as exc:
        logger.error("mongo server configuration error: %s", exc)
        raise SystemExit(2) from exc
    server = create_server(config)
    with suppress(KeyboardInterrupt):
        asyncio.run(run_stdio(server))


if __name__ == "__main__":
    main()
