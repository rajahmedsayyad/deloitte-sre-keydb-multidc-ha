# Implementation & Testing Plan (Phases 2–6)

## 1. Mandatory 10-Point Working Method (Applied at Every Step)

Before executing any change in Phases 2–6, we document:
1. **What are we implementing?**
2. **Which tool are we using?**
3. **Why are we using that tool?**
4. **What is the upstream dependency?**
5. **What is the downstream dependency?**
6. **What command or configuration is being executed?**
7. **What output should I expect?**
8. **How do I validate success?**
9. **What could go wrong?**
10. **How do we troubleshoot it?**

---

## 2. Phase Roadmap (Remaining ~5.5 Hours)

### Phase 2 — Docker Compose & KeyDB Deployment (~50 min)
- **Prerequisite:** Verify Docker Hub pull works for pinned `eqalpha/keydb:x86_64_v6.3.4` (resolve Docker Desktop credential error first).
- **Deliverables:**
  - `config/keydb.conf` (base config, `maxmemory 64mb`, `appendonly yes`, `server-threads 2`, `repl-diskless-sync yes`)
  - `config/haproxy.cfg` (single client entry `:16379` probing `role:master`)
  - `scripts/witness_server.py` (minimal DC3 Witness HTTP quorum/lease/fencing service)
  - `docker-compose.yml` (4 KeyDB nodes + `dc3-witness` + `haproxy-router`, separate networks `dc1_net`, `dc2_net`, `wan_net`, `witness_net`, persistent volumes, healthchecks)
- **Validation:** All 6 core containers healthy; write test via HAProxy reaches `keydb-dc1-primary`.

### Phase 3 — Replication & Initial Failure Testing (~60 min)
- **Deliverables:**
  - `scripts/setup_replication.py` (or bash inside container) to configure `dc1-primary -> dc1-local`, `dc1-primary -> dc2-cross`, and **experimentally test chained replication (`dc2-cross -> dc2-local`) vs. direct fan-out**.
  - Execute and record initial manual failure checks (Primary kill, Replica kill, WAN disconnect) in `evidence/`.
- **Validation:** Confirm actual behavior of chained replication on `eqalpha/keydb:x86_64_v6.3.4` and lock final replication topology.

### Phase 4 — Monitoring, Exporters & Dashboards (~55 min)
- **Deliverables:**
  - Verify `oliver006/redis_exporter:v1.62.0-alpine` compatibility against `eqalpha/keydb:x86_64_v6.3.4` (specifically `INFO replication`, memory, and persistence metrics!).
  - `monitoring/prometheus/prometheus.yml` & `alert_rules.yml` (distinguishing **native KeyDB metrics** vs. **calculated/derived PromQL metrics**).
  - `monitoring/grafana/` datasource + dashboard JSON covering all required panels.

### Phase 5 — Safe-by-Default Automation & All 9 Failure Scenarios (~90 min)
- **Deliverables:**
  - `scripts/health_check.py`, `scripts/replication_status.py`, `scripts/safe_failover.py` (requires positive DC3 Witness quorum + pre-promotion fencing!), `scripts/resync_restored.py`, `scripts/validate_post_failover.py`.
  - Execute and capture real evidence for **all 9 failure scenarios** in `evidence/` and `docs/failure-test-results.md`.

### Phase 6 — Backup/DR Docs, Runbooks & Final Validation (~45 min)
- **Deliverables:**
  - `docs/backup-and-disaster-recovery.md` (with tested RDB backup + restore + checksum validation).
  - `docs/operational-runbooks.md` (step-by-step SRE procedures).
  - `docs/failure-test-results.md` (strictly verified outputs only).
  - Final clean end-to-end verification pass.

---

## 3. Tested vs. Untested Failure Scenarios Tracker

| # | Scenario | Status | Evidence File | Notes |
| :--- | :--- | :--- | :--- | :--- |
| 1 | Individual primary node failure | **PASS (Phase 3 - Manual)** | `evidence/phase3-priority3-failure-tests.md` | Tested `dc1-primary` stop, Witness gate, manual promotion of `dc1-local`, safe recovery |
| 2 | Replica node failure | **PASS (Phase 3 - Manual)** | `evidence/phase3-priority3-failure-tests.md` | Tested all 3 replicas individually (`dc1-local`, `dc2-local`, `dc2-cross`) |
| 3 | Multiple node failures | **PASS (Phase 5)** | `evidence/phase5-tests-1-to-5.md` | Stopped `dc1-local` + `dc2-local`; `KeyDBNodeUnavailable` fired; recovered in `15.55s` (`offset=5513`) |
| 4 | Inter-DC network disconnection (split-brain guard) | **PASS (Phase 3 & 4)** | `evidence/phase4-prometheus-alerts-and-isolation.md` | Verified zero alternate DC1–DC2 path after network split; `76,266 B` lag + firing alerts |
| 5 | Complete DC1 outage | **PASS (Phase 5)** | `evidence/phase5-tests-1-to-5.md` | Stopped `dc1-*`; `safe_failover.py` promoted `dc2-cross` (`epoch 5->7`, `19.5s`); `SURVIVING_DC=PASS` |
| 6 | Complete DC2 outage | **PASS (Phase 5)** | `evidence/phase5-tests-1-to-5.md` | Stopped `dc2-*`; DC1 uninterrupted; alerts fired; recovered in `15.48s` (`offset=7703`) |
| 7 | Replication lag (`CLIENT PAUSE`) | **PARTIAL (Phase 5)** | `evidence/phase5-tests-1-to-5.md` | `CLIENT PAUSE` lagged chained `dc2-local` (`52,268 B`, `IO_AGO=18s`) but not `dc2-cross` inbound; halted without improvising |
| 8 | Memory pressure (`maxmemory` / OOM) | **PASS (Phase 5)** | `evidence/phase5-test6-memory-pressure.md` | Temporary `28mb` + `noeviction`; `-OOM` at 124 keys (`99.82%`); `KeyDBMemoryCritical` fired; cleanly restored |
| 9 | Restored node resynchronisation & switchback | **PASS (Phase 5)** | `evidence/phase5-tests-1-to-5.md` | Fixed HAProxy Docker DNS bug; resynced `dc2-wrote-this`; physically fenced `dc2-cross`; switched back (`epoch 7->9`, `28.09s`) |
