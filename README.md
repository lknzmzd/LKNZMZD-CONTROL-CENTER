# LKNZMZD Control Center

Version 0.2.0 — public GitHub intelligence.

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

Open the dashboard and select **GitHub intelligence**. The GET /api/github/repositories endpoint reads public repositories owned by `lknzmzd` whose names begin with `LKNZMZD-`. This release deliberately does not request private repositories or require a token. It only lists repository metadata, including last push, default branch, language, open issues + PRs, stars and archive status. It does not report deployment status, release versions, or CI results.

The integration uses a dedicated process-local cache (five minutes), caps scans at five pages of 100 public repositories, and labels potentially incomplete snapshots. It observes GitHub retry/reset headers; partial failures retain the last successful snapshot as stale for at most 24 hours. An empty successful scan is distinct from an unavailable scan. Refresh requests reuse the cache/cooldown; restarting the service clears it. GitHub network access is required when the integration is enabled.

Public data API: https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user  
Rate-limit handling: https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api

## Verification

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
cd frontend
npm run build
```

## Boundaries

- No remote execution, credentials, server probes, financial data, or GitHub tokens. The opt-in GitHub endpoint makes read-only public requests to a fixed API host.
- GET /api/health reports only Control Center's API; GET /api/projects returns the validated registry.
- Project health is explicitly unmonitored. Errors are surfaced instead of fabricated metrics.
- Local development only: no authentication or production hosting configured. Do not bind to a public interface or expose it via a reverse proxy.
- Never commit the local registry, credentials, or infrastructure configuration. Frontend dependencies are locked; Python dependency locking and deployment hardening remain outstanding.

See docs/ROADMAP.md.
