from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from mongomock_motor import AsyncMongoMockClient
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

from app.mcp_servers import mongo_server
from app.mcp_servers._common import PROJECT_ROOT, ServerConfigError, ToolFault
from app.mcp_servers.mongo_server import (
    MongoLimits,
    MongoReadOnlyBackend,
    MongoSourceConfig,
    _fit_documents,
    _json_safe,
    create_server,
    parse_mongo_config,
)
from tests.mcp.helpers import call_tool, decode_error, decode_success, list_tools

NOW = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
SECRET_URI = "mongodb://readonly:super-secret-db-password@mongo.test:27017/readonly?authSource=admin"
FIELDS = ["service", "environment", "timestamp", "active", "waiting", "max_connections"]


def _raw_config() -> dict[str, Any]:
    dataset = {"database": "payments_readonly", "collections": {"connection_stats": list(FIELDS)}}
    return {
        "version": "1.0.0",
        "uri": SECRET_URI,
        "server_selection_timeout_ms": 100,
        "max_time_ms": 200,
        "datasets": {
            "payment-service": {"production": copy.deepcopy(dataset)},
            "order-service": {
                "production": {
                    "database": "orders_readonly",
                    "collections": {"connection_stats": list(FIELDS)},
                }
            },
        },
        "limits": {
            "default": 2,
            "maximum": 3,
            "max_filter_depth": 4,
            "max_filter_keys": 6,
            "max_string_chars": 40,
        },
    }


def make_config() -> MongoSourceConfig:
    return parse_mongo_config(_raw_config())


def _timestamp(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 19, hour, minute, 0, tzinfo=UTC)


def _doc(
    *,
    service: str = "payment-service",
    environment: str = "production",
    timestamp: datetime | None = None,
    active: int = 5,
    waiting: int = 0,
    max_connections: int = 100,
    **extra: Any,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "_id": "mongo-object-id-that-must-not-leak",
        "secret": "do-not-return-this-field",
        "service": service,
        "environment": environment,
        "timestamp": timestamp or _timestamp(9, 59),
        "active": active,
        "waiting": waiting,
        "max_connections": max_connections,
    }
    doc.update(extra)
    return doc


class FakeCursor:
    def __init__(
        self, driver: FakeDriver, docs: list[dict[str, Any]], *, error: BaseException | None, delay: float
    ) -> None:
        self._driver = driver
        self._docs = docs
        self._error = error
        self._delay = delay

    def limit(self, value: int) -> FakeCursor:
        self._driver.log.append(("limit", value))
        return self

    def max_time_ms(self, value: int) -> FakeCursor:
        self._driver.log.append(("max_time_ms", value))
        return self

    async def to_list(self, length: int) -> list[dict[str, Any]]:
        self._driver.log.append(("to_list", length))
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, driver: FakeDriver) -> None:
        self._driver = driver

    def find(self, filter: dict[str, Any], projection: dict[str, int]) -> FakeCursor:
        self._driver.log.append(("find", copy.deepcopy(filter), copy.deepcopy(projection)))
        return FakeCursor(self._driver, self._driver.docs, error=self._driver.error, delay=self._driver.delay)


class FakeDatabase:
    def __init__(self, driver: FakeDriver, name: str) -> None:
        self._driver = driver
        self._name = name

    def __getitem__(self, name: str) -> FakeCollection:
        self._driver.log.append(("collection", self._name, name))
        return FakeCollection(self._driver)


class FakeDriver:
    def __init__(
        self, docs: list[dict[str, Any]], *, error: BaseException | None = None, delay: float = 0.0
    ) -> None:
        self.docs = docs
        self.error = error
        self.delay = delay
        self.log: list[tuple[Any, ...]] = []
        self.closed = False

    def __getitem__(self, name: str) -> FakeDatabase:
        self.log.append(("database", name))
        return FakeDatabase(self, name)

    def close(self) -> None:
        self.closed = True
        self.log.append(("close",))


def _make_backend(
    docs: list[dict[str, Any]] | None = None,
    *,
    error: BaseException | None = None,
    delay: float = 0.0,
    config: MongoSourceConfig | None = None,
) -> tuple[MongoReadOnlyBackend, FakeDriver, list[MongoSourceConfig]]:
    driver = FakeDriver(docs or [], error=error, delay=delay)
    factory_calls: list[MongoSourceConfig] = []

    def factory(cfg: MongoSourceConfig) -> FakeDriver:
        factory_calls.append(cfg)
        return driver

    backend = MongoReadOnlyBackend(config or make_config(), clock=lambda: NOW, client_factory=factory)
    return backend, driver, factory_calls


def _query_args(**overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "service": "payment-service",
        "environment": "production",
        "dataset": "connection_stats",
        "filter": {},
    }
    args.update(overrides)
    return args


async def _query_fault(backend: MongoReadOnlyBackend, arguments: dict[str, Any]) -> ToolFault:
    with pytest.raises(ToolFault) as exc_info:
        await backend.query(arguments)
    return exc_info.value


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_checked_in_mongo_yaml_matches_expected_contract() -> None:
    raw = yaml.safe_load((PROJECT_ROOT / "config" / "sources" / "mongo.yaml").read_text(encoding="utf-8"))
    raw["uri"] = ""
    config = parse_mongo_config(raw)

    assert config.version == "1.0.0"
    assert config.services() == ["checkout-service", "order-service", "payment-service"]
    for service in config.services():
        dataset = config.datasets[service]["production"]["connection_stats"]
        assert dataset.name == "connection_stats"
        assert dataset.database.endswith("_readonly")
        assert dataset.fields == tuple(FIELDS)
    assert config.limits == MongoLimits(
        default=20, maximum=50, max_filter_depth=8, max_filter_keys=30, max_string_chars=300
    )
    assert config.server_selection_timeout_ms == 3000
    assert config.max_time_ms == 5000
    assert config.uri == ""


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.update({"uri": "http://mongo.test"}),
        lambda raw: raw.update({"uri": "mongodb://user:pass@host\nX: 1"}),
        lambda raw: raw.update({"server_selection_timeout_ms": 0}),
        lambda raw: raw.update({"max_time_ms": 60001}),
        lambda raw: raw.update({"datasets": {}}),
        lambda raw: raw["datasets"].update({"Bad Service": {}}),
        lambda raw: raw["datasets"]["payment-service"]["production"].update({"database": "bad;drop"}),
        lambda raw: raw["datasets"]["payment-service"]["production"].update({"collections": {}}),
        lambda raw: raw["datasets"]["payment-service"]["production"]["collections"].update(
            {"connection_stats": []}
        ),
        lambda raw: raw["datasets"]["payment-service"]["production"]["collections"].update(
            {"connection_stats": ["good", "bad.field"]}
        ),
        lambda raw: raw["datasets"]["payment-service"]["production"]["collections"].update(
            {"connection_stats": ["active", "active"]}
        ),
        lambda raw: raw["datasets"]["payment-service"]["production"]["collections"].update(
            {"$where": ["active"]}
        ),
        lambda raw: raw["limits"].update({"default": 10, "maximum": 5}),
        lambda raw: raw["limits"].update({"max_filter_depth": 0}),
    ],
)
def test_parse_rejects_unsafe_or_malformed_configuration(mutate: Any) -> None:
    raw = _raw_config()
    mutate(raw)
    with pytest.raises(ServerConfigError):
        parse_mongo_config(raw)


# ---------------------------------------------------------------------------
# Successful query
# ---------------------------------------------------------------------------


async def test_query_uses_fixed_find_projection_limits_and_scope() -> None:
    docs = [
        _doc(active=7, waiting=1, timestamp=_timestamp(9, 59)),
        _doc(active=5, waiting=2, timestamp=_timestamp(9, 58)),
        _doc(active=1, waiting=0, timestamp=_timestamp(9, 57)),
    ]
    backend, driver, factory_calls = _make_backend(docs)

    payload = await backend.query(_query_args(filter={"active": {"$gte": 5}}))

    assert factory_calls == [backend.config]
    assert driver.closed is True
    find_calls = [item for item in driver.log if item[0] == "find"]
    assert len(find_calls) == 1
    _tag, executed_filter, projection = find_calls[0]
    assert executed_filter == {
        "active": {"$gte": 5},
        "service": "payment-service",
        "environment": "production",
    }
    expected_projection = {field: 1 for field in FIELDS}
    expected_projection["_id"] = 0
    assert projection == expected_projection
    assert "_id" not in [field for field in projection if projection[field] == 1]
    assert ("database", "payments_readonly") in driver.log
    assert ("collection", "payments_readonly", "connection_stats") in driver.log
    assert ("limit", 3) in driver.log
    assert ("max_time_ms", 200) in driver.log
    assert ("to_list", 3) in driver.log
    assert ("close",) in driver.log

    assert payload["source_system"] == "mongo"
    assert payload["resource"] == "mongo:payment-service:production:connection_stats"
    assert payload["resource_version"] == mongo_server._documents_digest(payload["documents"])
    assert payload["resource_version"].startswith("sha256:")
    assert payload["observed_at"] == "2026-12-19T10:00:00Z"
    assert payload["is_simulated"] is False
    assert payload["service"] == "payment-service"
    assert payload["environment"] == "production"
    assert payload["dataset"] == "connection_stats"
    assert payload["filter"] == executed_filter
    assert payload["fields"] == FIELDS
    assert payload["limit"] == 2
    assert payload["count"] == 2
    assert payload["truncated"] is True
    assert [document["active"] for document in payload["documents"]] == [7, 5]
    assert payload["documents"][0]["timestamp"] == "2026-12-19T09:59:00Z"
    for document in payload["documents"]:
        assert set(document) <= set(FIELDS)
        assert "_id" not in document
        assert "secret" not in document
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "do-not-return-this-field" not in serialized
    assert "super-secret-db-password" not in serialized
    assert "mongo.test" not in serialized
    assert "mongo-object-id" not in serialized


async def test_query_fewer_documents_than_limit_is_not_truncated() -> None:
    docs = [_doc(active=7), _doc(active=5)]
    backend, driver, _calls = _make_backend(docs)

    payload = await backend.query(_query_args(limit=2))

    assert payload["count"] == 2
    assert payload["truncated"] is False
    assert ("limit", 3) in driver.log
    assert ("to_list", 3) in driver.log

    payload_one = await (_make_backend(docs)[0]).query(_query_args(limit=1))
    assert payload_one["count"] == 1
    assert payload_one["limit"] == 1
    assert payload_one["truncated"] is True


async def test_query_default_limit_and_empty_result() -> None:
    backend, driver, _calls = _make_backend([])

    payload = await backend.query(_query_args())

    assert payload["documents"] == []
    assert payload["count"] == 0
    assert payload["limit"] == 2
    assert payload["truncated"] is False
    assert ("limit", 3) in driver.log
    assert payload["resource_version"] == mongo_server._documents_digest([])


@pytest.mark.parametrize(
    ("service", "expected_database", "resource"),
    [
        ("payment-service", "payments_readonly", "mongo:payment-service:production:connection_stats"),
        ("order-service", "orders_readonly", "mongo:order-service:production:connection_stats"),
    ],
)
async def test_service_selects_only_its_configured_database(
    service: str, expected_database: str, resource: str
) -> None:
    backend, driver, _calls = _make_backend([])

    payload = await backend.query(_query_args(service=service))

    assert ("database", expected_database) in driver.log
    assert payload["resource"] == resource
    assert payload["filter"]["service"] == service


async def test_query_runs_through_a_real_motor_compatible_cursor_chain() -> None:
    """Exercise ``find().limit().max_time_ms().to_list()`` without a real MongoDB server."""

    client = AsyncMongoMockClient(tz_aware=True)
    collection = client["payments_readonly"]["connection_stats"]
    await collection.insert_many(
        [
            _doc(active=7, waiting=1, timestamp=_timestamp(9, 59), _id="id-7"),
            _doc(active=5, waiting=2, timestamp=_timestamp(9, 58), _id="id-5"),
            _doc(active=1, waiting=0, timestamp=_timestamp(9, 57), _id="id-1"),
            _doc(
                service="order-service",
                active=9,
                timestamp=_timestamp(9, 59),
                _id="id-order",
            ),
        ]
    )
    backend = MongoReadOnlyBackend(make_config(), clock=lambda: NOW, client_factory=lambda _cfg: client)

    payload = await backend.query(_query_args(filter={"active": {"$gte": 5}}))

    assert payload["count"] == 2
    assert payload["truncated"] is False
    assert [document["active"] for document in payload["documents"]] == [7, 5]
    assert payload["documents"][0]["timestamp"] == "2026-12-19T09:59:00Z"
    for document in payload["documents"]:
        assert set(document) == set(FIELDS)
        assert "_id" not in document
        assert "secret" not in document
        assert document["service"] == "payment-service"


def test_json_safe_normalises_bson_like_values() -> None:
    class Opaque:
        def __str__(self) -> str:
            return "opaque-value"

    assert _json_safe(None) is None
    assert _json_safe(True) is True
    assert _json_safe(3) == 3
    assert _json_safe(2.5) == 2.5
    assert _json_safe("text") == "text"
    assert _json_safe(float("nan")) == "nan"
    assert _json_safe(float("inf")) == "inf"
    assert _json_safe(_timestamp(9, 59)) == "2026-12-19T09:59:00Z"
    assert _json_safe(datetime(2026, 12, 19, 9, 59)) == "2026-12-19T09:59:00Z"
    assert _json_safe(Opaque()) == "opaque-value"
    nested = _json_safe({"when": _timestamp(9, 59), "values": [1, {"deep": (2, 3)}]})
    assert nested == {"when": "2026-12-19T09:59:00Z", "values": [1, {"deep": [2, 3]}]}


# ---------------------------------------------------------------------------
# Validation before any database call
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "expected_code"),
    [
        ({"service": "unknown-service"}, "MONGO_UNKNOWN_SCOPE"),
        ({"environment": "staging"}, "MONGO_UNKNOWN_SCOPE"),
        ({"dataset": "secret_collection"}, "MONGO_UNKNOWN_DATASET"),
        ({"dataset": "connection_stats; db.dropDatabase()"}, "MONGO_UNKNOWN_DATASET"),
        ({"filter": {"$where": "this.active > 0"}}, "MONGO_FILTER_DENIED"),
        ({"filter": {"$out": "evil"}}, "MONGO_FILTER_DENIED"),
        ({"filter": {"$merge": "evil"}}, "MONGO_FILTER_DENIED"),
        ({"filter": {"active": {"$expr": 1}}}, "MONGO_FILTER_DENIED"),
        ({"filter": {"secret": 1}}, "MONGO_FILTER_FIELD_DENIED"),
        ({"filter": {"_id": {"$ne": None}}}, "MONGO_FILTER_FIELD_DENIED"),
        ({"filter": {"service": "order-service"}}, "MONGO_FILTER_SCOPE_DENIED"),
        ({"filter": {"environment": "staging"}}, "MONGO_FILTER_SCOPE_DENIED"),
        ({"filter": []}, "MONGO_INVALID_FILTER"),
        ({"filter": None}, "MONGO_INVALID_FILTER"),
        ({"filter": {"active": {"$in": "not-a-list"}}}, "MONGO_INVALID_FILTER"),
        ({"limit": 4}, "ARGUMENT_OUT_OF_RANGE"),
        ({"limit": 0}, "ARGUMENT_OUT_OF_RANGE"),
        ({"limit": True}, "INVALID_ARGUMENT_TYPE"),
        ({"limit": 1.0}, "INVALID_ARGUMENT_TYPE"),
        ({"service": 1}, "INVALID_ARGUMENT_TYPE"),
        ({"service": "bad service"}, "MONGO_INVALID_ARGUMENT"),
        ({"environment": "bad env"}, "MONGO_INVALID_ARGUMENT"),
        ({"projection": {"secret": 1}}, "MONGO_UNSUPPORTED_ARGUMENT"),
        ({"collection": "other"}, "MONGO_UNSUPPORTED_ARGUMENT"),
    ],
)
async def test_invalid_arguments_and_filters_never_reach_mongodb(
    overrides: dict[str, Any], expected_code: str
) -> None:
    backend, driver, factory_calls = _make_backend([])
    arguments = _query_args()
    arguments.update(overrides)

    fault = await _query_fault(backend, arguments)

    assert fault.code == expected_code
    assert fault.category == "invalid_arguments"
    assert driver.log == []
    assert factory_calls == []


async def test_missing_filter_is_rejected_before_connecting() -> None:
    backend, driver, factory_calls = _make_backend([])
    arguments = _query_args()
    arguments.pop("filter")

    fault = await _query_fault(backend, arguments)

    assert fault.code == "MONGO_INVALID_FILTER"
    assert driver.log == []
    assert factory_calls == []


async def test_missing_uri_returns_not_configured_without_connecting() -> None:
    config = replace(make_config(), uri="")
    backend, driver, factory_calls = _make_backend([], config=config)

    fault = await _query_fault(backend, _query_args())

    assert fault.code == "MONGO_NOT_CONFIGURED"
    assert fault.category == "not_configured"
    assert driver.log == []
    assert factory_calls == []
    assert "mongodb://" not in fault.message


# ---------------------------------------------------------------------------
# Driver errors and timeouts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error_factory", "expected_code", "expected_category"),
    [
        (lambda: ExecutionTimeout("query exceeded time limit"), "MONGO_TIMEOUT", "timeout"),
        (lambda: NetworkTimeout("network timeout"), "MONGO_TIMEOUT", "timeout"),
        (lambda: ServerSelectionTimeoutError("no server"), "MONGO_UNAVAILABLE", "unavailable"),
        (lambda: ConnectionFailure("connection failed"), "MONGO_UNAVAILABLE", "unavailable"),
        (lambda: OperationFailure("not authorized"), "MONGO_UPSTREAM_ERROR", "upstream_error"),
        (lambda: PyMongoError("driver failure"), "MONGO_UPSTREAM_ERROR", "upstream_error"),
    ],
)
async def test_driver_errors_map_to_structured_faults_without_leaking_details(
    error_factory: Any, expected_code: str, expected_category: str
) -> None:
    backend, driver, _factory_calls = _make_backend([], error=error_factory())

    fault = await _query_fault(backend, _query_args())

    assert fault.code == expected_code
    assert fault.category == expected_category
    assert driver.closed is True
    assert "super-secret-db-password" not in fault.message
    assert "mongo.test" not in fault.message
    assert "mongodb://" not in fault.message


@pytest.mark.parametrize("error_cls", [InvalidURI, MongoConfigurationError])
async def test_invalid_uri_at_client_creation_maps_to_not_configured(error_cls: Any) -> None:
    def factory(_cfg: MongoSourceConfig) -> Any:
        raise error_cls("mongodb://user:super-secret-db-password@bad")

    backend = MongoReadOnlyBackend(make_config(), clock=lambda: NOW, client_factory=factory)
    fault = await _query_fault(backend, _query_args())

    assert fault.code == "MONGO_NOT_CONFIGURED"
    assert fault.category == "not_configured"
    assert "super-secret-db-password" not in fault.message


async def test_wall_clock_timeout_covers_a_slow_driver() -> None:
    config = replace(make_config(), server_selection_timeout_ms=10, max_time_ms=10)
    backend, driver, _factory_calls = _make_backend([], delay=5, config=config)
    started = time.perf_counter()

    fault = await _query_fault(backend, _query_args())

    assert fault.code == "MONGO_TIMEOUT"
    assert fault.category == "timeout"
    assert time.perf_counter() - started < 1.5
    assert driver.closed is True


def test_create_client_sets_read_only_bounded_driver_options(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_client(uri: str, **kwargs: Any) -> Any:
        captured["uri"] = uri
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(mongo_server, "AsyncIOMotorClient", fake_client)
    config = make_config()

    mongo_server._create_client(config)

    assert captured["uri"] == SECRET_URI
    assert captured["serverSelectionTimeoutMS"] == 100
    assert captured["connectTimeoutMS"] == 100
    assert captured["socketTimeoutMS"] == 200
    assert captured["maxPoolSize"] == 1
    assert captured["retryWrites"] is False
    assert captured["appname"] == "alert-triage-mongo-readonly"


# ---------------------------------------------------------------------------
# Output size fitting
# ---------------------------------------------------------------------------


def test_fit_documents_drops_documents_from_the_end() -> None:
    base = {"source_system": "mongo", "resource_version": "sha256:" + "0" * 64}
    documents = [{"active": index, "blob": "x" * 80} for index in range(3)]

    def size(count: int, truncated: bool) -> int:
        candidate = {
            **base,
            "documents": documents[:count],
            "count": count,
            "truncated": truncated,
        }
        return len(json.dumps(candidate, separators=(",", ":")).encode("utf-8"))

    fitted, truncated = _fit_documents(base, documents, truncated=False, max_bytes=size(2, True))
    assert truncated is True
    assert len(fitted) == 2
    assert [doc["active"] for doc in fitted] == [0, 1]

    with pytest.raises(ToolFault) as exc_info:
        _fit_documents(base, documents, truncated=False, max_bytes=10)
    assert exc_info.value.code == "MONGO_OUTPUT_TOO_LARGE"


# ---------------------------------------------------------------------------
# MCP wiring and secret hygiene
# ---------------------------------------------------------------------------


async def test_mcp_tool_schema_and_success_envelope() -> None:
    docs = [_doc(active=7)]
    backend, driver, _factory_calls = _make_backend(docs)
    server = create_server(make_config(), backend=backend)

    tools = await list_tools(server)
    assert [tool.name for tool in tools] == ["query"]
    tool = tools[0]
    assert tool.annotations is not None
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.destructiveHint is False
    assert tool.annotations.idempotentHint is True
    assert tool.annotations.openWorldHint is False
    schema = tool.inputSchema
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["service", "environment", "dataset", "filter"]
    assert schema["properties"]["service"]["enum"] == ["order-service", "payment-service"]
    assert schema["properties"]["environment"]["enum"] == ["production"]
    assert schema["properties"]["dataset"]["enum"] == ["connection_stats"]
    assert schema["properties"]["filter"]["type"] == "object"
    assert schema["properties"]["limit"]["maximum"] == 3

    result = await call_tool(server, "query", _query_args(filter={"active": {"$gte": 7}}))
    payload = decode_success(result)
    assert payload["source_system"] == "mongo"
    assert payload["count"] == 1
    assert payload["documents"][0]["active"] == 7
    assert driver.closed is True


async def test_mcp_error_envelopes_and_unknown_tool() -> None:
    backend, driver, factory_calls = _make_backend([_doc()])
    server = create_server(make_config(), backend=backend)

    result = await call_tool(server, "query", _query_args(filter={"$where": "1 == 1"}))
    error = decode_error(result)
    assert set(error) == {"code", "message", "category"}
    assert error["code"] == "MONGO_FILTER_DENIED"
    assert error["category"] == "invalid_arguments"
    assert "1 == 1" not in json.dumps(error)
    assert factory_calls == []
    assert driver.log == []

    error = decode_error(await call_tool(server, "query", None))
    assert error["code"] == "INVALID_ARGUMENT_TYPE"
    assert error["category"] == "invalid_arguments"

    error = decode_error(await call_tool(server, "delete", _query_args()))
    assert error["code"] == "MONGO_UNKNOWN_TOOL"

    with pytest.raises(ToolFault) as exc_info:
        await backend.dispatch("query", [])  # type: ignore[arg-type]
    assert exc_info.value.code == "INVALID_ARGUMENTS"


async def test_unexpected_driver_exception_becomes_internal_error_without_details() -> None:
    backend, driver, _factory_calls = _make_backend([], error=RuntimeError("secret internal database detail"))
    server = create_server(make_config(), backend=backend)

    result = await call_tool(server, "query", _query_args())
    error = decode_error(result)

    assert error["code"] == "MONGO_INTERNAL_ERROR"
    assert error["category"] == "failed"
    assert "secret internal database detail" not in json.dumps(error)
    assert driver.closed is True


async def test_connection_details_are_not_written_to_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.mcp_servers.mongo_server")
    backend, _driver, _factory_calls = _make_backend([_doc()], error=OperationFailure("auth failed"))

    with pytest.raises(ToolFault):
        await backend.query(_query_args())

    assert "super-secret-db-password" not in caplog.text
    assert "mongodb://" not in caplog.text
    assert "mongo.test" not in caplog.text
