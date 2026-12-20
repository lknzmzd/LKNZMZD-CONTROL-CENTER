"""Authenticated, bounded, local-only infrastructure telemetry."""
from collections import deque
from datetime import datetime, timezone
import ipaddress
import json
import os
import re
import secrets
from threading import Lock
from time import time
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

HOST_PATTERN = r"[a-z0-9][a-z0-9-]{0,62}"
TOKEN_PATTERN = r"[A-Za-z0-9_-]{32,128}"
SERVICE_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,119}\.service"
MAX_HOSTS = 16
MAX_POINTS = 360
MAX_AGE = 86400
FRESH_SECONDS = 90
MIN_INTERVAL = 10
MAX_BODY = 16384
MAX_SKEW = 120
MAX_RATE_INTERVAL = 300
router = APIRouter(prefix="/api/telemetry")


def utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc)


def valid_host(host: str) -> bool:
    return isinstance(host, str) and bool(re.fullmatch(HOST_PATTERN, host))


def valid_token(token: str) -> bool:
    return isinstance(token, str) and bool(re.fullmatch(TOKEN_PATTERN, token))


class ConfigurationError(ValueError):
    pass


def parse_hosts(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ConfigurationError("Duplicate host")
            result[key] = value
        return result
    try:
        hosts = json.loads(raw, object_pairs_hook=unique_pairs)
        if not isinstance(hosts, dict) or not 1 <= len(hosts) <= MAX_HOSTS:
            raise ConfigurationError("Invalid host configuration")
        if any(not valid_host(host) or not valid_token(token) for host, token in hosts.items()):
            raise ConfigurationError("Invalid host configuration")
        if len(set(hosts.values())) != len(hosts):
            raise ConfigurationError("Each host needs its own token")
        return hosts
    except (ValueError, TypeError) as exc:
        raise ConfigurationError("Invalid telemetry configuration") from None


Bytes = Annotated[int, Field(ge=0, le=2**63-1, strict=True)]
ServiceState = Literal["active", "inactive", "failed", "activating", "deactivating", "reloading", "maintenance", "refreshing", "unknown"]


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    sampled_at: AwareDatetime
    boot_at: AwareDatetime
    cpu_percent: Annotated[float, Field(ge=0, le=100, strict=True)]
    memory_total_bytes: Bytes
    memory_available_bytes: Bytes
    disk_total_bytes: Bytes
    disk_used_bytes: Bytes
    network_sent_bytes: Bytes
    network_received_bytes: Bytes
    services: dict[str, ServiceState] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def consistent(self):
        if self.boot_at > self.sampled_at:
            raise ValueError("Invalid boot time")
        if not self.memory_total_bytes or self.memory_available_bytes > self.memory_total_bytes:
            raise ValueError("Invalid memory measurement")
        if not self.disk_total_bytes or self.disk_used_bytes > self.disk_total_bytes:
            raise ValueError("Invalid disk measurement")
        if any(not re.fullmatch(SERVICE_PATTERN, name) for name in self.services):
            raise ValueError("Invalid service name")
        return self


class Point(BaseModel):
    model_config = ConfigDict(frozen=True)
    sampled_at: datetime
    received_at: datetime
    cpu_percent: float
    memory_percent: float
    disk_percent: float
    sent_bytes_per_second: float | None = None
    received_bytes_per_second: float | None = None


class Latest(Point):
    uptime_seconds: int
    memory_total_bytes: int
    memory_available_bytes: int
    disk_total_bytes: int
    disk_used_bytes: int
    services: dict[str, ServiceState]


class HostView(BaseModel):
    host_id: str
    status: Literal["never_reported", "reporting", "stale"]
    last_received_at: datetime | None
    latest: Latest | None
    history: list[Point]


class TelemetryView(BaseModel):
    status: Literal["disabled", "misconfigured", "enabled"]
    as_of: datetime
    hosts: list[HostView] = Field(default_factory=list)
    max_points: int = MAX_POINTS
    retention_seconds: int = MAX_AGE
    fresh_seconds: int = FRESH_SECONDS


class TelemetryError(Exception):
    def __init__(self, status: int, reason: str):
        self.status, self.reason = status, reason


class TelemetryStore:
    def __init__(self, hosts: dict[str, str], *, clock: Callable[[], float] = time,
                 misconfigured: bool = False):
        self._hosts = dict(hosts)
        self.clock = clock
        self.misconfigured = misconfigured
        self._lock = Lock()
        self._history = {host: deque(maxlen=MAX_POINTS) for host in hosts}
        self._latest: dict[str, Latest] = {}
        self._last_sample: dict[str, Sample] = {}
        self._last_received: dict[str, float] = {}

    def authorize(self, host: str, authorization: str | None):
        if self.misconfigured or not self._hosts:
            raise TelemetryError(503, "Telemetry is not configured")
        expected = self._hosts.get(host)
        supplied = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        if expected is None or not valid_token(supplied) or not secrets.compare_digest(expected, supplied):
            # Unknown hosts and incorrect tokens have the same external response.
            raise TelemetryError(401, "Invalid collector credentials")

    def record(self, host: str, sample: Sample) -> None:
        with self._lock:
            now = self.clock()
            if host not in self._hosts:
                raise TelemetryError(401, "Invalid collector credentials")
            if abs(now - sample.sampled_at.timestamp()) > MAX_SKEW:
                raise TelemetryError(422, "Sample clock is outside the permitted window")
            prior = self._last_sample.get(host)
            prior_received = self._last_received.get(host)
            if prior and sample.sampled_at <= prior.sampled_at:
                raise TelemetryError(409, "Duplicate or out-of-order sample")
            if prior_received is not None and now - prior_received < MIN_INTERVAL:
                raise TelemetryError(429, "Reports arriving too frequently")
            sent_rate = received_rate = None
            if prior and sample.boot_at == prior.boot_at:
                elapsed = (sample.sampled_at - prior.sampled_at).total_seconds()
                sent = sample.network_sent_bytes - prior.network_sent_bytes
                received = sample.network_received_bytes - prior.network_received_bytes
                if 1 <= elapsed <= MAX_RATE_INTERVAL and sent >= 0 and received >= 0:
                    sent_rate, received_rate = sent / elapsed, received / elapsed
            point = Point(sampled_at=sample.sampled_at, received_at=utc(now),
                          cpu_percent=sample.cpu_percent,
                          memory_percent=100 * (1 - sample.memory_available_bytes / sample.memory_total_bytes),
                          disk_percent=100 * sample.disk_used_bytes / sample.disk_total_bytes,
                          sent_bytes_per_second=sent_rate, received_bytes_per_second=received_rate)
            self._history[host].append(point)
            self._latest[host] = Latest(**point.model_dump(),
                uptime_seconds=int((sample.sampled_at - sample.boot_at).total_seconds()),
                memory_total_bytes=sample.memory_total_bytes, memory_available_bytes=sample.memory_available_bytes,
                disk_total_bytes=sample.disk_total_bytes, disk_used_bytes=sample.disk_used_bytes,
                services=dict(sample.services))
            self._last_sample[host], self._last_received[host] = sample, now
            self._prune(host, now)

    def _prune(self, host: str, now: float):
        history = self._history[host]
        while history and now - history[0].received_at.timestamp() > MAX_AGE:
            history.popleft()
        if not history:
            self._latest.pop(host, None)
            # Retain no old measurement values; timestamp alone is enough for status.
            self._last_sample.pop(host, None)

    def view(self) -> TelemetryView:
        with self._lock:
            now = self.clock()
            if self.misconfigured or not self._hosts:
                return TelemetryView(status="misconfigured" if self.misconfigured else "disabled", as_of=utc(now))
            rows = []
            for host in sorted(self._hosts):
                self._prune(host, now)
                last = self._last_received.get(host)
                latest = self._latest.get(host)
                status = "never_reported" if last is None else (
                    "reporting" if latest and now - last <= FRESH_SECONDS and
                    now - latest.sampled_at.timestamp() <= FRESH_SECONDS else "stale")
                rows.append(HostView(host_id=host, status=status,
                    last_received_at=utc(last) if last is not None else None,
                    latest=latest, history=list(self._history[host])))
            return TelemetryView(status="enabled", as_of=utc(now), hosts=rows)


def configured_store() -> TelemetryStore:
    try:
        return TelemetryStore(parse_hosts(os.environ.get("CONTROL_TELEMETRY_HOSTS")))
    except ConfigurationError:
        return TelemetryStore({}, misconfigured=True)


store = configured_store()


def require_loopback(request: Request):
    try:
        if request.client and ipaddress.ip_address(request.client.host).is_loopback:
            return
    except ValueError:
        pass
    raise HTTPException(403, "Telemetry is restricted to local access")


@router.get("", response_model=TelemetryView)
def infrastructure(request: Request, response: Response):
    require_loopback(request)
    response.headers["Cache-Control"] = "no-store"
    return store.view()


@router.post("/{host_id}", status_code=204)
async def ingest(host_id: str, request: Request):
    require_loopback(request)
    try:
        store.authorize(host_id, request.headers.get("authorization"))
        # Authenticate before reading any sample body. Reject oversized requests.
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise TelemetryError(413, "Sample too large")
            body.extend(chunk)
        try:
            sample = Sample.model_validate_json(body)
        except ValidationError:
            raise TelemetryError(422, "Invalid telemetry sample") from None
        store.record(host_id, sample)
    except TelemetryError as exc:
        headers = {"Retry-After": str(MIN_INTERVAL)} if exc.status == 429 else None
        raise HTTPException(exc.status, exc.reason, headers=headers) from None
