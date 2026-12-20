"""Read-only local resource sampler. Does not accept or execute remote instructions."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
import re
import subprocess
import sys
import time

import httpx
import psutil

from backend.telemetry import Sample, SERVICE_PATTERN, valid_host, valid_token


@dataclass(frozen=True)
class Settings:
    host_id: str
    token: str = field(repr=False)
    port: int = 8000
    interval: int = 30
    disk: str = "/"
    services: tuple[str, ...] = ()


def settings_from_env() -> Settings:
    host = os.getenv("CONTROL_COLLECTOR_HOST_ID", "")
    token = os.getenv("CONTROL_COLLECTOR_TOKEN", "")
    if not valid_host(host) or not valid_token(token):
        raise ValueError("Configure a valid collector host ID and token")
    port = int(os.getenv("CONTROL_COLLECTOR_PORT", "8000"))
    interval = int(os.getenv("CONTROL_COLLECTOR_INTERVAL", "30"))
    if not 1 <= port <= 65535 or not 15 <= interval <= 60:
        raise ValueError("Port must be valid; interval must be 15–60 seconds")
    services = tuple(dict.fromkeys(s.strip() for s in os.getenv("CONTROL_COLLECTOR_SERVICES", "").split(",") if s.strip()))
    if len(services) > 16 or any(not re.fullmatch(SERVICE_PATTERN, s) for s in services):
        raise ValueError("Configure at most 16 exact systemd .service names")
    disk = os.getenv("CONTROL_COLLECTOR_DISK", os.path.abspath(os.sep))
    return Settings(host_id=host, token=token, port=port, interval=interval, disk=disk, services=services)


def service_state(name: str) -> str:
    if not re.fullmatch(SERVICE_PATTERN, name) or not sys.platform.startswith("linux"):
        return "unknown"
    try:
        result = subprocess.run(["systemctl", "--no-pager", "--no-ask-password", "is-active", "--", name],
            capture_output=True, text=True, timeout=1, check=False)
        if result.returncode not in (0, 3):
            return "unknown"
        state = result.stdout.strip()
        return state if state in ("active", "inactive", "failed", "activating", "deactivating",
                                  "reloading", "maintenance", "refreshing") else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def collect(settings: Settings) -> Sample:
    services = {name: service_state(name) for name in settings.services}
    cpu = psutil.cpu_percent(interval=1.0)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(settings.disk)
    network = psutil.net_io_counters(nowrap=False)
    if network is None:
        raise RuntimeError("Network counters unavailable")
    return Sample(sampled_at=datetime.now(timezone.utc), boot_at=datetime.fromtimestamp(psutil.boot_time(), timezone.utc),
                  cpu_percent=cpu, memory_total_bytes=memory.total, memory_available_bytes=memory.available,
                  disk_total_bytes=disk.total, disk_used_bytes=disk.used,
                  network_sent_bytes=network.bytes_sent, network_received_bytes=network.bytes_recv,
                  services=services)


def send(client: httpx.Client, settings: Settings, sample: Sample) -> int:
    # Fixed loopback endpoint only; remote collectors can use a manually configured SSH tunnel.
    response = client.post(f"http://127.0.0.1:{settings.port}/api/telemetry/{settings.host_id}",
        headers={"Authorization": "Bearer " + settings.token, "Content-Type": "application/json"},
        content=sample.model_dump_json())
    return response.status_code


def main():
    try:
        settings = settings_from_env()
    except (ValueError, TypeError):
        print("Invalid collector configuration; see README.", file=sys.stderr)
        return 2
    try:
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
            while True:
                try:
                    code = send(client, settings, collect(settings))
                    if code in (401, 403, 422):
                        print(f"Collector stopped: HTTP {code}; check configuration and clock.", file=sys.stderr)
                        return 2
                    if code != 204:
                        print(f"Report not accepted: HTTP {code}; will retry next interval.", file=sys.stderr)
                except (httpx.HTTPError, OSError, RuntimeError, ValueError, psutil.Error):
                    print("Telemetry unavailable; will retry next interval.", file=sys.stderr)
                time.sleep(settings.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
