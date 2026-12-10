import json
from datetime import UTC, datetime

import pytest

from mendes_shield.contracts import (
    Accepted,
    AdmissionCommand,
    AdmissionTag,
    CatalogEntry,
    Conflict,
    Duplicate,
    EventError,
    InvalidReason,
    NewEventEligibility,
    Principal,
    QueueFull,
    QuotaExceeded,
    Unavailable,
    UnavailableReason,
    fingerprint,
    parse_event,
    validate_new_event,
)

EVENT = {
    "schema_version": "1",
    "event_id": "123e4567-e89b-42d3-a456-426614174000",
    "occurred_at": "2026-12-10T12:00:00Z",
    "route_id": "123e4567-e89b-42d3-a456-426614174001",
    "method": "GET",
    "status_code": 200,
    "latency_ms": 0,
}


def encoded(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


@pytest.mark.parametrize(
    "field",
    [
        "schema_version",
        "event_id",
        "occurred_at",
        "route_id",
        "method",
        "status_code",
        "latency_ms",
    ],
)
def test_required_fields(field: str) -> None:
    value = EVENT.copy()
    del value[field]
    with pytest.raises(EventError):
        parse_event(encoded(value))


@pytest.mark.parametrize(
    "field",
    [
        "route_template",
        "source_ref",
        "path",
        "query",
        "token",
        "authorization",
        "cookies",
        "ip",
        "user_agent",
    ],
)
def test_forbidden_fields(field: str) -> None:
    with pytest.raises(EventError):
        parse_event(encoded(EVENT | {field: "synthetic"}))


@pytest.mark.parametrize("value", [None, True, 200.0, "200", -1, 300001])
def test_integer_fields_reject_null_coercion_and_out_of_range(value: object) -> None:
    with pytest.raises(EventError):
        parse_event(encoded(EVENT | {"latency_ms": value}))


def test_duplicates_null_unknown_and_non_finite_rejected() -> None:
    with pytest.raises(EventError):
        parse_event(b'{"schema_version":"1","schema_version":"1"}')
    with pytest.raises(EventError):
        parse_event(encoded(EVENT | {"request_bytes": None}))
    with pytest.raises(EventError):
        parse_event(encoded(EVENT | {"edge_action": None}))
    with pytest.raises(EventError):
        parse_event(encoded(EVENT | {"new_field": 1}))
    with pytest.raises(EventError):
        parse_event(b'{"x":NaN}')
    with pytest.raises(EventError):
        parse_event(encoded(EVENT).replace(b'"latency_ms":0', b'"latency_ms":-0'))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status_code", 99),
        ("status_code", 600),
        ("latency_ms", 300001),
        ("request_bytes", 10485761),
        ("response_bytes", 10485761),
        ("request_bytes", []),
        ("response_bytes", {}),
        ("edge_action", "block"),
        ("method", "TRACE"),
        ("event_id", "123E4567-E89B-42D3-A456-426614174000"),
        ("route_id", "123e4567-e89b-12d3-a456-426614174000"),
    ],
)
def test_field_limits_enums_and_identifiers(field: str, value: object) -> None:
    with pytest.raises(EventError):
        parse_event(encoded(EVENT | {field: value}))


def test_valid_optional_field_boundaries_and_body_limit() -> None:
    value = EVENT | {
        "request_bytes": 10_485_760,
        "response_bytes": 10_485_760,
        "edge_action": "unknown",
    }
    assert parse_event(encoded(value)).request_bytes == 10_485_760
    with pytest.raises(EventError, match="payload_too_large"):
        parse_event(b" " * 4097)


def test_parser_rejects_bom_invalid_utf8_and_non_object() -> None:
    for raw in (b"\xef\xbb\xbf{}", b"\xff", b"[]", b"[" * 2000 + b"]" * 2000):
        with pytest.raises(EventError):
            parse_event(raw)
    with pytest.raises(EventError, match="malformed_request"):
        parse_event("not-bytes")  # type: ignore[arg-type]


def test_validation_errors_do_not_include_input_values() -> None:
    sentinel = "personal-secret-synthetic"
    with pytest.raises(EventError) as error:
        parse_event(encoded(EVENT | {"path": sentinel}))
    assert sentinel not in str(error.value)
    assert error.value.code == "invalid_event"


def test_version_uuid_and_time_validation() -> None:
    for changes in (
        {"schema_version": "2"},
        {"event_id": "123e4567-e89b-12d3-a456-426614174000"},
        {"occurred_at": "2026-12-10T12:00:60Z"},
    ):
        with pytest.raises(EventError):
            parse_event(encoded(EVENT | changes))


def test_schema_version_type_is_distinct_from_unsupported_version() -> None:
    with pytest.raises(EventError, match="invalid_event"):
        parse_event(encoded(EVENT | {"schema_version": True}))
    with pytest.raises(EventError, match="unsupported_schema"):
        parse_event(encoded(EVENT | {"schema_version": "2"}))


def test_optional_absence_and_fingerprint_normalization() -> None:
    first = parse_event(encoded(EVENT))
    reordered = encoded(
        {
            "latency_ms": 0,
            "status_code": 200,
            "method": "GET",
            "route_id": "123e4567-e89b-42d3-a456-426614174001",
            "occurred_at": "2026-12-10T12:00:00.0Z",
            "event_id": "123e4567-e89b-42d3-a456-426614174000",
            "schema_version": "1",
        }
    )
    second = parse_event(reordered)
    assert fingerprint(first) == fingerprint(second)
    assert fingerprint(first) == "5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb"
    assert first.request_bytes is None
    assert fingerprint(first) != fingerprint(parse_event(encoded(EVENT | {"request_bytes": 0})))


def test_new_event_catalog_and_time_boundaries() -> None:
    event = parse_event(encoded(EVENT))
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    class FixedClock:
        def now(self) -> datetime:
            return now

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            assert application_id == "app-synthetic"
            return 1, (CatalogEntry(event.route_id, frozenset({"GET"})),)

    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    eligible = validate_new_event(event, principal, Catalog(), FixedClock())
    assert eligible == NewEventEligibility(1, now)
    early = parse_event(encoded(EVENT | {"occurred_at": "2026-12-10T11:55:00Z"}))
    late = parse_event(encoded(EVENT | {"occurred_at": "2026-12-10T12:00:30Z"}))
    assert validate_new_event(early, principal, Catalog(), FixedClock()) == eligible
    assert validate_new_event(late, principal, Catalog(), FixedClock()) == eligible
    stale = parse_event(encoded(EVENT | {"occurred_at": "2026-12-10T11:54:59.999Z"}))
    result = validate_new_event(stale, principal, Catalog(), FixedClock())
    assert result is not None and result.reason is InvalidReason.EVENT_TIME
    future = parse_event(encoded(EVENT | {"occurred_at": "2026-12-10T12:00:30.001Z"}))
    result = validate_new_event(future, principal, Catalog(), FixedClock())
    assert result is not None and result.reason is InvalidReason.EVENT_TIME


def test_domain_tags_are_closed_and_distinguish_quota_from_queue() -> None:
    assert {item.value for item in AdmissionTag} == {
        "ACCEPTED",
        "DUPLICATE",
        "CONFLICT",
        "QUOTA_EXCEEDED",
        "QUEUE_FULL",
        "INVALID_EVENT",
        "UNAVAILABLE",
    }


@pytest.mark.parametrize(
    "entries",
    [
        (CatalogEntry(EVENT["route_id"], frozenset({"GET"})),) * 101,
        (
            CatalogEntry(EVENT["route_id"], frozenset({"GET"})),
            CatalogEntry(EVENT["route_id"], frozenset({"POST"})),
        ),
        (CatalogEntry(EVENT["route_id"], frozenset({"TRACE"})),),
    ],
)
def test_malformed_catalog_fails_closed(entries: tuple[CatalogEntry, ...]) -> None:
    event = parse_event(encoded(EVENT))
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    class FixedClock:
        def now(self) -> datetime:
            return now

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            return 1, entries

    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    result = validate_new_event(event, principal, Catalog(), FixedClock())
    assert isinstance(result, Unavailable)
    assert result.reason is UnavailableReason.DEPENDENCY


@pytest.mark.parametrize(
    "snapshot",
    [
        (True, ()),
        (-1, ()),
        (1,),
        (1, []),
        (1, (object(),)),
        (1, (CatalogEntry(EVENT["route_id"], {"GET"}),)),
        (1, (CatalogEntry([], frozenset({"GET"})),)),
    ],
)
def test_malformed_catalog_snapshot_fails_closed(snapshot: object) -> None:
    event = parse_event(encoded(EVENT))

    class FixedClock:
        def now(self) -> datetime:
            raise AssertionError("catalog must be resolved before the clock")

    class Catalog:
        def snapshot(self, application_id: str) -> object:
            return snapshot

    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    result = validate_new_event(event, principal, Catalog(), FixedClock())  # type: ignore[arg-type]
    assert isinstance(result, Unavailable)
    assert result.reason is UnavailableReason.DEPENDENCY


def test_catalog_dependency_failure_precedes_clock_failure() -> None:
    event = parse_event(encoded(EVENT))

    class FixedClock:
        def now(self) -> datetime:
            raise AssertionError("clock must not be read after catalog failure")

    class UnavailableCatalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            raise OSError("synthetic backend detail")

    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    result = validate_new_event(event, principal, UnavailableCatalog(), FixedClock())
    assert isinstance(result, Unavailable)
    assert result.reason is UnavailableReason.DEPENDENCY


def test_invalid_route_precedes_clock_and_stale_event_validation() -> None:
    stale = parse_event(encoded(EVENT | {"occurred_at": "2026-12-10T11:54:59.999Z"}))

    class FixedClock:
        def now(self) -> datetime:
            raise AssertionError("clock must not be read for a route rejected by catalog")

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            return 1, ()

    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    result = validate_new_event(stale, principal, Catalog(), FixedClock())
    assert result is not None and result.reason is InvalidReason.ROUTE


def test_catalog_is_requested_for_authenticated_application() -> None:
    event = parse_event(encoded(EVENT))
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    class FixedClock:
        def now(self) -> datetime:
            return now

    class OtherApplicationCatalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            assert application_id == "app-synthetic"
            return 1, ()

    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    result = validate_new_event(event, principal, OtherApplicationCatalog(), FixedClock())
    assert result is not None and result.reason is InvalidReason.ROUTE


def test_admission_result_payloads_are_typed_and_quota_is_bounded() -> None:
    received_at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    event_id = EVENT["event_id"]
    assert Accepted(event_id, received_at).tag is AdmissionTag.ACCEPTED
    assert Duplicate(event_id, received_at).received_at == received_at
    assert Conflict().tag is AdmissionTag.CONFLICT
    assert QuotaExceeded(1).retry_after_seconds == 1
    assert QuotaExceeded(86_400).retry_after_seconds == 86_400
    assert QueueFull().tag is AdmissionTag.QUEUE_FULL
    with pytest.raises(ValueError):
        QuotaExceeded(0)
    with pytest.raises(ValueError):
        QuotaExceeded(True)


def test_admission_command_has_no_pre_dedup_catalog_or_receive_time() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    command = AdmissionCommand(principal, event, fingerprint(event))
    assert command.principal is principal
    assert command.event is event
    assert command.fingerprint == fingerprint(event)
    assert not hasattr(command, "received_at")
    assert not hasattr(command, "catalog_revision")
