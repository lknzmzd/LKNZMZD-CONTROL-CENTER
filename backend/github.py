"""Bounded, opt-in, public-only GitHub repository inventory."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
import re
from threading import Lock
from time import time
from typing import Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

OWNER = "lknzmzd"
PREFIX = "LKNZMZD-"
URL = f"https://api.github.com/users/{OWNER}/repos"
PAGE_SIZE = 100
MAX_PAGES = 5
TTL = 300
ERROR_COOLDOWN = 60
MAX_STALE = 86400


class Repository(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    url: str
    description: str | None
    language: str | None
    default_branch: str
    pushed_at: datetime | None
    open_items: int = Field(ge=0)
    stars: int = Field(ge=0)
    archived: bool


class Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True)
    fetched_at: datetime
    repositories: tuple[Repository, ...]
    possibly_incomplete: bool


class Inventory(BaseModel):
    status: Literal["disabled", "fresh", "stale", "unavailable", "rate_limited"]
    snapshot: Snapshot | None = None
    reason: str | None = None
    next_attempt_at: datetime | None = None


def utc(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, timezone.utc)


def retry_deadline(headers: httpx.Headers, now: float) -> float:
    """Respect both Retry-After formats and the primary limit reset."""
    deadlines = [now + ERROR_COOLDOWN]
    value = headers.get("Retry-After")
    if value:
        try:
            deadlines.append(now + max(0, int(value)))
        except (ValueError, OverflowError):
            try:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is not None:
                    deadlines.append(parsed.timestamp())
            except (TypeError, ValueError, OverflowError):
                pass
    if headers.get("X-RateLimit-Remaining") == "0":
        try:
            deadlines.append(int(headers["X-RateLimit-Reset"]))
        except (KeyError, ValueError):
            pass
    # Ignore malformed/absurd timestamps outside the representable date range.
    return max(d for d in deadlines if d < 253402300799)


class UpstreamFailure(Exception):
    def __init__(self, reason: str, retry_at: float, limited: bool = False):
        self.reason, self.retry_at, self.limited = reason, retry_at, limited


def is_rate_limited(response: httpx.Response) -> bool:
    return response.status_code == 429 or (
        response.status_code == 403 and (
            response.headers.get("X-RateLimit-Remaining") == "0"
            or "Retry-After" in response.headers
            or "rate limit" in response.text[:4096].lower()
        )
    )


class GitHubGate:
    """One process-wide quota gate shared by inventory and detail requests."""

    def __init__(self, clock: Callable[[], float] = time):
        self.clock = clock
        self._lock = Lock()
        self._blocked_until = 0.0

    def request(self, client: httpx.Client, url: str, *, params: dict) -> httpx.Response:
        with self._lock:
            if self.clock() < self._blocked_until:
                raise UpstreamFailure("GitHub rate limit reached", self._blocked_until, True)
            response = client.get(url, params=params)
            if is_rate_limited(response) or response.headers.get("X-RateLimit-Remaining") == "0":
                self._blocked_until = max(
                    self._blocked_until, retry_deadline(response.headers, self.clock()))
            return response


def github_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        transport=transport, timeout=httpx.Timeout(5.0, connect=3.0),
        follow_redirects=False, headers={"Accept": "application/vnd.github+json",
                                        "User-Agent": "LKNZMZD-Control-Center/0.3.0"}
    )


def parse_repository(raw: dict) -> Repository | None:
    if not isinstance(raw, dict):
        raise ValueError("Invalid repository record")
    name = raw.get("name")
    if not isinstance(name, str) or not name.upper().startswith(PREFIX):
        return None
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name):
        raise ValueError("Invalid repository name")
    if raw.get("private") is not False:
        return None
    full_name = raw.get("full_name")
    if not isinstance(full_name, str) or full_name.casefold() != f"{OWNER}/{name}".casefold():
        return None
    return Repository(
        name=name,
        url=f"https://github.com/{OWNER}/{name}",
        description=raw.get("description"),
        language=raw.get("language"),
        default_branch=raw["default_branch"],
        pushed_at=raw.get("pushed_at"),
        open_items=raw["open_issues_count"],
        stars=raw["stargazers_count"],
        archived=raw["archived"],
    )


class GitHubInventory:
    def __init__(self, *, clock: Callable[[], float] = time,
                 transport: httpx.BaseTransport | None = None,
                 gate: GitHubGate | None = None):
        self.clock = clock
        self.transport = transport
        self.gate = gate or GitHubGate(clock)
        self._lock = Lock()
        self._snapshot: Snapshot | None = None
        self._next_attempt = 0.0
        self._failure: UpstreamFailure | None = None

    def _fetch(self) -> tuple[Snapshot, float]:
        repos: dict[str, Repository] = {}
        incomplete = False
        next_attempt = 0.0
        with github_client(self.transport) as client:
            for page in range(1, MAX_PAGES + 1):
                response = self.gate.request(client, URL, params={"type": "owner", "sort": "full_name",
                                                   "direction": "asc", "per_page": PAGE_SIZE,
                                                   "page": page})
                now = self.clock()
                if response.status_code != 200:
                    limited = is_rate_limited(response)
                    reason = "GitHub rate limit reached" if limited else f"GitHub returned HTTP {response.status_code}"
                    raise UpstreamFailure(reason, retry_deadline(response.headers, now), limited)
                payload = response.json()
                if not isinstance(payload, list) or len(payload) > PAGE_SIZE:
                    raise ValueError("Invalid GitHub response")
                for raw in payload:
                    repo = parse_repository(raw)
                    if repo:
                        repos[repo.name.casefold()] = repo
                more = len(payload) == PAGE_SIZE or "next" in response.links
                if response.headers.get("X-RateLimit-Remaining") == "0":
                    next_attempt = retry_deadline(response.headers, now)
                    if more:
                        raise UpstreamFailure("GitHub rate limit reached during pagination",
                                              next_attempt, True)
                if not more:
                    break
                if page == MAX_PAGES:
                    incomplete = True
        snapshot = Snapshot(fetched_at=utc(self.clock()), repositories=tuple(
            sorted(repos.values(), key=lambda repo: repo.name.casefold())
        ), possibly_incomplete=incomplete)
        return snapshot, next_attempt

    def get(self, enabled: bool) -> Inventory:
        if not enabled:
            return Inventory(status="disabled", reason="Public GitHub integration is disabled")
        # Serialize requests so concurrent refreshes cannot bypass the cache/cooldown.
        with self._lock:
            now = self.clock()
            if now >= self._next_attempt:
                try:
                    snapshot, upstream_retry = self._fetch()
                    self._snapshot = snapshot
                    self._next_attempt = max(self.clock() + TTL, upstream_retry)
                    self._failure = None
                except UpstreamFailure as exc:
                    self._failure = exc
                    self._next_attempt = max(self.clock() + ERROR_COOLDOWN, exc.retry_at)
                except (httpx.HTTPError, ValueError, TypeError, KeyError, ImportError):
                    # Never expose upstream response bodies, network details or secrets.
                    self._failure = UpstreamFailure("GitHub data unavailable or invalid",
                                                    self.clock() + ERROR_COOLDOWN)
                    self._next_attempt = self._failure.retry_at
            now = self.clock()
            snapshot = self._snapshot
            if snapshot and now - snapshot.fetched_at.timestamp() > MAX_STALE:
                snapshot = None
            if self._failure:
                status = "stale" if snapshot else ("rate_limited" if self._failure.limited else "unavailable")
                return Inventory(status=status, snapshot=snapshot, reason=self._failure.reason,
                                 next_attempt_at=utc(self._next_attempt))
            # A successful fetch can exhaust the remaining quota. Do not label an
            # old retained snapshot fresh while waiting for GitHub's reset.
            if snapshot and now - snapshot.fetched_at.timestamp() >= TTL:
                return Inventory(status="stale", snapshot=snapshot, reason="Waiting for GitHub quota reset",
                                 next_attempt_at=utc(self._next_attempt))
            if snapshot is None:
                return Inventory(status="unavailable", reason="No recent repository snapshot",
                                 next_attempt_at=utc(self._next_attempt))
            return Inventory(status="fresh", snapshot=snapshot, next_attempt_at=utc(self._next_attempt))


inventory = GitHubInventory()


def get_inventory() -> Inventory:
    return inventory.get(os.getenv("CONTROL_GITHUB_ENABLED") == "1")
