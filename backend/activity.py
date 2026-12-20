"""Public repository activity, fetched on demand with independent section caches."""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
import re
from threading import Lock
from time import time
from typing import Callable, Generic, Literal, TypeVar
from urllib.parse import quote

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.github import (
    ERROR_COOLDOWN, MAX_STALE, OWNER, TTL, GitHubGate, Inventory, Repository,
    UpstreamFailure, github_client, inventory, is_rate_limited, retry_deadline, utc,
)

LIMIT = 5
CACHE_REPOSITORIES = 32
T = TypeVar("T")
State = Literal["fresh", "stale", "unavailable", "rate_limited"]


class Release(BaseModel):
    model_config = ConfigDict(frozen=True)
    tag: str
    name: str
    published_at: AwareDatetime
    url: str


class Commit(BaseModel):
    model_config = ConfigDict(frozen=True)
    sha: str
    message: str
    committed_at: AwareDatetime
    url: str


class WorkflowRun(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int = Field(gt=0)
    name: str
    status: str
    conclusion: str | None
    event: str
    created_at: AwareDatetime
    head_sha: str
    url: str


class Section(BaseModel, Generic[T]):
    status: State
    data: T | None = None
    fetched_at: datetime | None = None
    reason: str | None = None
    next_attempt_at: datetime


class ReleaseResult(BaseModel):
    release: Release | None = None
    latest_endpoint_not_found: bool = False


class Activity(BaseModel):
    repository: str
    default_branch: str
    inventory_status: Literal["fresh", "stale"]
    release: Section[ReleaseResult]
    commits: Section[list[Commit]]
    workflows: Section[list[WorkflowRun]]


@dataclass
class Cached:
    value: object = None
    fetched: float | None = None
    retry_at: float = 0
    failure: UpstreamFailure | None = None


def short_text(value: object, max_len: int = 200) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid text")
    return value.strip()[:max_len]


def git_sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", value):
        raise ValueError("Invalid commit SHA")
    return value.lower()


def parse_release(raw, base: str) -> ReleaseResult:
    if not isinstance(raw, dict) or raw.get("draft") is not False or raw.get("prerelease") is not False:
        raise ValueError("Invalid published release")
    tag = raw["tag_name"]
    if not isinstance(tag, str) or not tag or len(tag) > 1024:
        raise ValueError("Invalid release tag")
    # Keep the full tag for the link; never follow an upstream-supplied URL.
    return ReleaseResult(release=Release(tag=tag, name=short_text(raw.get("name") or tag),
        published_at=raw["published_at"], url=f"{base}/releases/tag/{quote(tag, safe='')}"))


def parse_commits(raw, base: str) -> list[Commit]:
    if not isinstance(raw, list) or len(raw) > LIMIT:
        raise ValueError("Invalid commit list")
    result = []
    for item in raw:
        sha = git_sha(item["sha"])
        commit = item["commit"]
        raw_message = commit["message"]
        if not isinstance(raw_message, str):
            raise ValueError("Invalid commit message")
        message = next((line.strip()[:200] for line in raw_message.splitlines() if line.strip()), "(No commit message)")
        result.append(Commit(sha=sha, message=message, committed_at=commit["committer"]["date"],
                             url=f"{base}/commit/{sha}"))
    return result


def parse_runs(raw, base: str, branch: str) -> list[WorkflowRun]:
    if not isinstance(raw, dict) or not isinstance(raw.get("workflow_runs"), list) or len(raw["workflow_runs"]) > LIMIT:
        raise ValueError("Invalid workflow list")
    result = []
    for run in raw["workflow_runs"]:
        if run.get("head_branch") != branch or type(run.get("id")) is not int or run["id"] <= 0:
            raise ValueError("Invalid workflow run")
        conclusion = run.get("conclusion")
        if conclusion is not None:
            conclusion = short_text(conclusion, 50)
        result.append(WorkflowRun(id=run["id"], name=short_text(run["name"]),
            status=short_text(run["status"], 50), conclusion=conclusion,
            event=short_text(run["event"], 50), created_at=run["created_at"],
            head_sha=git_sha(run["head_sha"]), url=f"{base}/actions/runs/{run['id']}"))
    return result


class ActivityService:
    def __init__(self, *, gate: GitHubGate, clock: Callable[[], float] = time,
                 transport: httpx.BaseTransport | None = None):
        self.gate, self.clock, self.transport = gate, clock, transport
        self._lock = Lock()
        self._cache: OrderedDict[tuple[str, str], dict[str, Cached]] = OrderedDict()

    def _section(self, client: httpx.Client | None, entry: Cached, path: str,
                 params: dict, parser: Callable, special: int | None = None,
                 empty: object = None) -> Section:
        now = self.clock()
        if now >= entry.retry_at:
            try:
                if client is None:
                    raise UpstreamFailure("GitHub client unavailable", now + ERROR_COOLDOWN)
                response = self.gate.request(client, path, params=params)
                now = self.clock()
                if response.status_code == special:
                    value = empty
                elif response.status_code == 200:
                    value = parser(response.json())
                else:
                    limited = is_rate_limited(response)
                    reason = "GitHub rate limit reached" if limited else f"GitHub returned HTTP {response.status_code}"
                    raise UpstreamFailure(reason, retry_deadline(response.headers, now), limited)
                entry.value, entry.fetched, entry.failure = value, self.clock(), None
                entry.retry_at = entry.fetched + TTL
                if response.headers.get("X-RateLimit-Remaining") == "0":
                    entry.retry_at = max(entry.retry_at, retry_deadline(response.headers, now))
            except UpstreamFailure as exc:
                entry.failure = exc
                entry.retry_at = max(self.clock() + ERROR_COOLDOWN, exc.retry_at)
            except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, IndexError, ImportError):
                entry.failure = UpstreamFailure("GitHub activity unavailable or invalid", self.clock() + ERROR_COOLDOWN)
                entry.retry_at = entry.failure.retry_at
        now = self.clock()
        retained = entry.fetched is not None and now - entry.fetched <= MAX_STALE
        if entry.failure:
            status = "stale" if retained else ("rate_limited" if entry.failure.limited else "unavailable")
            reason = entry.failure.reason
        elif retained:
            status = "fresh" if now - entry.fetched < TTL else "stale"
            reason = None if status == "fresh" else "Waiting for GitHub quota reset"
        else:
            status, reason = "unavailable", "No recent activity snapshot"
        return Section(status=status, data=entry.value if retained else None,
                       fetched_at=utc(entry.fetched) if retained else None,
                       reason=reason, next_attempt_at=utc(entry.retry_at))

    def get(self, repo: Repository, inventory_status: Literal["fresh", "stale"]) -> Activity:
        if not re.fullmatch(r"LKNZMZD-[A-Za-z0-9._-]{1,92}", repo.name, re.IGNORECASE):
            raise ValueError("Repository outside allowed scope")
        # Never route by a user-supplied URL or branch path. Branch is a query parameter.
        key = (repo.name.casefold(), repo.default_branch)
        root = f"https://api.github.com/repos/{OWNER}/{repo.name}"
        base = f"https://github.com/{OWNER}/{repo.name}"
        with self._lock:
            cache = self._cache.setdefault(key, {n: Cached() for n in ("release", "commits", "workflows")})
            self._cache.move_to_end(key)
            while len(self._cache) > CACHE_REPOSITORIES:
                self._cache.popitem(last=False)
            try:
                client = github_client(self.transport)
            except (ImportError, ValueError):
                client = None
            try:
                release = self._section(client, cache["release"], root + "/releases/latest", {},
                    lambda raw: parse_release(raw, base), 404, ReleaseResult(latest_endpoint_not_found=True))
                commits = self._section(client, cache["commits"], root + "/commits",
                    {"sha": repo.default_branch, "per_page": LIMIT}, lambda raw: parse_commits(raw, base))
                workflows = self._section(client, cache["workflows"], root + "/actions/runs",
                    {"branch": repo.default_branch, "per_page": LIMIT},
                    lambda raw: parse_runs(raw, base, repo.default_branch))
                return Activity(repository=repo.name, default_branch=repo.default_branch,
                    inventory_status=inventory_status, release=release, commits=commits, workflows=workflows)
            finally:
                if client is not None:
                    client.close()


activity = ActivityService(gate=inventory.gate)


def choose_repository(snapshot: Inventory, name: str) -> Repository | None:
    if not re.fullmatch(r"LKNZMZD-[A-Za-z0-9._-]{1,92}", name, re.IGNORECASE):
        return None
    if not snapshot.snapshot:
        return None
    return next((repo for repo in snapshot.snapshot.repositories
                 if repo.name.casefold() == name.casefold()), None)
