from __future__ import annotations

from typing import Any

import pytest

from app.mcp_servers._common import ToolFault
from app.mcp_servers.mongo_server import MongoLimits, validate_filter

FIELDS = ("service", "environment", "timestamp", "active", "waiting", "max_connections")
LIMITS = MongoLimits(
    default=20,
    maximum=50,
    max_filter_depth=8,
    max_filter_keys=30,
    max_string_chars=300,
)
SERVICE = "payment-service"
ENVIRONMENT = "production"


def validate(raw_filter: Any, *, limits: MongoLimits = LIMITS) -> dict[str, Any]:
    return validate_filter(
        raw_filter,
        fields=FIELDS,
        limits=limits,
        service=SERVICE,
        environment=ENVIRONMENT,
    )


def _nested(depth: int) -> dict[str, Any]:
    node: dict[str, Any] = {"active": {"$gt": 1}}
    for _ in range(depth):
        node = {"$and": [node]}
    return node


# ---------------------------------------------------------------------------
# Valid filters (and the mandatory scope conjunction)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_filter",
    [
        {},
        {"active": 5},
        {"active": 2.5},
        {"active": None},
        {"active": True},
        {"active": {"$gte": 2, "$lt": 9}},
        {"active": {"$ne": 0}, "waiting": {"$lte": 3.5}},
        {"service": {"$eq": SERVICE}, "environment": {"$eq": ENVIRONMENT}},
        {"service": {"$in": [SERVICE, "order-service"]}},
        {"environment": {"$in": [ENVIRONMENT]}},
        {"active": {"$in": []}},
        {"active": {"$nin": [1, 2, 3]}},
        {"timestamp": {"$exists": True}},
        {"max_connections": {"$not": {"$gt": 100}}},
        {"max_connections": {"$not": {"$in": [10, 20]}}},
        {"$or": [{"active": {"$gt": 1}}, {"waiting": {"$lte": 0}}]},
        {"$and": [{"$nor": [{"max_connections": {"$exists": False}}]}]},
        {"active": {"$gt": 1}, "$or": [{"waiting": {"$gte": 0}}, {"active": 2}]},
        {"active": {"$not": {"$gt": 10}}},
        {"$or": [{"service": "order-service"}, {"active": {"$gt": 1}}]},
        {"$and": [{"service": SERVICE}, {"active": {"$gt": 1}}]},
    ],
)
def test_valid_filters_are_returned_with_enforced_scope(raw_filter: dict[str, Any]) -> None:
    effective = validate(raw_filter)

    assert effective["service"] == SERVICE
    assert effective["environment"] == ENVIRONMENT
    # The caller's original constraints are preserved alongside the enforced scope.
    for key, value in raw_filter.items():
        if key not in ("service", "environment"):
            assert effective[key] == value


def test_scope_overrides_compatible_membership_filters() -> None:
    effective = validate({"service": {"$in": [SERVICE, "order-service"]}})

    assert effective["service"] == SERVICE
    assert effective["environment"] == ENVIRONMENT


def test_scope_is_conjoined_with_top_level_or_filter() -> None:
    effective = validate({"$or": [{"service": "order-service"}, {"active": {"$gt": 1}}]})

    assert effective["$or"] == [{"service": "order-service"}, {"active": {"$gt": 1}}]
    assert effective["service"] == SERVICE
    assert effective["environment"] == ENVIRONMENT


@pytest.mark.parametrize(
    "raw_filter",
    [
        {"service": "order-service"},
        {"environment": "staging"},
        {"service": {"$eq": "order-service"}},
        {"service": {"$ne": SERVICE}},
        {"environment": {"$in": ["staging"]}},
        {"service": {"$nin": ["x"]}},
        {"service": "Payment-Service"},
        {"service": {"$gt": ""}},
    ],
)
def test_filters_that_widen_or_contradict_scope_are_rejected(raw_filter: dict[str, Any]) -> None:
    with pytest.raises(ToolFault) as exc_info:
        validate(raw_filter)

    assert exc_info.value.code == "MONGO_FILTER_SCOPE_DENIED"
    assert exc_info.value.category == "invalid_arguments"


# ---------------------------------------------------------------------------
# Dangerous / disallowed operators
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_filter",
    [
        {"$out": "evil"},
        {"$merge": {"into": "evil"}},
        {"$where": "this.active > 0"},
        {"$expr": {"$gt": ["$active", 1]}},
        {"$lookup": {"from": "secrets"}},
        {"$unionWith": "secrets"},
        {"$graphLookup": {}},
        {"$function": {"body": "function(){}"}},
        {"$accumulator": {}},
        {"$jsonSchema": {}},
        {"$text": {"$search": "x"}},
        {"$regex": ".*"},
        {"$comment": "x"},
        {"active": {"$out": "evil"}},
        {"active": {"$merge": "evil"}},
        {"active": {"$where": "this.active > 0"}},
        {"active": {"$function": {}}},
        {"active": {"$expr": 1}},
        {"active": {"$lookup": 1}},
        {"active": {"$regex": ".*"}},
        {"active": {"$options": "i"}},
        {"active": {"$mod": [2, 0]}},
        {"active": {"$elemMatch": {"$gt": 1}}},
        {"active": {"$size": 2}},
        {"active": {"$type": "string"}},
        {"$and": [{"$where": "x"}]},
        {"$or": [{"active": {"$expr": 1}}]},
        {"$nor": [{"$out": "evil"}]},
        {"active": {"$not": {"$where": "x"}}},
        {"active": {"$not": {"$out": "evil"}}},
    ],
)
def test_write_and_expression_operators_are_denied(raw_filter: dict[str, Any]) -> None:
    with pytest.raises(ToolFault) as exc_info:
        validate(raw_filter)

    assert exc_info.value.code == "MONGO_FILTER_DENIED"
    assert exc_info.value.category == "invalid_arguments"


@pytest.mark.parametrize(
    "raw_filter",
    [
        {"secret": "x"},
        {"_id": {"$ne": None}},
        {"payload.token": "x"},
        {"active.$gt": 1},
        {"$and": [{"secret": "x"}]},
        {"$or": [{"active": 1}, {"nope": 2}]},
        {"$nor": [{"secret": {"$exists": True}}]},
    ],
)
def test_fields_outside_the_whitelist_are_denied(raw_filter: dict[str, Any]) -> None:
    with pytest.raises(ToolFault) as exc_info:
        validate(raw_filter)

    assert exc_info.value.code == "MONGO_FILTER_FIELD_DENIED"
    assert exc_info.value.category == "invalid_arguments"


# ---------------------------------------------------------------------------
# Structural bounds
# ---------------------------------------------------------------------------


def test_depth_limit_allows_the_configured_depth_and_rejects_one_more() -> None:
    allowed = validate(_nested(6))
    assert allowed["service"] == SERVICE

    with pytest.raises(ToolFault) as exc_info:
        validate(_nested(7))
    assert exc_info.value.code == "MONGO_FILTER_TOO_DEEP"


def test_deeply_nested_lists_are_bounded_without_recursion_errors() -> None:
    nested: Any = 1
    for _ in range(30):
        nested = [nested]

    with pytest.raises(ToolFault) as exc_info:
        validate({"active": nested})

    assert exc_info.value.code == "MONGO_FILTER_TOO_DEEP"


def test_key_count_limit_is_enforced() -> None:
    allowed = validate({"$or": [{"active": index} for index in range(29)]})
    assert allowed["service"] == SERVICE

    with pytest.raises(ToolFault) as exc_info:
        validate({"$or": [{"active": index} for index in range(30)]})
    assert exc_info.value.code == "MONGO_FILTER_TOO_MANY_KEYS"


def test_list_length_limit_is_enforced() -> None:
    validate({"active": {"$in": list(range(30))}})

    with pytest.raises(ToolFault) as exc_info:
        validate({"active": {"$in": list(range(31))}})
    assert exc_info.value.code == "MONGO_FILTER_TOO_MANY_KEYS"


def test_string_length_limit_is_enforced_for_values_and_keys() -> None:
    validate({"active": "x" * 300})
    validate({"active": {"$in": ["x" * 300]}})

    for raw_filter in (
        {"active": "x" * 301},
        {"active": {"$in": ["x" * 301]}},
        {"active": {"$eq": "x" * 301}},
        {"x" * 301: 1},
    ):
        with pytest.raises(ToolFault) as exc_info:
            validate(raw_filter)
        assert exc_info.value.code == "MONGO_FILTER_VALUE_TOO_LONG"


# ---------------------------------------------------------------------------
# Malformed filters
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_filter",
    [
        None,
        1,
        "active",
        ["active"],
        {"$and": []},
        {"$or": "active"},
        {"$and": [1]},
        {"$nor": [["active"]]},
        {"active": {}},
        {"active": {"$in": "x"}},
        {"active": {"$in": [{"$gt": 1}]}},
        {"active": {"$in": [[1, 2]]}},
        {"active": {"$exists": 1}},
        {"active": {"$exists": "true"}},
        {"active": {"$not": {}}},
        {"active": {"$not": {"$gt": 1}, "$lt": 5}},
        {"active": {"$not": {"$not": {"$gt": 1}}}},
        {"active": {"$gt": {"$gt": 1}}},
        {"active": {"$eq": ["a"]}},
        {"active": {"$eq": {"a": 1}}},
        {"active": [1, 2]},
        {"active": {"$gt": float("nan")}},
        {"active": {"$gt": float("inf")}},
        {"active": {"$in": [float("nan")]}},
        {"active": "bad\x00value"},
        {"bad\x00field": 1},
    ],
)
def test_malformed_filters_are_rejected(raw_filter: Any) -> None:
    with pytest.raises(ToolFault) as exc_info:
        validate(raw_filter)

    assert exc_info.value.code in {"MONGO_INVALID_FILTER", "MONGO_FILTER_DENIED"}
    assert exc_info.value.category == "invalid_arguments"


def test_boolean_and_numeric_edge_cases_are_handled_explicitly() -> None:
    # Booleans are valid scalar values (not silently coerced); NaN/Infinity are not.
    validate({"active": {"$in": [True, False, 0, 1]}})
    validate({"active": {"$gte": -5.25}})
    with pytest.raises(ToolFault) as exc_info:
        validate({"active": {"$eq": float("-inf")}})
    assert exc_info.value.code == "MONGO_INVALID_FILTER"
