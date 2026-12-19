from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import app
from backend.github import GitHubInventory, PAGE_SIZE, MAX_PAGES, TTL, MAX_STALE, retry_deadline


def record(name="LKNZMZD-TEST", **changes):
    return {"name": name, "full_name": "lknzmzd/" + name, "private": False,
            "description": "Demo", "language": "Python", "default_branch": "main",
            "pushed_at": "2026-01-01T10:00:00Z", "open_issues_count": 2,
            "stargazers_count": 1, "archived": False, **changes}


class GitHubTests(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000.0
        self.calls = []
        self.responses = []
        def handler(request):
            self.calls.append(request)
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        self.service = GitHubInventory(clock=lambda: self.now, transport=httpx.MockTransport(handler))

    def reply(self, body, status=200, headers=None):
        self.responses.append(httpx.Response(status, json=body, headers=headers))

    def test_disabled_no_network(self):
        self.assertEqual(self.service.get(False).status, "disabled")
        self.assertEqual(self.calls, [])

    def test_validated_public_scope_and_canonical_links(self):
        self.reply([record(html_url="https://evil.example"), record("unrelated"),
                    record("LKNZMZD-PRIVATE", private=True),
                    record("LKNZMZD-FOREIGN", full_name="other/LKNZMZD-FOREIGN")])
        result = self.service.get(True)
        self.assertEqual(result.status, "fresh")
        self.assertEqual(len(result.snapshot.repositories), 1)
        repo = result.snapshot.repositories[0]
        self.assertEqual(repo.url, "https://github.com/lknzmzd/LKNZMZD-TEST")
        self.assertEqual(repo.pushed_at.tzinfo, timezone.utc)
        self.assertEqual(self.calls[0].method, "GET")
        self.assertEqual(self.calls[0].url.host, "api.github.com")
        self.assertNotIn("authorization", self.calls[0].headers)

    def test_cache_and_refresh(self):
        self.reply([record()])
        first = self.service.get(True)
        self.now += TTL - 1
        self.assertEqual(self.service.get(True), first)
        self.assertEqual(len(self.calls), 1)
        self.now += 1
        self.reply([])
        self.assertEqual(self.service.get(True).snapshot.repositories, ())
        self.assertEqual(len(self.calls), 2)

    def test_pagination_deduplication(self):
        self.reply([record(f"LKNZMZD-{i}") for i in range(PAGE_SIZE)])
        self.reply([record("LKNZMZD-0"), record("LKNZMZD-EXTRA")])
        result = self.service.get(True)
        self.assertEqual(len(result.snapshot.repositories), PAGE_SIZE + 1)
        self.assertFalse(result.snapshot.possibly_incomplete)
        self.assertEqual(self.calls[1].url.params["page"], "2")

    def test_pagination_cap(self):
        for page in range(MAX_PAGES):
            self.reply([record(f"LKNZMZD-{page}-{i}") for i in range(PAGE_SIZE)])
        result = self.service.get(True)
        self.assertTrue(result.snapshot.possibly_incomplete)
        self.assertEqual(len(self.calls), MAX_PAGES)

    def test_rate_limit_respects_reset(self):
        self.reply({"message": "rate limit"}, 403, {"X-RateLimit-Remaining": "0",
                   "X-RateLimit-Reset": str(int(self.now + 900))})
        result = self.service.get(True)
        self.assertEqual(result.status, "rate_limited")
        self.assertEqual(result.next_attempt_at.timestamp(), self.now + 900)
        self.now += 899
        self.assertEqual(self.service.get(True).status, "rate_limited")
        self.assertEqual(len(self.calls), 1)

    def test_429_retry_after(self):
        self.reply({}, 429, {"Retry-After": "240"})
        result = self.service.get(True)
        self.assertEqual(result.status, "rate_limited")
        self.assertEqual(result.next_attempt_at.timestamp(), self.now + 240)

    def test_success_exhausts_quota(self):
        self.reply([record()], headers={"X-RateLimit-Remaining":"0",
                   "X-RateLimit-Reset":str(int(self.now + 900))})
        self.assertEqual(self.service.get(True).status, "fresh")
        self.now += TTL
        self.assertEqual(self.service.get(True).status, "stale")
        self.assertEqual(len(self.calls), 1)

    def test_partial_failure_does_not_replace_snapshot(self):
        self.reply([record("LKNZMZD-OLD")])
        old = self.service.get(True).snapshot
        self.now += TTL
        self.reply([record(f"LKNZMZD-{i}") for i in range(PAGE_SIZE)])
        self.reply({"message": "private details"}, 500)
        result = self.service.get(True)
        self.assertEqual(result.status, "stale")
        self.assertEqual(result.snapshot, old)
        self.assertNotIn("private details", result.model_dump_json())

    def test_stale_expiration(self):
        self.reply([record()])
        self.service.get(True)
        self.now += MAX_STALE + 1
        self.reply({}, 500)
        result = self.service.get(True)
        self.assertEqual(result.status, "unavailable")
        self.assertIsNone(result.snapshot)

    def test_malformed_data(self):
        self.reply({"unexpected": "private payload"})
        result = self.service.get(True)
        self.assertEqual(result.status, "unavailable")
        self.assertNotIn("private payload", result.model_dump_json())

    def test_network_failure(self):
        self.responses.append(httpx.ConnectError("private host"))
        result = self.service.get(True)
        self.assertEqual(result.status, "unavailable")
        self.assertNotIn("private host", result.model_dump_json())

    def test_missing_proxy_dependency_is_redacted(self):
        with patch("backend.github.httpx.Client", side_effect=ImportError("private proxy detail")):
            result = self.service.get(True)
        self.assertEqual(result.status, "unavailable")
        self.assertNotIn("private proxy detail", result.model_dump_json())

    def test_redirect_is_not_followed(self):
        self.reply({}, 302, {"Location": "https://elsewhere.example"})
        self.assertEqual(self.service.get(True).status, "unavailable")
        self.assertEqual(len(self.calls), 1)

    def test_concurrent_requests_share_one_fetch(self):
        self.reply([record()])
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(lambda _: self.service.get(True), range(20)))
        self.assertTrue(all(item.status == "fresh" for item in result))
        self.assertEqual(len(self.calls), 1)

    def test_malformed_retry_headers(self):
        self.assertEqual(retry_deadline(httpx.Headers({"Retry-After":"bad",
            "X-RateLimit-Remaining":"0","X-RateLimit-Reset":"bad"}), self.now), self.now + 60)

    def test_api_disabled_by_default_and_read_only(self):
        with patch.dict(os.environ, {"CONTROL_GITHUB_ENABLED":"0"}):
            client = TestClient(app)
            self.assertEqual(client.get("/api/github/repositories").json()["status"], "disabled")
            self.assertEqual(client.post("/api/github/repositories").status_code, 405)

    def test_empty_snapshot_distinct_from_unavailable(self):
        self.reply([])
        result = self.service.get(True)
        self.assertEqual(result.status, "fresh")
        self.assertEqual(result.snapshot.repositories, ())
