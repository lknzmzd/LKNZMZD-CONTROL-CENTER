# Roadmap

- 0.1: local read-only foundation, validated registry, responsive dashboard.
- 0.2: opt-in public GitHub inventory; no token, bounded pagination, rate-limit handling, stale/error status. Private repository access remains out of scope.
- 0.3: on-demand latest full release, recent default-branch commits and workflow runs, evidence timeline, bounded sample failure detection, 30-day push-age filter and shared quota gate.
- 0.4: authenticated loopback telemetry collector with explicit host allowlist, CPU/RAM/disk/network/uptime and optional local systemd states, bounded in-memory history and stale reporting. Production deployment remains prohibited.
- 0.5: service health checks with fixed destinations, no arbitrary URL probing.
- 0.6: development activity and agent inventory; no autonomous deployment by default.
- 0.7: notifications and deduplication.
- 0.8: authentication, RBAC, audit events, backup and recovery.
- 0.9: scoped integrations with other LKNZMZD services.
- 1.0: production deployment only after security and reliability acceptance tests.

Do not expose earlier versions publicly. Keep applications independent and separate their data. No production credentials or network locations in the public repository.
