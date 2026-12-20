# LKNZMZD Control Center

Version 0.4.0 — server infrastructure intelligence.

A read-only operations dashboard for a portfolio of independent applications. It displays configured projects, categories, monitoring coverage and the health of its own API. It does not claim that a project is online unless a future integration provides evidence.

## Quick start (Windows PowerShell)

Requires Python 3.12 and Node.js 22.12+ (or a supported newer LTS).

```powershell
git clone https://github.com/lknzmzd/LKNZMZD-CONTROL-CENTER.git
cd LKNZMZD-CONTROL-CENTER
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

In another terminal, from the repository root:

```powershell
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:5173. Vite proxies /api to the local backend. To customize your registry, copy backend/projects.example.json to backend/projects.local.json and restart the API. The example is illustrative, not a live inventory.

## Optional GitHub intelligence

The GitHub panel is disabled by default. To enable it, stop the backend, then run in its PowerShell terminal:

```powershell
$env:CONTROL_GITHUB_ENABLED = "1"
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

Open the dashboard and select **GitHub intelligence**. The GET /api/github/repositories endpoint reads public repositories owned by `lknzmzd` whose names begin with `LKNZMZD-`. This release deliberately does not request private repositories or require a token. It only lists repository metadata, including last push, default branch, language, open issues + PRs, stars and archive status. Select a repository’s **Inspect** button for on-demand development activity. It does not report deployment health.

The integration uses a dedicated process-local cache (five minutes), caps scans at five pages of 100 public repositories, and labels potentially incomplete snapshots. It observes GitHub retry/reset headers; partial failures retain the last successful snapshot as stale for at most 24 hours. An empty successful scan is distinct from an unavailable scan. Refresh requests reuse the cache/cooldown; restarting the service clears it. GitHub network access is required when the integration is enabled.

Public data API: https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user  
Rate-limit handling: https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api

## Release and development intelligence

- Select **Inspect** beside a discovered public repository. The activity API retrieves the latest full published GitHub release (excluding draft/prerelease entries and ordinary tags), up to five default-branch commits, and up to five recent default-branch GitHub Actions workflow runs.
- The development timeline aligns release publication, commit dates and workflow creation times; each source has a separate evidence timestamp and fresh/stale/unavailable state.
- Failed-run counts apply only to the returned sample (completed failures, timeouts and startup failures). A pending, canceled or absent run is not a successful build. This is not a combined CI status for HEAD or a deployment-health signal.
- GitHub latest-release 404 means no latest full release was confirmed; other endpoint failures are not presented as empty results.
- The inventory highlights nonarchived repositories with no push for at least 30 days as of the snapshot time. This is a review signal, not proof of abandonment; unknown dates have a separate filter.
- GET /api/github/repositories/{name}/activity accepts only public inventory members within the configured owner/prefix. No credentials, writes, arbitrary destinations, background polling, or repository-wide fan-out.
- Release, commit and workflow caches are independent. Refresh obeys the five-minute TTL, failure cooldown and GitHub retry/reset headers. A shared process-local quota gate covers inventory and activity; stale section data expires after 24 hours. LRU cache holds at most 32 repository/branch combinations and is cleared by restart.

References: https://docs.github.com/en/rest/releases/releases#get-the-latest-release and https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-repository

## Server infrastructure telemetry (opt-in)

The telemetry API is disabled until explicitly configured. It is local-only, not a hosted monitoring service. It receives real CPU, RAM, configured disk, boot time and aggregate network counters from a small collector. Optional exact systemd service names are checked locally using a read-only status command; no start, stop, restart, shell or remote commands are available.

### Linux server setup (development / private access only)

From the repository root, create a Python environment and install dependencies:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
```

Generate a private environment file outside the repository. This example creates a new file without overwriting an existing configuration; replace the example host label if desired.

```bash
mkdir -p "$HOME/.config/lknzmzd-control-center"
chmod 700 "$HOME/.config/lknzmzd-control-center"
umask 077
python - <<'PYCONFIG'
import json, pathlib, secrets
path = pathlib.Path.home() / ".config/lknzmzd-control-center/telemetry.env"
token = secrets.token_urlsafe(32)
with path.open("x", encoding="utf-8") as file:
    file.write("export CONTROL_TELEMETRY_HOSTS='" + json.dumps({"server-a": token}) + "'\n")
    file.write("export CONTROL_COLLECTOR_HOST_ID=server-a\n")
    file.write("export CONTROL_COLLECTOR_TOKEN=" + token + "\n")
    file.write("export CONTROL_COLLECTOR_DISK=/\n")
    file.write("export CONTROL_COLLECTOR_INTERVAL=30\n")
PYCONFIG
```

In one terminal (from repository root), start a **single-worker** backend:

```bash
. "$HOME/.config/lknzmzd-control-center/telemetry.env"
.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

In another terminal, launch the local collector as an unprivileged user:

```bash
. "$HOME/.config/lknzmzd-control-center/telemetry.env"
# Optional: use your real exact service names, or omit this line.
export CONTROL_COLLECTOR_SERVICES="nginx.service"
.venv/bin/python -m collector.agent
```

In another terminal run the development dashboard:

```bash
cd frontend
npm ci
npm run dev
```

Open the dashboard locally, or use an authenticated SSH local port forward to the development UI on the server. Keep both backend and frontend bound to loopback; do not put them behind a public proxy, tunnel or Cloudflare Pages deployment. The dashboard has no user login yet. For a separate remote collector, a manually configured authenticated SSH tunnel may map its local collector port to the backend loopback port; no direct remote HTTP ingestion is supported.

### Behavior and boundaries

- Backend allowlist: at most 16 host IDs, each with a distinct 32–128-character token. Unknown hosts and incorrect credentials return 401; only valid reports are accepted. Credential and sample data must remain outside Git. Store each remote collector's own token only, never the entire backend allowlist.
- Reports are validated, limited to 16 KiB, at least 10 seconds apart per host, and must be within 120 seconds of the server clock. Duplicate/out-of-order reports are rejected. Collector defaults to 30 seconds; configure 15–60 seconds. Keep clocks synchronized.
- Reporting requires a received and sampled report within 90 seconds. Missing/old reports are **stale**, not proof of an offline server. Memory and disk history are limited to 360 points per host and 24 hours, whichever is reached first; all data is lost on backend restart. No database or multi-worker coordination yet.
- RAM usage is total minus available; disk is one explicitly configured filesystem's used/total. Network rates use deltas of aggregate OS counters and may include loopback or virtual interfaces. First samples, counter resets, boot changes and long gaps have unknown rates. Service states are local systemd observations, not end-to-end availability checks; invalid/missing/unsupported services are unknown.
- The collector's HTTP destination is fixed to 127.0.0.1 with a configurable port. No environment proxy, redirects, credential in URLs, polling external destinations, or arbitrary shell commands. GET /api/telemetry and POST /api/telemetry/{host_id} reject non-loopback client addresses. Loopback is a development boundary, not a substitute for application authentication; never expose these endpoints directly or through an untrusted reverse proxy.
- Optional environment variables: CONTROL_COLLECTOR_PORT (8000), CONTROL_COLLECTOR_INTERVAL (30), CONTROL_COLLECTOR_DISK (system root), CONTROL_COLLECTOR_SERVICES (comma-separated exact .service names, maximum 16). CONTROL_TELEMETRY_HOSTS is the backend-only JSON allowlist.
- The dashboard polls local telemetry every 15 seconds when enabled, can pause polling, and never substitutes example values for a missing measurement.

## Verification

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
cd frontend
npm test
npm run build
```

## Boundaries

- No remote execution, stored credentials, arbitrary server probes, financial data, or GitHub tokens. The opt-in GitHub endpoint makes read-only public requests to a fixed API host.
- GET /api/health reports only Control Center's API; GET /api/projects returns the validated registry.
- Project health is explicitly unmonitored. Errors are surfaced instead of fabricated metrics.
- Local development only: no authentication or production hosting configured. Do not bind to a public interface or expose it via a reverse proxy.
- Never commit the local registry, credentials, or infrastructure configuration. Frontend dependencies are locked; Python dependency locking and deployment hardening remain outstanding.

See docs/ROADMAP.md.
