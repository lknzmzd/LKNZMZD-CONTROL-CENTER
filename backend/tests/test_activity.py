from concurrent.futures import ThreadPoolExecutor
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import app
from backend.activity import ActivityService, CACHE_REPOSITORIES, choose_repository
from backend.github import GitHubGate, GitHubInventory, Inventory, Repository, Snapshot, TTL, MAX_STALE, utc

SHA = "a" * 40
DATE = "2026-12-19T11:00:00Z"


def repo(name="LKNZMZD-TEST", branch="main"):
    return Repository(name=name, url=f"https://github.com/lknzmzd/{name}", description=None,
        language="Python", default_branch=branch, pushed_at=DATE, open_items=0, stars=0, archived=False)


def release():
    return {"tag_name":"v1.2.0", "name":"Stable", "published_at":DATE,
            "draft":False,"prerelease":False,"html_url":"https://evil.example"}


def commit():
    return {"sha":SHA, "commit":{"message":"Fix bug\nprivate body","committer":{"date":DATE}},
            "html_url":"https://evil.example"}


def run(**kwargs):
    return {"id":12,"name":"Build","status":"completed","conclusion":"failure","event":"push",
            "created_at":DATE,"head_sha":SHA,"head_branch":"main","html_url":"https://evil.example",**kwargs}


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000.0
        self.responses = []
        self.calls = []
        def handler(request):
            self.calls.append(request)
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        self.transport = httpx.MockTransport(handler)
        self.gate = GitHubGate(lambda: self.now)
        self.service = ActivityService(gate=self.gate, clock=lambda:self.now, transport=self.transport)

    def reply(self, body, status=200, headers=None):
        self.responses.append(httpx.Response(status, json=body, headers=headers))

    def normal(self):
        self.reply(release())
        self.reply([commit()])
        self.reply({"workflow_runs":[run()]})

    def test_activity_success_canonical_links_and_branch(self):
        self.normal()
        result = self.service.get(repo(), "fresh")
        self.assertEqual(result.release.status, "fresh")
        self.assertEqual(result.release.data.release.tag, "v1.2.0")
        self.assertEqual(result.commits.data[0].message, "Fix bug")
        self.assertEqual(result.workflows.data[0].conclusion, "failure")
        self.assertNotIn("evil.example", result.model_dump_json())
        self.assertNotIn("private body", result.model_dump_json())
        self.assertEqual(self.calls[1].url.params["sha"], "main")
        self.assertEqual(self.calls[2].url.params["branch"], "main")
        self.assertTrue(all(c.method == "GET" and c.url.host == "api.github.com" and "authorization" not in c.headers for c in self.calls))

    def test_404_latest_and_empty_lists_are_distinct_from_unknown(self):
        self.reply({},404)
        self.reply([])
        self.reply({"workflow_runs":[]})
        result = self.service.get(repo(), "fresh")
        self.assertTrue(result.release.data.latest_endpoint_not_found)
        self.assertEqual(result.release.status,"fresh")
        self.assertEqual(result.commits.data, [])
        self.assertEqual(result.workflows.data, [])

    def test_409_commit_is_unavailable_not_empty(self):
        self.reply({},404);self.reply({},409);self.reply({"workflow_runs":[]})
        result = self.service.get(repo(), "fresh")
        self.assertEqual(result.commits.status, "unavailable")
        self.assertIsNone(result.commits.data)

    def test_cache_and_retry_are_per_section(self):
        self.reply(release());self.reply({},500);self.reply({"workflow_runs":[]})
        result = self.service.get(repo(),"fresh")
        self.assertEqual(result.commits.status,"unavailable")
        self.now += 60
        self.reply([commit()])
        result = self.service.get(repo(),"fresh")
        self.assertEqual(len(self.calls),4)
        self.assertEqual(result.commits.status,"fresh")
        self.assertEqual(result.release.status,"fresh")

    def test_partial_refresh_retains_only_failed_section(self):
        self.normal()
        original = self.service.get(repo(),"fresh")
        self.now += TTL
        self.reply({},500);self.reply([]);self.reply({"workflow_runs":[]})
        result = self.service.get(repo(),"fresh")
        self.assertEqual(result.release.status,"stale")
        self.assertEqual(result.release.fetched_at,original.release.fetched_at)
        self.assertEqual(result.release.data,original.release.data)
        self.assertEqual(result.commits.data,[])
        self.assertEqual(result.workflows.status,"fresh")

    def test_expired_data_removed(self):
        self.normal();self.service.get(repo(),"fresh")
        self.now += MAX_STALE + 1
        for _ in range(3):self.reply({},500)
        result = self.service.get(repo(),"fresh")
        self.assertIsNone(result.release.data)
        self.assertEqual(result.commits.status,"unavailable")

    def test_rate_limit_stops_other_sections_and_inventories(self):
        self.reply({},429,{"Retry-After":"900"})
        result = self.service.get(repo(),"fresh")
        self.assertEqual(result.release.status,"rate_limited")
        self.assertEqual(result.commits.status,"rate_limited")
        self.assertEqual(result.workflows.status,"rate_limited")
        inv = GitHubInventory(clock=lambda:self.now,transport=self.transport,gate=self.gate)
        self.assertEqual(inv.get(True).status,"rate_limited")
        self.assertEqual(len(self.calls),1)
        self.now += 899
        self.service.get(repo(),"fresh")
        self.assertEqual(len(self.calls),1)

    def test_successful_response_exhausting_quota_stops_details(self):
        self.reply(release(),headers={"X-RateLimit-Remaining":"0","X-RateLimit-Reset":str(int(self.now+900))})
        result = self.service.get(repo(),"fresh")
        self.assertEqual(result.release.status,"fresh")
        self.assertEqual(result.commits.status,"rate_limited")
        self.assertEqual(len(self.calls),1)
        self.now += TTL
        self.assertEqual(self.service.get(repo(),"fresh").release.status,"stale")

    def test_absurd_retry_after_is_safe(self):
        self.reply({},429,{"Retry-After":"9"*400})
        result=self.service.get(repo(),"fresh")
        self.assertEqual(result.release.status,"rate_limited")
        self.assertEqual(result.release.next_attempt_at.timestamp(),self.now+60)
        self.assertEqual(len(self.calls),1)

    def test_inventory_rate_limit_blocks_details(self):
        inv = GitHubInventory(clock=lambda:self.now,transport=self.transport,gate=self.gate)
        self.reply({},429,{"Retry-After":"600"})
        self.assertEqual(inv.get(True).status,"rate_limited")
        self.assertEqual(self.service.get(repo(),"stale").release.status,"rate_limited")
        self.assertEqual(len(self.calls),1)

    def test_invalid_payloads_fail_independently(self):
        self.reply({**release(),"prerelease":True});self.reply([{"sha":"../escape"}])
        self.reply({"workflow_runs":[run(head_branch="other")]})
        result = self.service.get(repo(),"fresh")
        self.assertEqual(result.release.status,"unavailable")
        self.assertEqual(result.commits.status,"unavailable")
        self.assertEqual(result.workflows.status,"unavailable")

    def test_network_failure_is_redacted_and_does_not_hide_other_sections(self):
        self.responses.append(httpx.ConnectError("secret proxy"))
        self.reply([]);self.reply({"workflow_runs":[]})
        result = self.service.get(repo(),"fresh")
        self.assertNotIn("secret proxy",result.model_dump_json())
        self.assertEqual(result.commits.status,"fresh")

    def test_concurrent_reads_share_cache(self):
        self.normal()
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(lambda _:self.service.get(repo(),"fresh"),range(12)))
        self.assertEqual(len(self.calls),3)
        self.assertTrue(all(r.release.status=="fresh" for r in result))

    def test_branch_switch_invalidates_cache(self):
        self.normal()
        self.service.get(repo(),"fresh")
        self.reply(release());self.reply([commit()]);self.reply({"workflow_runs":[run(head_branch="dev/next")]})
        result=self.service.get(repo(branch="dev/next"),"fresh")
        self.assertEqual(result.default_branch,"dev/next")
        self.assertEqual(self.calls[-1].url.params["branch"],"dev/next")

    def test_cache_bounded(self):
        for i in range(CACHE_REPOSITORIES+1):
            self.normal();self.service.get(repo(f"LKNZMZD-{i}"),"fresh")
        self.assertEqual(len(self.service._cache),CACHE_REPOSITORIES)

    def test_scope_and_selection(self):
        inv = Inventory(status="fresh",snapshot=Snapshot(fetched_at=utc(self.now),
            repositories=(repo(),),possibly_incomplete=False))
        self.assertEqual(choose_repository(inv,"lknzmzd-test"),repo())
        for name in ("other", "LKNZMZD-UNKNOWN", "LKNZMZD-../abc"):
            self.assertIsNone(choose_repository(inv,name))
        with self.assertRaises(ValueError):
            self.service.get(repo("LKNZMZD-../abc"),"fresh")
        self.assertEqual(self.calls,[])

    def test_endpoint_disabled(self):
        with patch.dict(os.environ,{"CONTROL_GITHUB_ENABLED":"0"}):
            self.assertEqual(TestClient(app).get("/api/github/repositories/LKNZMZD-TEST/activity").status_code,403)
        self.assertEqual(self.calls,[])

    def test_endpoint_unavailable_snapshot(self):
        with patch("backend.app.get_inventory",return_value=Inventory(status="unavailable")):
            self.assertEqual(TestClient(app).get("/api/github/repositories/LKNZMZD-TEST/activity").status_code,503)

    def test_endpoint_allows_only_inventory_members_and_serializes(self):
        current = Inventory(status="fresh",snapshot=Snapshot(fetched_at=utc(self.now),
            repositories=(repo(),),possibly_incomplete=False))
        self.normal()
        with patch("backend.app.get_inventory",return_value=current), patch("backend.app.activity",self.service):
            client = TestClient(app)
            self.assertEqual(client.get("/api/github/repositories/LKNZMZD-OTHER/activity").status_code,404)
            self.assertEqual(self.calls,[])
            response=client.get("/api/github/repositories/LKNZMZD-TEST/activity")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["release"]["data"]["release"]["tag"],"v1.2.0")
            self.assertEqual(response.json()["commits"]["data"][0]["sha"],SHA)
            self.assertEqual(client.post("/api/github/repositories/LKNZMZD-TEST/activity").status_code,405)
