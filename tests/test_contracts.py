import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo

import pytest

from mendes_shield.contracts import (
    Accepted,
    AdmissionCommand,
    AdmissionResult,
    AdmissionTag,
    CatalogEntry,
    CatalogUnavailableError,
    ClockUnavailableError,
    Conflict,
    Duplicate,
    Event,
    EventError,
    InvalidEvent,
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


class SequencedTimezone(tzinfo):
    def __init__(self, *offsets: timedelta | None) -> None:
        self.offsets = offsets
        self.calls = 0

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        offset = self.offsets[min(self.calls, len(self.offsets) - 1)]
        self.calls += 1
        return offset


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


@pytest.mark.parametrize(
    ("event_time", "now", "eligible"),
    [
        (datetime(2026, 12, 10, 12, tzinfo=UTC), datetime(2026, 12, 10, 12, tzinfo=UTC), True),
        (datetime(2026, 12, 10, 11, 55, tzinfo=UTC), datetime(2026, 12, 10, 12, tzinfo=UTC), True),
        (
            datetime(2026, 12, 10, 12, 0, 30, tzinfo=UTC),
            datetime(2026, 12, 10, 12, tzinfo=UTC),
            True,
        ),
        (
            datetime(2026, 12, 10, 11, 54, 59, 999000, tzinfo=UTC),
            datetime(2026, 12, 10, 12, tzinfo=UTC),
            False,
        ),
        (
            datetime(2026, 12, 10, 12, 0, 30, 1000, tzinfo=UTC),
            datetime(2026, 12, 10, 12, tzinfo=UTC),
            False,
        ),
        (datetime.min.replace(tzinfo=UTC), datetime.min.replace(tzinfo=UTC), True),
        (
            datetime.min.replace(tzinfo=UTC) + timedelta(seconds=30),
            datetime.min.replace(tzinfo=UTC),
            True,
        ),
        (
            datetime.min.replace(tzinfo=UTC) + timedelta(seconds=30, milliseconds=1),
            datetime.min.replace(tzinfo=UTC),
            False,
        ),
        (
            datetime.max.replace(tzinfo=UTC, microsecond=999000),
            datetime.max.replace(tzinfo=UTC, microsecond=999000),
            True,
        ),
        (
            datetime.max.replace(tzinfo=UTC, microsecond=999000) - timedelta(minutes=5),
            datetime.max.replace(tzinfo=UTC, microsecond=999000),
            True,
        ),
        (
            datetime.max.replace(tzinfo=UTC, microsecond=999000)
            - timedelta(minutes=5, milliseconds=1),
            datetime.max.replace(tzinfo=UTC, microsecond=999000),
            False,
        ),
        (datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC), False),
        (
            datetime.max.replace(tzinfo=UTC, microsecond=999000),
            datetime.min.replace(tzinfo=UTC),
            False,
        ),
    ],
)
def test_new_event_window_uses_overflow_safe_instant_difference(
    event_time: datetime, now: datetime, eligible: bool
) -> None:
    event = Event("1", EVENT["event_id"], event_time, EVENT["route_id"], "GET", 200, 0)
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            assert application_id == principal.application_id
            return 1, (CatalogEntry(event.route_id, frozenset({"GET"})),)

    class Clock:
        def now(self) -> datetime:
            return now

    result = validate_new_event(event, principal, Catalog(), Clock())
    if eligible:
        assert result == NewEventEligibility(1, now)
    else:
        assert type(result) is InvalidEvent
        assert result.reason is InvalidReason.EVENT_TIME


def test_invalid_clock_timezone_is_typed_unavailable() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            return 1, (CatalogEntry(event.route_id, frozenset({"GET"})),)

    zone = SequencedTimezone(None, timedelta(hours=2))

    class Clock:
        def now(self) -> datetime:
            return datetime(2026, 12, 10, 12, tzinfo=zone)

    result = validate_new_event(event, principal, Catalog(), Clock())
    assert type(result) is Unavailable
    assert result.reason is UnavailableReason.CLOCK
    assert zone.calls == 1


def test_timezone_programming_errors_are_not_converted_to_availability_results() -> None:
    class BrokenTimezone(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta:
            raise RuntimeError("synthetic timezone programming defect")

    with pytest.raises(RuntimeError, match="synthetic timezone programming defect"):
        Event(
            "1",
            EVENT["event_id"],
            datetime(2026, 12, 10, 12, tzinfo=BrokenTimezone()),
            EVENT["route_id"],
            "GET",
            200,
            0,
        )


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
            raise CatalogUnavailableError("synthetic backend detail")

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


@pytest.mark.parametrize(
    ("build", "build_with_wrong_tag", "expected", "wrong"),
    [
        (
            lambda received, event_id: Accepted(event_id, received),
            lambda received, event_id, wrong: Accepted(event_id, received, wrong),
            AdmissionTag.ACCEPTED,
            AdmissionTag.DUPLICATE,
        ),
        (
            lambda received, event_id: Duplicate(event_id, received),
            lambda received, event_id, wrong: Duplicate(event_id, received, wrong),
            AdmissionTag.DUPLICATE,
            AdmissionTag.ACCEPTED,
        ),
        (
            lambda received, event_id: Conflict(),
            lambda received, event_id, wrong: Conflict(wrong),
            AdmissionTag.CONFLICT,
            AdmissionTag.ACCEPTED,
        ),
        (
            lambda received, event_id: QuotaExceeded(1),
            lambda received, event_id, wrong: QuotaExceeded(1, wrong),
            AdmissionTag.QUOTA_EXCEEDED,
            AdmissionTag.QUEUE_FULL,
        ),
        (
            lambda received, event_id: QueueFull(),
            lambda received, event_id, wrong: QueueFull(wrong),
            AdmissionTag.QUEUE_FULL,
            AdmissionTag.QUOTA_EXCEEDED,
        ),
        (
            lambda received, event_id: InvalidEvent(InvalidReason.ROUTE),
            lambda received, event_id, wrong: InvalidEvent(InvalidReason.ROUTE, wrong),
            AdmissionTag.INVALID_EVENT,
            AdmissionTag.ACCEPTED,
        ),
        (
            lambda received, event_id: Unavailable(UnavailableReason.DEPENDENCY),
            lambda received, event_id, wrong: Unavailable(UnavailableReason.DEPENDENCY, wrong),
            AdmissionTag.UNAVAILABLE,
            AdmissionTag.ACCEPTED,
        ),
    ],
)
def test_result_variant_discriminator_cannot_be_overridden(
    build: Callable[[datetime, str], AdmissionResult],
    build_with_wrong_tag: Callable[[datetime, str, AdmissionTag], AdmissionResult],
    expected: AdmissionTag,
    wrong: AdmissionTag,
) -> None:
    received_at = datetime(2026, 12, 10, 12, tzinfo=UTC)
    result = build(received_at, EVENT["event_id"])
    assert result.tag is expected
    with pytest.raises(TypeError):
        build_with_wrong_tag(received_at, EVENT["event_id"], wrong)
    with pytest.raises(FrozenInstanceError):
        result.tag = wrong
    with pytest.raises(ValueError):
        replace(result, tag=wrong)
    assert replace(result).tag is expected


def test_admission_command_rejects_fingerprint_not_bound_to_event() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    with pytest.raises(ValueError, match="fingerprint_mismatch"):
        AdmissionCommand(principal, event, "not-the-event-fingerprint")
    changed = parse_event(encoded(EVENT | {"latency_ms": 1}))
    with pytest.raises(ValueError, match="fingerprint_mismatch"):
        AdmissionCommand(principal, changed, fingerprint(event))


def test_fingerprint_rejects_naive_datetime_and_normalizes_equivalent_instants() -> None:
    event = parse_event(encoded(EVENT))
    with pytest.raises(ValueError, match="invalid_event_time"):
        Event(
            event.schema_version,
            event.event_id,
            datetime(2026, 12, 10, 12),
            event.route_id,
            event.method,
            event.status_code,
            event.latency_ms,
        )

    equivalent = Event(
        event.schema_version,
        event.event_id,
        datetime.fromisoformat("2026-12-10T14:00:00+02:00"),
        event.route_id,
        event.method,
        event.status_code,
        event.latency_ms,
    )
    assert fingerprint(equivalent) == fingerprint(event)


def test_fingerprint_rejects_structurally_invalid_domain_event() -> None:
    event = parse_event(encoded(EVENT))
    with pytest.raises(ValueError, match="invalid_event"):
        Event(
            event.schema_version,
            event.event_id,
            event.occurred_at,
            event.route_id,
            event.method,
            True,  # bool must not be treated as an integer status code
            event.latency_ms,
        )

    with pytest.raises(ValueError, match="invalid_event_time"):
        Event(
            event.schema_version,
            event.event_id,
            event.occurred_at.replace(microsecond=1),
            event.route_id,
            event.method,
            event.status_code,
            event.latency_ms,
        )


def test_process_timezone_does_not_change_or_localize_fingerprints() -> None:
    code = """\
import time
from datetime import UTC, datetime, timedelta, tzinfo
from mendes_shield.contracts import Event, fingerprint
time.tzset()
try:
    Event("1", "123e4567-e89b-42d3-a456-426614174000", datetime(2026, 12, 10, 12),
          "123e4567-e89b-42d3-a456-426614174001", "GET", 200, 0)
except ValueError as error:
    print(str(error), end="|")
else:
    raise SystemExit("naive_timestamp_was_accepted")
aware = Event(
    "1",
    "123e4567-e89b-42d3-a456-426614174000",
    datetime.fromisoformat("2026-12-10T14:00:00.000+02:00"),
    "123e4567-e89b-42d3-a456-426614174001",
    "GET",
    200,
    0,
)
print(fingerprint(aware), end="|")

class ChangingTimezone(tzinfo):
    def __init__(self):
        self.calls = 0
    def utcoffset(self, dt):
        self.calls += 1
        return timedelta(hours=2) if self.calls == 1 else None

zone = ChangingTimezone()
stable = Event(
    "1",
    "123e4567-e89b-42d3-a456-426614174000",
    datetime(2026, 12, 10, 14, tzinfo=zone),
    "123e4567-e89b-42d3-a456-426614174001",
    "GET",
    200,
    0,
)
assert zone.calls == 1
assert stable.occurred_at == datetime(2026, 12, 10, 12, tzinfo=UTC)
print(fingerprint(stable))
"""
    results = []
    for timezone_name in ("UTC", "Pacific/Kiritimati", "America/Sao_Paulo"):
        environment = os.environ.copy()
        environment["TZ"] = timezone_name
        process = subprocess.run(
            [sys.executable, "-c", code],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
            env=environment,
        )
        results.append(process.stdout.strip())
    assert results == [
        "invalid_event_time|5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb|5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb",
        "invalid_event_time|5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb|5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb",
        "invalid_event_time|5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb|5689f842cb028465643f944a32611263946d0c16a53550223acf2d5d870ec8fb",
    ]


def test_typed_catalog_failure_returns_unavailable_without_details() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            raise CatalogUnavailableError("synthetic private provider detail")

    class Clock:
        def now(self) -> datetime:
            raise AssertionError("clock must not be read after catalog failure")

    result = validate_new_event(event, principal, Catalog(), Clock())
    assert isinstance(result, Unavailable)
    assert result.reason is UnavailableReason.DEPENDENCY
    assert "synthetic private provider detail" not in repr(result)


def test_typed_clock_failure_returns_unavailable_without_details() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            return 1, (CatalogEntry(event.route_id, frozenset({"GET"})),)

    class Clock:
        def now(self) -> datetime:
            raise ClockUnavailableError("synthetic clock detail")

    result = validate_new_event(event, principal, Catalog(), Clock())
    assert isinstance(result, Unavailable)
    assert result.reason is UnavailableReason.CLOCK
    assert "synthetic clock detail" not in repr(result)


def test_programming_errors_from_catalog_are_not_hidden() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            raise RuntimeError("synthetic programming defect")

    class Clock:
        def now(self) -> datetime:
            raise AssertionError("clock must not be read after catalog failure")

    with pytest.raises(RuntimeError, match="synthetic programming defect"):
        validate_new_event(event, principal, Catalog(), Clock())


def test_programming_errors_from_clock_are_not_hidden() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            return 1, (CatalogEntry(event.route_id, frozenset({"GET"})),)

    class Clock:
        def now(self) -> datetime:
            raise RuntimeError("synthetic clock programming defect")

    with pytest.raises(RuntimeError, match="synthetic clock programming defect"):
        validate_new_event(event, principal, Catalog(), Clock())


@pytest.mark.parametrize("year", [1, 9, 99, 999, 1000, 9999])
def test_fingerprint_year_is_four_digits_across_datetime_range(year: int) -> None:
    event = parse_event(encoded(EVENT | {"occurred_at": f"{year:04d}-01-01T00:00:00.000Z"}))
    canonical = {
        "event_id": event.event_id,
        "occurred_at": f"{year:04d}-01-01T00:00:00.000Z",
        "route_id": event.route_id,
        "method": event.method,
        "schema_version": event.schema_version,
        "status_code": event.status_code,
        "latency_ms": event.latency_ms,
    }
    expected = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert fingerprint(event) == expected


@pytest.mark.parametrize(
    "instant",
    [
        datetime(2026, 12, 10, 12, 0, 0, 1, tzinfo=UTC),
        datetime(2026, 12, 10, 12, 0, 0, 999, tzinfo=UTC),
        datetime(2026, 12, 10, 12, 0, 0, 1001, tzinfo=UTC),
    ],
)
def test_event_rejects_submillisecond_utc_precision(instant: datetime) -> None:
    with pytest.raises(ValueError, match="invalid_event_time"):
        Event("1", EVENT["event_id"], instant, EVENT["route_id"], "GET", 200, 0)


def test_event_materializes_mutable_timezone_and_preserves_millisecond_precision() -> None:
    class MutableTimezone(tzinfo):
        offset = timedelta(0)

        def utcoffset(self, dt: datetime | None) -> timedelta:
            return self.offset

    zone = MutableTimezone()
    source = datetime(2026, 12, 10, 12, 0, 0, 123000, tzinfo=zone)
    event = Event("1", EVENT["event_id"], source, EVENT["route_id"], "GET", 200, 0)
    command = AdmissionCommand(
        Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"})),
        event,
        fingerprint(event),
    )
    before = fingerprint(command.event)
    zone.offset = timedelta(hours=1)
    assert source.utcoffset() == timedelta(hours=1)
    assert event.occurred_at.tzinfo is UTC
    assert command.event.occurred_at == datetime(2026, 12, 10, 12, 0, 0, 123000, tzinfo=UTC)
    assert fingerprint(command.event) == before == command.fingerprint
    assert replace(command).event is event


def test_event_replace_captures_external_offset_once_for_fingerprint() -> None:
    event = parse_event(encoded(EVENT))
    zone = SequencedTimezone(timedelta(hours=2), None)
    source = datetime(2026, 12, 10, 14, 0, 0, 123000, tzinfo=zone)
    updated = replace(event, occurred_at=source)
    command = AdmissionCommand(
        Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"})),
        updated,
        fingerprint(updated),
    )
    assert zone.calls == 1
    assert updated.occurred_at == datetime(2026, 12, 10, 12, 0, 0, 123000, tzinfo=UTC)
    assert command.fingerprint == fingerprint(
        parse_event(encoded(EVENT | {"occurred_at": "2026-12-10T12:00:00.123Z"}))
    )


@pytest.mark.parametrize("cls", [Accepted, Duplicate])
def test_success_result_replace_captures_external_offset_once(cls) -> None:
    initial = cls(EVENT["event_id"], datetime(2026, 12, 10, 12, tzinfo=UTC))
    zone = SequencedTimezone(timedelta(hours=2), None)
    result = replace(initial, received_at=datetime(2026, 12, 10, 14, tzinfo=zone))
    assert zone.calls == 1
    assert result.received_at == datetime(2026, 12, 10, 12, tzinfo=UTC)


def test_new_event_eligibility_captures_external_offset_once() -> None:
    zone = SequencedTimezone(timedelta(hours=2), None)
    result = NewEventEligibility(1, datetime(2026, 12, 10, 14, 0, 0, 123456, tzinfo=zone))
    assert zone.calls == 1
    assert result.received_at == datetime(2026, 12, 10, 12, 0, 0, 123456, tzinfo=UTC)


def test_clock_conversion_captures_external_offset_once() -> None:
    event = parse_event(encoded(EVENT))
    principal = Principal("app-synthetic", "origin-synthetic", frozenset({"ingest:v1"}))
    zone = SequencedTimezone(timedelta(hours=2), None)

    class Catalog:
        def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]:
            return 1, (CatalogEntry(event.route_id, frozenset({"GET"})),)

    class Clock:
        def now(self) -> datetime:
            return datetime(2026, 12, 10, 14, 0, 0, 123456, tzinfo=zone)

    result = validate_new_event(event, principal, Catalog(), Clock())
    assert result == NewEventEligibility(1, datetime(2026, 12, 10, 12, 0, 0, 123456, tzinfo=UTC))
    assert zone.calls == 1


@pytest.mark.parametrize(
    "offset",
    [timedelta(microseconds=-1), timedelta(microseconds=1), timedelta(seconds=1, microseconds=1)],
)
def test_event_rejects_precision_lost_only_after_utc_normalization(offset: timedelta) -> None:
    instant = datetime(2026, 12, 10, 12, tzinfo=timezone(offset))
    with pytest.raises(ValueError, match="invalid_event_time"):
        Event("1", EVENT["event_id"], instant, EVENT["route_id"], "GET", 200, 0)


def test_fractional_offset_is_applied_without_losing_event_precision() -> None:
    instant = datetime(
        2026,
        12,
        10,
        12,
        0,
        0,
        1,
        tzinfo=timezone(timedelta(microseconds=1)),
    )
    event = Event("1", EVENT["event_id"], instant, EVENT["route_id"], "GET", 200, 0)
    canonical = parse_event(encoded(EVENT))
    assert event.occurred_at == canonical.occurred_at
    assert fingerprint(event) == fingerprint(canonical)


@pytest.mark.parametrize(
    "instant",
    [
        datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=1))),
        datetime(9999, 12, 31, 23, 59, 59, 999000, tzinfo=timezone(-timedelta(hours=1))),
    ],
)
def test_event_rejects_utc_normalization_overflow(instant: datetime) -> None:
    with pytest.raises(ValueError, match="invalid_event_time"):
        Event("1", EVENT["event_id"], instant, EVENT["route_id"], "GET", 200, 0)


def test_canonical_time_preserves_milliseconds_across_calendar_boundaries() -> None:
    samples = [
        "0004-02-29T23:59:59.999Z",
        "2026-12-31T23:59:59.999Z",
        "2027-01-01T00:00:00.000Z",
        "9999-12-31T23:59:59.999Z",
    ]
    hashes = []
    for value in samples:
        event = parse_event(encoded(EVENT | {"occurred_at": value}))
        canonical = json.dumps(
            {
                "event_id": event.event_id,
                "occurred_at": value,
                "route_id": event.route_id,
                "method": event.method,
                "schema_version": event.schema_version,
                "status_code": event.status_code,
                "latency_ms": event.latency_ms,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        hashes.append(hashlib.sha256(canonical).hexdigest())
        assert fingerprint(event) == hashes[-1]
    assert len(set(hashes)) == len(hashes)


@pytest.mark.parametrize(
    ("factory", "valid", "invalid"),
    [
        (lambda reason: InvalidEvent(reason), InvalidReason.ROUTE, "private-detail"),
        (lambda reason: InvalidEvent(reason), InvalidReason.EVENT_TIME, UnavailableReason.CLOCK),
        (lambda reason: Unavailable(reason), UnavailableReason.CLOCK, "private-detail"),
        (lambda reason: Unavailable(reason), UnavailableReason.COMMIT_UNKNOWN, InvalidReason.ROUTE),
    ],
)
def test_error_result_reasons_are_closed_for_construction_and_replace(
    factory, valid, invalid
) -> None:
    result = factory(valid)
    assert result.reason is valid
    with pytest.raises(ValueError):
        factory(invalid)
    with pytest.raises(ValueError):
        replace(result, reason=invalid)
    assert replace(result) == result


@pytest.mark.parametrize("cls", [Accepted, Duplicate])
def test_success_results_validate_uuid_and_materialize_utc(cls) -> None:
    received = datetime(2026, 12, 10, 14, 0, 0, 123456, tzinfo=timezone(timedelta(hours=2)))
    result = cls(EVENT["event_id"], received)
    assert result.received_at == datetime(2026, 12, 10, 12, 0, 0, 123456, tzinfo=UTC)
    assert result.received_at.tzinfo is UTC
    assert replace(result) == result
    with pytest.raises(ValueError, match="invalid_event_id"):
        cls("not-a-uuid", received)
    with pytest.raises(ValueError, match="invalid_event_time"):
        replace(result, received_at=datetime(2026, 12, 10, 12))


def test_public_domain_value_objects_reject_invalid_fields() -> None:
    with pytest.raises(ValueError, match="invalid_principal"):
        Principal("", "origin-synthetic", frozenset())
    with pytest.raises(ValueError, match="invalid_principal"):
        Principal("app-synthetic", "origin-synthetic", {"ingest:v1"})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid_catalog_entry"):
        CatalogEntry("bad-route-id", frozenset({"GET"}))
    with pytest.raises(ValueError, match="invalid_catalog_entry"):
        CatalogEntry(EVENT["route_id"], frozenset({"TRACE"}))
    with pytest.raises(ValueError, match="invalid_catalog_entry"):
        CatalogEntry(EVENT["route_id"], frozenset())
    with pytest.raises(ValueError, match="invalid_catalog_entry"):
        CatalogEntry(EVENT["route_id"], {"GET"})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid_catalog_entry"):
        CatalogEntry([], frozenset({"GET"}))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid_catalog_revision"):
        NewEventEligibility(True, datetime(2026, 12, 10, 12, tzinfo=UTC))
    with pytest.raises(ValueError, match="invalid_event_time"):
        NewEventEligibility(1, datetime(2026, 12, 10, 12))
