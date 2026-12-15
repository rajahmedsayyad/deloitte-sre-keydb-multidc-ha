# Multi-Data Centre KeyDB High Availability Architecture (Deloitte SRE Assignment 1)

A phased, evidence-backed High Availability (HA), disaster recovery, monitoring, and automation proof of concept (PoC) for **KeyDB across two data centres (`DC1` and `DC2`)**, paired with an **AWS Multi-Region 20-node enterprise production design** (documentation only — zero cloud resources created).

> **Important Scope Boundary:** The runnable Docker Compose stack simulates multi-DC failure domains on a **single Windows 11 laptop (`15.4 GB` RAM)**. It validates replication mechanics, split-brain safety gates, HAProxy routing, Prometheus/Grafana observability, and isolated RDB recovery locally, and does **not** prove independent geographical disaster recovery or physical STONITH fencing.

---

## 1. Architecture Overview (Production 20-Node vs. Local 4-Node PoC)

See [diagrams/topology.mmd](diagrams/topology.mmd) and [diagrams/failover-sequence.mmd](diagrams/failover-sequence.mmd).

| Dimension | Proposed Enterprise Production (Doc Only) | Local Docker Compose PoC (Implemented & Tested) |
| :--- | :--- | :--- |
| **Topology & Nodes** | **20 KeyDB nodes** (5 shards × 4 copies): `DC1` (5 Primaries + 5 Local Replicas), `DC2` (5 Cross-DC + 5 Local Replicas) | **4 KeyDB nodes** (1 representative shard): `keydb-dc1-primary`, `keydb-dc1-local`, `keydb-dc2-cross`, `keydb-dc2-local` |
| **Geographical Separation** | AWS `ap-south-1` (`DC1`), `ap-south-2` (`DC2`), `ap-southeast-1` (`DC3 Witness`) | 6 isolated Docker bridge networks (`dc1_net`, `dc2_net`, `wan_net`, `witness_dc1_net`, `witness_dc2_net`, `mon_net`) |
| **Storage vs. RAM** | `50 GB` logical dataset/node (`250 GB` unique, `1,000 GB` total); `250–300 GB` EBS `gp3`; `~128 GB` RAM CoW hypothesis | `64 MB` `maxmemory` (`192 MB` container cap) + 7 persistent Docker volumes |
| **Routing & DNS** | Route 53 (`5–10s` TTL) -> AWS NLB -> redundant HAProxy/Envoy tier | Single `haproxy-router` (`127.0.0.1:16379`) with Docker DNS resolver (`127.0.0.11:53`) |
| **Quorum & Fencing** | Independent 3rd-region Witness + automated SG/NLB/Route 53 fencing | `dc3-witness` container (`127.0.0.1:18080`, declaration-only `/fence`) + operator container fence (`docker stop`) |
| **Observability & Backups** | HA Prometheus + Alertmanager (Slack/PagerDuty) + Grafana + S3 KMS/CRR | `redis-exporter` + Prometheus (`/api/v1/alerts`) + Grafana + local `BGSAVE` / isolated restore |

---

## 2. Technology Stack & Responsibilities

| Service / Tool | Pinned Version | Role in PoC | Localhost Endpoint |
| :--- | :--- | :--- | :--- |
| **KeyDB** | `eqalpha/keydb:x86_64_v6.3.4` | Multi-threaded KV store (`server-threads 2`), AOF+RDB persistence, async primary-replica & chained replication | Internal only (`6379/tcp`) |
| **HAProxy** | `haproxy:2.9.9-alpine` | Single app entry point probing `PING` + `INFO replication` (`role:master`); dynamic DNS via `127.0.0.11:53` | `127.0.0.1:16379` (DB), `127.0.0.1:18404` (`/stats`, `/metrics`) |
| **DC3 Witness** | `python:3.12.5-alpine` | Quorum state & promotion gate (`/health`, `/status`, `/fence`, `/authorize-promotion`) | `127.0.0.1:18080` |
| **Redis Exporter** | `oliver006/redis_exporter:v1.62.0-alpine` | Multi-target `/scrape` metrics exporter for all 4 KeyDB nodes | `127.0.0.1:19121` |
| **Prometheus** | `prom/prometheus:v2.53.0` | `5s` scraping (`6` targets) + `8` alert rules (evaluated at `/api/v1/alerts`) | `127.0.0.1:19090` |
| **Grafana** | `grafana/grafana:11.1.0` | Auto-provisioned 13-panel dashboard (`[Native]` vs `[Derived]` metrics) | `127.0.0.1:13000` |
| **Python Ops Suite** | Python `3.14.6` (host stdlib) | Read-only inspection, gated failover, safe resync & post-failover validation (`scripts/*.py`) | Host CLI |

---

## 3. Core Architecture & Engineering Highlights

- **Asynchronous Replication (`RPO > 0`):** KeyDB acknowledges client writes before TCP replication buffers flush to replicas, so abrupt primary loss has non-zero RPO. Single-writer Primary-Replica (`REPLICAOF`) mode is used rather than `active-replica` LWW multi-master; chained DC2 replication (`dc1-primary -> dc2-cross -> dc2-local`) was experimentally verified (`PSYNC` preserved in `3 ms` on promotion). See [docs/replication-design.md](docs/replication-design.md).
- **Split-Brain Prevention & Pre-Promotion Fencing:** `safe_failover.py` is dry-run by default, refuses promotion if the old writer is still reachable as `role:master`, requires physical fencing confirmation before calling Witness `/fence` and `/authorize-promotion`, and preserves monotonically increasing epochs (`epoch=9`). Note that Witness `/fence` is **logical declaration state only** (not STONITH), `fenced_nodes` is currently append-only historical metadata without a post-resync `/unfence` lifecycle (causing `safe_failover.py` to require `--allow-previously-fenced` for candidates in `fenced_nodes`), and the PoC witness alone does **not** guarantee production split-brain prevention. See [docs/failover-and-recovery.md](docs/failover-and-recovery.md).
- **Monitoring & Alerting:** `monitoring/prometheus/alert_rules.yml` monitors node availability, disconnected replicas, `master_last_io_seconds_ago > 10` (detects stalls prior to `30s` `repl-timeout`), derived byte-offset lag, memory `>80%` / `>92%`, missing active primary, and inter-DC connectivity. External Alertmanager/Slack/PagerDuty delivery is **not** configured locally. See [evidence/phase4-exporter-compatibility.md](evidence/phase4-exporter-compatibility.md).
- **Backup, Restore & RPO/RTO:** Tested `BGSAVE`, `keydb-check-rdb` (`Checksum OK`), and isolated `--network none` restore (`DBSIZE=53`, 100% key match) without touching live volumes. Distinguishes `50 GB` provisioned storage vs. `250–300 GB` disk vs. `~128 GB` RAM CoW hypothesis. See [docs/backup-and-disaster-recovery.md](docs/backup-and-disaster-recovery.md) and [docs/rpo-rto-and-capacity.md](docs/rpo-rto-and-capacity.md).

---

## 4. Quickstart (Local Setup & Validation)

### Prerequisites
- Docker Desktop / Engine (`29.9.3` verified) & `docker-compose` (`v5.7.0` verified)
- Python 3 (`3.14.6` verified; scripts use Python stdlib with zero external `pip` dependencies)

### 1) Configure `.env` and Start the 9-Container Stack
```powershell
cd "D:\SRE Assignments\Assignment 1\deloitte-keydb-ha-poc"
Copy-Item .env.example .env
# Edit .env if you want to customize GRAFANA_ADMIN_PASSWORD (never commit .env)
docker-compose config --quiet
docker-compose up -d
docker-compose ps
```
*(Linux/macOS equivalent: `cp .env.example .env && docker-compose up -d`.)*

### 2) Run Read-Only Health, Replication & Validation Checks
```powershell
python scripts/health_check.py
python scripts/replication_status.py
python scripts/validate_post_failover.py --write-test
```

### 3) Safe Failover & Resynchronisation Commands (Dry-Run by Default)
```powershell
# Preflight failover dry-run (refuses if old writer is still reachable as role:master)
python scripts/safe_failover.py --candidate keydb-dc2-cross

# Resynchronisation dry-run for a restored node
python scripts/resync_restored.py --node keydb-dc1-primary --upstream keydb-dc2-cross
```

### 4) Access Local Dashboards & Endpoints
- **KeyDB Application Endpoint (HAProxy):** `127.0.0.1:16379` (`PING`, `SET`, `GET`)
- **HAProxy Stats & Metrics:** `http://127.0.0.1:18404/stats` and `http://127.0.0.1:18404/metrics`
- **DC3 Witness API:** `http://127.0.0.1:18080/health` and `http://127.0.0.1:18080/status`
- **Prometheus:** `http://127.0.0.1:19090` (`6/6` targets `UP`)
- **Grafana:** `http://127.0.0.1:13000` (anonymous Viewer enabled; admin credentials from `.env`)

---

## 5. Scenario Test Summary & Evidence

Full index in [evidence/README.md](evidence/README.md) and [docs/failure-test-results.md](docs/failure-test-results.md).

| Scenario | Classification | Measured Recovery / Key Outcome | Evidence |
| :--- | :--- | :--- | :--- |
| Individual primary & replica failures | **PASS** *(Phase 3 Manual)* | Gated intra-DC failover; 0 downtime on replica loss | [phase3-priority3-failure-tests.md](evidence/phase3-priority3-failure-tests.md) |
| Multiple node failures (`dc1-local` + `dc2-local`) | **PASS** *(Local PoC)* | `15.55s` recovery; `KeyDBNodeUnavailable` fired & cleared | [phase5-tests-1-to-5.md](evidence/phase5-tests-1-to-5.md) |
| Inter-DC WAN disconnect & isolation | **PASS** *(Local PoC)* | Zero alternate DC1–DC2 path; `76,266 B` lag & alerts fired | [phase4-prometheus-alerts-and-isolation.md](evidence/phase4-prometheus-alerts-and-isolation.md) |
| Complete simulated DC1 outage + failover | **PASS** *(Local PoC)* | `19.5s` convergence; Witness `epoch 5->7`; `SURVIVING_DC=PASS` | [phase5-tests-1-to-5.md](evidence/phase5-tests-1-to-5.md) |
| Complete simulated DC2 outage | **PASS** *(Local PoC)* | DC1 uninterrupted; `15.48s` recovery; `offset=7703` | [phase5-tests-1-to-5.md](evidence/phase5-tests-1-to-5.md) |
| Replication lag (`CLIENT PAUSE 15000 ALL`) | **PARTIAL** *(Local PoC)* | Lagged chained `dc2-local` (`52,268 B`, `IO_AGO=18s`), not `dc2-cross` inbound (Phase 4 WAN cut separately showed `76,266 B` lag; verdict kept `PARTIAL`) | [phase5-tests-1-to-5.md](evidence/phase5-tests-1-to-5.md) |
| Reversible memory pressure (`28mb`, `noeviction`) | **PASS** *(Local PoC)* | `-OOM` at 124 keys (`99.82%`); `KeyDBMemoryCritical` fired; restored | [phase5-test6-memory-pressure.md](evidence/phase5-test6-memory-pressure.md) |
| Restoration, resync & fenced switchback | **PASS** *(Local PoC)* | Fixed HAProxy DNS caching; `28.09s`; `epoch 7->9`; `OVERALL=PASS` | [phase5-tests-1-to-5.md](evidence/phase5-tests-1-to-5.md) |
| Local RDB backup & isolated restore | **PASS** *(Local PoC)* | `keydb-check-rdb` `Checksum OK`; `53` keys matched in `--network none` | [phase6-backup-restore.md](evidence/phase6-backup-restore.md) |

---

## 6. Repository Structure & Key Documentation

- `config/` — [keydb.conf](config/keydb.conf), [haproxy.cfg](config/haproxy.cfg)
- `diagrams/` — [topology.mmd](diagrams/topology.mmd), [failover-sequence.mmd](diagrams/failover-sequence.mmd)
- `scripts/` — [witness_server.py](scripts/witness_server.py), [keydb_common.py](scripts/keydb_common.py), [health_check.py](scripts/health_check.py), [replication_status.py](scripts/replication_status.py), [safe_failover.py](scripts/safe_failover.py), [resync_restored.py](scripts/resync_restored.py), [validate_post_failover.py](scripts/validate_post_failover.py)
- `monitoring/` — Prometheus scrape/alert configs and Grafana provisioning + 13-panel JSON dashboard
- `docs/` — [requirements-matrix.md](docs/requirements-matrix.md), [architecture.md](docs/architecture.md), [replication-design.md](docs/replication-design.md), [failover-and-recovery.md](docs/failover-and-recovery.md), [capacity-planning.md](docs/capacity-planning.md), [rpo-rto-and-capacity.md](docs/rpo-rto-and-capacity.md), [backup-and-disaster-recovery.md](docs/backup-and-disaster-recovery.md), [operational-runbooks.md](docs/operational-runbooks.md), [hybrid-cloud-architecture.md](docs/hybrid-cloud-architecture.md), [failure-test-results.md](docs/failure-test-results.md), [final-validation.md](docs/final-validation.md), [submission-readiness-audit.md](docs/submission-readiness-audit.md)
- `evidence/` — [Evidence Index](evidence/README.md), Phase 3–6 logs, and Grafana PNG screenshots (`phase4-grafana-healthy.png`, `phase4-grafana-wan-cut.png`)

---

## 7. Known Limitations & Production Gaps

1. **Single-Host Simulation:** All 9 containers share one Windows host; Docker stop/network disconnect does not replicate real cross-region WAN behavior or independent physical quorum.
2. **Declaration-Only Witness Fencing & Historical `fenced_nodes`:** Local `dc3-witness` `/fence` records state only (not STONITH) and lacks a `/unfence` cleanup lifecycle (`fenced_nodes` retains `keydb-dc1-primary` and `keydb-dc2-cross` as historical metadata); real production requires out-of-band SG/NLB/Route 53/STONITH fencing and boot-time role verification.
3. **No External Alert Receiver:** Prometheus rules are verified in `/api/v1/alerts`; Alertmanager/Slack/PagerDuty delivery is not configured locally.
4. **No Cloud Deployment:** AWS Multi-Region 20-node and S3 CRR designs are documentation only — zero AWS resources or charges were created.

---

## 8. Cleanup & Destructive-Operation Warnings

```powershell
# Stop containers cleanly while keeping all 7 named Docker volumes intact
docker-compose down
```

- **Destructive Warning:** Never pass `-v` (`docker-compose down -v`) against an active cluster or backup volume; `-v` permanently deletes `dc1_primary_data`, `dc1_local_data`, `dc2_cross_data`, `dc2_local_data`, `witness_data`, `prometheus_data`, and `grafana_data`. Local `backups/` files remain on disk unless deleted manually.
