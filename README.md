# LKNZMZD Control Center

Version 0.1.0 — local development foundation.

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
npm install
npm run dev
```

Open http://127.0.0.1:5173. Vite proxies /api to the local backend. To customize your registry, copy backend/projects.example.json to backend/projects.local.json and restart the API. The example is illustrative, not a live inventory.

## Verification

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
cd frontend
npm run build
```

## Boundaries

- No remote execution, credentials, server probes, financial data, or GitHub tokens.
- GET /api/health reports only Control Center's API; GET /api/projects returns the validated registry.
- Project health is explicitly unmonitored. Errors are surfaced instead of fabricated metrics.
- Local development only: no authentication or production hosting configured. Do not bind to a public interface or expose it via a reverse proxy.
- Never commit the local registry, credentials, or infrastructure configuration. Dependencies have version ranges; reproducible locks and deployment hardening remain outstanding.

See docs/ROADMAP.md.
