import json
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import app
from backend.telemetry import (TelemetryStore, TelemetryError, ConfigurationError, Sample,
    parse_hosts, MAX_POINTS, MAX_AGE, MAX_BODY)
from collector.agent import Settings, collect, send, service_state, settings_from_env

TOKEN = "a"*48
OTHER = "b"*48


def sample(now, **updates):
    data = {"sampled_at": datetime.fromtimestamp(now, timezone.utc),
            "boot_at": datetime.fromtimestamp(1700000000, timezone.utc),
            "cpu_percent":25.0, "memory_total_bytes":1000,"memory_available_bytes":600,
            "disk_total_bytes":2000,"disk_used_bytes":1000, "network_sent_bytes":10000,
            "network_received_bytes":20000,"services":{"app.service":"active"}}
    return Sample(**{**data, **updates})


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.now=1800000000.0
        self.store=TelemetryStore({"server-a":TOKEN,"server-b":OTHER},clock=lambda:self.now)

    def test_config(self):
        self.assertEqual(parse_hosts(None),{})
        self.assertEqual(parse_hosts(json.dumps({"server-a":TOKEN})),{"server-a":TOKEN})
        for raw in ('{}','[]','bad',json.dumps({"Server":TOKEN}),json.dumps({"server":"short"}),
                    json.dumps({"a":TOKEN,"b":TOKEN}), '{"a":"'+TOKEN+'","a":"'+OTHER+'"}'):
            with self.subTest(raw=raw):
                with self.assertRaises(ConfigurationError):parse_hosts(raw)

    def test_disabled_and_invalid_config(self):
        self.assertEqual(TelemetryStore({}).view().status,"disabled")
        self.assertEqual(TelemetryStore({},misconfigured=True).view().status,"misconfigured")

    def test_credentials_are_scoped_and_not_exposed(self):
        self.store.authorize("server-a","Bearer "+TOKEN)
        for host, auth in (("server-a","Bearer "+OTHER),("unknown","Bearer "+TOKEN),("server-a",None)):
            with self.assertRaises(TelemetryError) as err:self.store.authorize(host,auth)
            self.assertEqual(err.exception.status,401)
        self.assertNotIn(TOKEN,self.store.view().model_dump_json())
        self.assertNotIn(OTHER,self.store.view().model_dump_json())

    def test_initial_state(self):
        view=self.store.view()
        self.assertTrue(all(h.status=="never_reported" and h.latest is None for h in view.hosts))

    def test_metrics_and_rates(self):
        self.store.record("server-a",sample(self.now))
        first=self.store.view().hosts[0]
        self.assertEqual(first.status,"reporting")
        self.assertAlmostEqual(first.latest.memory_percent,40)
        self.assertEqual(first.latest.disk_percent,50)
        self.assertIsNone(first.latest.sent_bytes_per_second)
        self.now+=30
        self.store.record("server-a",sample(self.now,network_sent_bytes=13000,network_received_bytes=26000))
        latest=self.store.view().hosts[0].latest
        self.assertEqual(latest.sent_bytes_per_second,100)
        self.assertEqual(latest.received_bytes_per_second,200)
        self.assertEqual(latest.services,{"app.service":"active"})
        self.assertEqual(latest.uptime_seconds,int(self.now-1700000000))
        self.assertEqual(self.store.view().hosts[1].status,"never_reported")

    def test_rate_reset_and_reboot(self):
        self.store.record("server-a",sample(self.now))
        self.now+=30
        self.store.record("server-a",sample(self.now,network_sent_bytes=1,network_received_bytes=2))
        self.assertIsNone(self.store.view().hosts[0].latest.sent_bytes_per_second)
        self.now+=30
        self.store.record("server-a",sample(self.now,boot_at=datetime.fromtimestamp(self.now-10,timezone.utc)))
        self.assertIsNone(self.store.view().hosts[0].latest.received_bytes_per_second)

    def test_long_gap_no_rate(self):
        self.store.record("server-a",sample(self.now))
        self.now+=301
        self.store.record("server-a",sample(self.now,network_sent_bytes=20000))
        self.assertIsNone(self.store.view().hosts[0].latest.sent_bytes_per_second)

    def test_replay_and_frequency_and_skew(self):
        first=sample(self.now)
        self.store.record("server-a",first)
        with self.assertRaises(TelemetryError) as err:self.store.record("server-a",first)
        self.assertEqual(err.exception.status,409)
        self.now+=1
        with self.assertRaises(TelemetryError) as err:self.store.record("server-a",sample(self.now))
        self.assertEqual(err.exception.status,429)
        self.now+=30
        with self.assertRaises(TelemetryError) as err:self.store.record("server-a",sample(self.now+121))
        self.assertEqual(err.exception.status,422)
        self.assertEqual(len(self.store.view().hosts[0].history),1)

    def test_stale_and_expiry(self):
        self.store.record("server-a",sample(self.now))
        self.now+=91
        self.assertEqual(self.store.view().hosts[0].status,"stale")
        self.now+=MAX_AGE
        host=self.store.view().hosts[0]
        self.assertEqual(host.status,"stale")
        self.assertIsNone(host.latest)
        self.assertEqual(host.history,[])
        self.assertIsNotNone(host.last_received_at)

    def test_already_delayed_sample_is_stale(self):
        self.store.record("server-a",sample(self.now-100))
        self.assertEqual(self.store.view().hosts[0].status,"stale")

    def test_history_bounded(self):
        for i in range(MAX_POINTS+10):
            self.store.record("server-a",sample(self.now));self.now+=15
        self.assertEqual(len(self.store.view().hosts[0].history),MAX_POINTS)

    def test_concurrent_duplicate_only_accepted_once(self):
        item=sample(self.now)
        def record(_):
            try:
                self.store.record("server-a",item)
                return True
            except TelemetryError:return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            result=list(pool.map(record,range(20)))
        self.assertEqual(result.count(True),1)

    def test_invalid_metrics(self):
        for values in ({"cpu_percent":101},{"cpu_percent":float("nan")},{"cpu_percent":True},
                       {"memory_available_bytes":1001},{"disk_used_bytes":2001},{"network_sent_bytes":-1},
                       {"services":{"--evil.service":"active"}},{"extra":1},
                       {"boot_at":datetime.fromtimestamp(self.now+1,timezone.utc)}):
            with self.subTest(values=values):
                with self.assertRaises(ValidationError):sample(self.now,**values)

    def test_api_auth_and_body_limit(self):
        with patch("backend.telemetry.store",self.store):
            client=TestClient(app,client=("127.0.0.1",12345))
            endpoint="/api/telemetry/server-a"
            self.assertEqual(client.post(endpoint,content="x"*(MAX_BODY+1)).status_code,401)
            auth={"Authorization":"Bearer "+TOKEN}
            self.assertEqual(client.post(endpoint,headers=auth,content="x"*(MAX_BODY+1)).status_code,413)
            self.assertEqual(client.post(endpoint,headers=auth,content="invalid").status_code,422)
            self.assertEqual(client.post(endpoint,headers=auth,content=sample(self.now).model_dump_json()).status_code,204)
            response=client.get("/api/telemetry")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["hosts"][0]["status"],"reporting")
            self.assertNotIn(TOKEN,response.text)
            self.assertEqual(client.delete(endpoint,headers=auth).status_code,405)

    def test_nonloopback_cannot_read_or_ingest(self):
        with patch("backend.telemetry.store",self.store):
            client=TestClient(app,client=("192.0.2.1",12345))
            self.assertEqual(client.get("/api/telemetry").status_code,403)
            self.assertEqual(client.post("/api/telemetry/server-a",headers={"Authorization":"Bearer "+TOKEN},
                content=sample(self.now).model_dump_json()).status_code,403)

    def test_disabled_api_does_not_accept_reports(self):
        with patch("backend.telemetry.store",TelemetryStore({})):
            client=TestClient(app,client=("::1",12345))
            self.assertEqual(client.get("/api/telemetry").json()["status"],"disabled")
            self.assertEqual(client.post("/api/telemetry/server-a").status_code,503)


class CollectorTests(unittest.TestCase):
    def test_configuration_rejects_bad_names_and_interval(self):
        env={"CONTROL_COLLECTOR_HOST_ID":"server-a","CONTROL_COLLECTOR_TOKEN":TOKEN,
             "CONTROL_COLLECTOR_SERVICES":"app.service,app.service,db.service"}
        with patch.dict(os.environ,env,clear=True):
            self.assertEqual(settings_from_env().services,("app.service","db.service"))
        for changes in ({"CONTROL_COLLECTOR_INTERVAL":"1"},{"CONTROL_COLLECTOR_SERVICES":"*.service"},
                        {"CONTROL_COLLECTOR_PORT":"65536"},{"CONTROL_COLLECTOR_TOKEN":"short"}):
            with patch.dict(os.environ,{**env,**changes},clear=True):
                with self.assertRaises(ValueError):settings_from_env()

    def test_service_check_only_exact_local_state(self):
        with patch("collector.agent.sys.platform","linux"), patch("collector.agent.subprocess.run") as runner:
            runner.return_value=subprocess.CompletedProcess([],0,"active\n","")
            self.assertEqual(service_state("app.service"),"active")
            self.assertEqual(runner.call_args.args[0][-2:],["--","app.service"])
            self.assertNotIn("shell",runner.call_args.kwargs)
            runner.return_value=subprocess.CompletedProcess([],4,"inactive\n","")
            self.assertEqual(service_state("missing.service"),"unknown")
            runner.side_effect=subprocess.TimeoutExpired("systemctl",1)
            self.assertEqual(service_state("app.service"),"unknown")
            count=runner.call_count
            self.assertEqual(service_state("*.service"),"unknown")
            self.assertEqual(runner.call_count,count)

    def test_send_fixed_loopback_no_secret_in_url(self):
        calls=[]
        def handler(req):
            calls.append(req);return httpx.Response(204)
        with httpx.Client(transport=httpx.MockTransport(handler),trust_env=False) as client:
            code=send(client,Settings("server-a",TOKEN,port=9000),sample(1800000000))
        self.assertEqual(code,204)
        self.assertEqual(str(calls[0].url),"http://127.0.0.1:9000/api/telemetry/server-a")
        self.assertEqual(calls[0].headers["Authorization"],"Bearer "+TOKEN)
        self.assertNotIn(TOKEN,calls[0].content.decode())
