"""Pure domain contracts for synthetic v1 telemetry events."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

MAX_BODY_BYTES = 4096
MAX_HEADERS_BYTES = 8192
MAX_ADMISSION_SECONDS = 2
MAX_CATALOG_ROUTES = 100
MAX_REQUEST_BYTES = 10_485_760
MAX_RESPONSE_BYTES = 10_485_760

_FIELDS = {
    "schema_version",
    "event_id",
    "occurred_at",
    "route_id",
    "method",
    "status_code",
    "latency_ms",
    "request_bytes",
    "response_bytes",
    "edge_action",
}
_REQUIRED = _FIELDS - {"request_bytes", "response_bytes", "edge_action"}
_FORBIDDEN = {
    "route_template",
    "source_ref",
    "url",
    "path",
    "query",
    "body",
    "request_body",
    "response_body",
    "cookie",
    "cookies",
    "token",
    "authorization",
    "ip",
    "user_agent",
    "account",
    "session",
}
_UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,3}))?Z\Z")
_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
_ACTIONS = {"allow", "deny", "challenge", "unknown"}


class EventError(ValueError):
    """Safe validation error; callers expose only the stable code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class AdmissionTag(StrEnum):
    ACCEPTED = "ACCEPTED"
    DUPLICATE = "DUPLICATE"
    CONFLICT = "CONFLICT"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    QUEUE_FULL = "QUEUE_FULL"
    INVALID_EVENT = "INVALID_EVENT"
    UNAVAILABLE = "UNAVAILABLE"


class InvalidReason(StrEnum):
    ROUTE = "ROUTE"
    EVENT_TIME = "EVENT_TIME"


class UnavailableReason(StrEnum):
    DEPENDENCY = "DEPENDENCY"
    CLOCK = "CLOCK"
    DEADLINE = "DEADLINE"
    CONCURRENCY = "CONCURRENCY"
    COMMIT_UNKNOWN = "COMMIT_UNKNOWN"


class CatalogUnavailableError(Exception):
    """Marker raised when an adapter cannot read a consistent catalog snapshot."""


class ClockUnavailableError(Exception):
    """Marker raised when an adapter cannot obtain a trustworthy server instant."""


@dataclass(frozen=True, slots=True)
class Principal:
    application_id: str
    origin_id: str
    permissions: frozenset[str]

    def __post_init__(self) -> None:
        if (
            type(self.application_id) is not str
            or not self.application_id
            or type(self.origin_id) is not str
            or not self.origin_id
            or type(self.permissions) is not frozenset
            or any(type(permission) is not str or not permission for permission in self.permissions)
        ):
            raise ValueError("invalid_principal")


@dataclass(frozen=True, slots=True)
class Event:
    schema_version: str
    event_id: str
    occurred_at: datetime
    route_id: str
    method: str
    status_code: int
    latency_ms: int
    request_bytes: int | None = None
    response_bytes: int | None = None
    edge_action: str | None = None

    def __post_init__(self) -> None:
        occurred_at = _validate_fingerprint_event(self)
        object.__setattr__(self, "occurred_at", occurred_at)


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    route_id: str
    methods: frozenset[str]

    def __post_init__(self) -> None:
        if (
            type(self.route_id) is not str
            or not _UUID4.fullmatch(self.route_id)
            or type(self.methods) is not frozenset
            or not self.methods
            or any(type(method) is not str or method not in _METHODS for method in self.methods)
        ):
            raise ValueError("invalid_catalog_entry")


class Clock(Protocol):
    """Return server time or raise ClockUnavailableError for operational failure."""

    def now(self) -> datetime: ...


class RouteCatalog(Protocol):
    """Return one versioned snapshot or raise CatalogUnavailableError on read failure."""

    def snapshot(self, application_id: str) -> tuple[int, tuple[CatalogEntry, ...]]: ...


@dataclass(frozen=True, slots=True)
class AdmissionCommand:
    """Input after transport, auth/replay, authorization, rate, and parsing have passed."""

    principal: Principal
    event: Event
    fingerprint: str

    def __post_init__(self) -> None:
        if type(self.principal) is not Principal or type(self.event) is not Event:
            raise ValueError("invalid_admission_command")
        expected = fingerprint(self.event)
        if type(self.fingerprint) is not str or self.fingerprint != expected:
            raise ValueError("fingerprint_mismatch")


@dataclass(frozen=True, slots=True)
class NewEventEligibility:
    """Versioned catalog and server instant, produced only after dedup found no retry."""

    catalog_revision: int
    received_at: datetime

    def __post_init__(self) -> None:
        if type(self.catalog_revision) is not int or self.catalog_revision < 0:
            raise ValueError("invalid_catalog_revision")
        object.__setattr__(self, "received_at", _stable_utc(self.received_at))


@dataclass(frozen=True, slots=True)
class Accepted:
    event_id: str
    received_at: datetime
    tag: AdmissionTag = field(default=AdmissionTag.ACCEPTED, init=False)

    def __post_init__(self) -> None:
        received_at = _validate_success(self.event_id, self.received_at)
        object.__setattr__(self, "received_at", received_at)


@dataclass(frozen=True, slots=True)
class Duplicate:
    event_id: str
    received_at: datetime
    tag: AdmissionTag = field(default=AdmissionTag.DUPLICATE, init=False)

    def __post_init__(self) -> None:
        received_at = _validate_success(self.event_id, self.received_at)
        object.__setattr__(self, "received_at", received_at)


@dataclass(frozen=True, slots=True)
class Conflict:
    tag: AdmissionTag = field(default=AdmissionTag.CONFLICT, init=False)


@dataclass(frozen=True, slots=True)
class QuotaExceeded:
    retry_after_seconds: int
    tag: AdmissionTag = field(default=AdmissionTag.QUOTA_EXCEEDED, init=False)

    def __post_init__(self) -> None:
        if type(self.retry_after_seconds) is not int or not 1 <= self.retry_after_seconds <= 86_400:
            raise ValueError("invalid_retry_after")


@dataclass(frozen=True, slots=True)
class QueueFull:
    tag: AdmissionTag = field(default=AdmissionTag.QUEUE_FULL, init=False)


@dataclass(frozen=True, slots=True)
class InvalidEvent:
    reason: InvalidReason
    tag: AdmissionTag = field(default=AdmissionTag.INVALID_EVENT, init=False)

    def __post_init__(self) -> None:
        if type(self.reason) is not InvalidReason:
            raise ValueError("invalid_event_reason")


@dataclass(frozen=True, slots=True)
class Unavailable:
    reason: UnavailableReason
    tag: AdmissionTag = field(default=AdmissionTag.UNAVAILABLE, init=False)

    def __post_init__(self) -> None:
        if type(self.reason) is not UnavailableReason:
            raise ValueError("invalid_unavailable_reason")


type AdmissionResult = (
    Accepted | Duplicate | Conflict | QuotaExceeded | QueueFull | InvalidEvent | Unavailable
)


class AdmissionPort(Protocol):
    """Abstract atomic boundary; ACCEPTED means known commit, never a simulated success.

    Implementations own serialization and commit. Reasons are internal domain details;
    adapters map only the public stable error code and server-generated request ID.
    """

    def admit(self, command: AdmissionCommand) -> AdmissionResult: ...


def _pairs_no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise EventError("malformed_request")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise EventError("malformed_request")


def _parse_integer_token(token: str) -> int:
    if token == "-0":
        raise EventError("invalid_event")
    return int(token)


def _integer(value: object, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise EventError("invalid_event")
    return value


def _uuid4(value: object) -> str:
    if not isinstance(value, str) or not _UUID4.fullmatch(value):
        raise EventError("invalid_event")
    return value


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise EventError("invalid_event")
    match = _TIME.fullmatch(value)
    if match is None:
        raise EventError("invalid_event")
    fraction = (match.group(2) or "").ljust(3, "0")
    try:
        return datetime.fromisoformat(
            match.group(1) + (f".{fraction}" if fraction else "")
        ).replace(tzinfo=UTC)
    except ValueError as exc:
        raise EventError("invalid_event") from exc


def parse_event(raw: bytes) -> Event:
    """Parse a structurally valid event. Transport limits are enforced by its caller."""
    if type(raw) is not bytes:
        raise EventError("malformed_request")
    if len(raw) > MAX_BODY_BYTES:
        raise EventError("payload_too_large")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise EventError("malformed_request")
    try:
        value = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_pairs_no_duplicates,
            parse_constant=_reject_constant,
            parse_int=_parse_integer_token,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise EventError("malformed_request") from exc
    if not isinstance(value, dict):
        raise EventError("malformed_request")
    keys = set(value)
    if keys & _FORBIDDEN or keys - _FIELDS:
        raise EventError("invalid_event")
    if not _REQUIRED <= keys or any(value.get(key) is None for key in keys):
        raise EventError("invalid_event")
    if type(value["schema_version"]) is not str:
        raise EventError("invalid_event")
    if value["schema_version"] != "1":
        raise EventError("unsupported_schema")
    event_id = _uuid4(value["event_id"])
    route_id = _uuid4(value["route_id"])
    method = value["method"]
    if type(method) is not str or method not in _METHODS:
        raise EventError("invalid_event")
    action = value.get("edge_action")
    if action is not None and (type(action) is not str or action not in _ACTIONS):
        raise EventError("invalid_event")
    optional_ints: dict[str, int] = {}
    if "request_bytes" in value:
        optional_ints["request_bytes"] = _integer(
            value["request_bytes"], "request_bytes", 0, MAX_REQUEST_BYTES
        )
    if "response_bytes" in value:
        optional_ints["response_bytes"] = _integer(
            value["response_bytes"], "response_bytes", 0, MAX_RESPONSE_BYTES
        )
    return Event(
        schema_version="1",
        event_id=event_id,
        occurred_at=_parse_time(value["occurred_at"]),
        route_id=route_id,
        method=method,
        status_code=_integer(value["status_code"], "status_code", 100, 599),
        latency_ms=_integer(value["latency_ms"], "latency_ms", 0, 300_000),
        request_bytes=optional_ints.get("request_bytes"),
        response_bytes=optional_ints.get("response_bytes"),
        edge_action=action,
    )


def _stable_utc(value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None:
        raise ValueError("invalid_event_time")
    try:
        offset = value.utcoffset()
        if type(offset) is not timedelta or not -timedelta(days=1) < offset < timedelta(days=1):
            raise ValueError("invalid_event_time")
        utc = (value.replace(tzinfo=None) - offset).replace(tzinfo=UTC)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError("invalid_event_time") from exc
    if utc.tzinfo is not UTC:
        raise ValueError("invalid_event_time")
    return utc


def _validate_success(event_id: str, received_at: datetime) -> datetime:
    if type(event_id) is not str or not _UUID4.fullmatch(event_id):
        raise ValueError("invalid_event_id")
    return _stable_utc(received_at)


def _utc_time_text(utc: datetime) -> str:
    if type(utc) is not datetime or utc.tzinfo is not UTC:
        raise ValueError("invalid_event_time")
    if utc.microsecond % 1000 != 0:
        raise ValueError("invalid_event_time")
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}T"
        f"{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}."
        f"{utc.microsecond // 1000:03d}Z"
    )


def _validate_fingerprint_event(event: Event) -> datetime:
    if (
        type(event) is not Event
        or type(event.schema_version) is not str
        or event.schema_version != "1"
        or type(event.event_id) is not str
        or not _UUID4.fullmatch(event.event_id)
        or type(event.route_id) is not str
        or not _UUID4.fullmatch(event.route_id)
        or type(event.method) is not str
        or event.method not in _METHODS
        or type(event.status_code) is not int
        or not 100 <= event.status_code <= 599
        or type(event.latency_ms) is not int
        or not 0 <= event.latency_ms <= 300_000
        or (event.request_bytes is not None and type(event.request_bytes) is not int)
        or (event.request_bytes is not None and not 0 <= event.request_bytes <= MAX_REQUEST_BYTES)
        or (event.response_bytes is not None and type(event.response_bytes) is not int)
        or (
            event.response_bytes is not None and not 0 <= event.response_bytes <= MAX_RESPONSE_BYTES
        )
        or (
            event.edge_action is not None
            and (type(event.edge_action) is not str or event.edge_action not in _ACTIONS)
        )
    ):
        raise ValueError("invalid_event")
    occurred_at = _stable_utc(event.occurred_at)
    _utc_time_text(occurred_at)
    return occurred_at


def fingerprint(event: Event) -> str:
    """SHA-256 over compact, key-sorted UTF-8 JSON with absent optionals omitted."""
    occurred_at = _validate_fingerprint_event(event)
    values: dict[str, object] = {
        "event_id": event.event_id,
        "occurred_at": _utc_time_text(occurred_at),
        "route_id": event.route_id,
        "method": event.method,
        "schema_version": event.schema_version,
        "status_code": event.status_code,
        "latency_ms": event.latency_ms,
    }
    for key in ("request_bytes", "response_bytes", "edge_action"):
        value = getattr(event, key)
        if value is not None:
            values[key] = value
    encoded = json.dumps(values, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_new_event(
    event: Event, principal: Principal, catalog: RouteCatalog, clock: Clock
) -> InvalidEvent | Unavailable | NewEventEligibility:
    """Validate route and event age for a new event; retries must be deduplicated first."""
    try:
        snapshot = catalog.snapshot(principal.application_id)
    except CatalogUnavailableError:
        return Unavailable(UnavailableReason.DEPENDENCY)
    if type(snapshot) is not tuple or len(snapshot) != 2:
        return Unavailable(UnavailableReason.DEPENDENCY)
    revision, entries = snapshot
    if (
        type(revision) is not int
        or revision < 0
        or type(entries) is not tuple
        or len(entries) > MAX_CATALOG_ROUTES
        or any(type(entry) is not CatalogEntry for entry in entries)
        or any(type(entry.methods) is not frozenset for entry in entries)
    ):
        return Unavailable(UnavailableReason.DEPENDENCY)
    route_ids = [entry.route_id for entry in entries]
    if any(
        not isinstance(route_id, str)
        or not _UUID4.fullmatch(route_id)
        or not entry.methods
        or not entry.methods <= _METHODS
        for route_id, entry in zip(route_ids, entries, strict=True)
    ):
        return Unavailable(UnavailableReason.DEPENDENCY)
    if len(set(route_ids)) != len(route_ids):
        return Unavailable(UnavailableReason.DEPENDENCY)
    if not any(
        entry.route_id == event.route_id and event.method in entry.methods for entry in entries
    ):
        return InvalidEvent(InvalidReason.ROUTE)
    if type(event.occurred_at) is not datetime or event.occurred_at.tzinfo is not UTC:
        return InvalidEvent(InvalidReason.EVENT_TIME)
    try:
        now = clock.now()
    except ClockUnavailableError:
        return Unavailable(UnavailableReason.CLOCK)
    if type(now) is not datetime or now.tzinfo is None:
        return Unavailable(UnavailableReason.CLOCK)
    try:
        now = _stable_utc(now)
    except (OverflowError, TypeError, ValueError):
        return Unavailable(UnavailableReason.CLOCK)
    difference = event.occurred_at - now
    if not -timedelta(seconds=300) <= difference <= timedelta(seconds=30):
        return InvalidEvent(InvalidReason.EVENT_TIME)
    return NewEventEligibility(revision, now)
