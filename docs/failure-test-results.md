# Failure-Scenario Test Matrix & Consolidated Results (Phases 3–5)

> **Reporting Policy:** Every status below reflects **actual execution** on the local 4-node Docker PoC (`eqalpha/keydb:x86_64_v6.3.4`). Local simulations do **not** prove independent geographical disaster recovery.

---

## 1. Consolidated Scenario Tracker

| # | Scenario | Classification | Scope | Evidence File | Key Observed Metrics & Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | Individual primary node failure (`dc1-primary`) | **PASS** *(Phase 3 Manual)* | Local PoC simulation | `evidence/phase3-priority3-failure-tests.md` | HAProxy blocked unsafe auto-promotion; gated promotion to `dc1-local` succeeded; restored at `offset=770, lag=0`. |
| **2** | Replica node failure (`dc1-local`, `dc2-local`, `dc2-cross`) | **PASS** *(Phase 3 Manual)* | Local PoC simulation | `evidence/phase3-priority3-failure-tests.md` | Tested all 3 replicas individually; 0 write downtime on DC1; all recovered cleanly. |
| **3** | Multiple node failures (`dc1-local` + `dc2-local`) | **PASS** *(Phase 5)* | Local PoC simulation | `evidence/phase5-tests-1-to-5.md` | `health_check.py` `[CRITICAL]`; `validate_post_failover.py` `[OVERALL=PARTIAL \| SURVIVING_DC=PASS]`; `KeyDBNodeUnavailable` fired; recovered in `15.55s` (`offset=5513`). |
| **4** | Inter-DC network disconnection (split-brain guard) | **PASS** *(Phase 3 & Phase 4 Re-test)* | Local PoC simulation | `evidence/phase4-prometheus-alerts-and-isolation.md` | After Phase 4 `witness_dc1_net`/`dc2_net` split, zero alternate DC1–DC2 path existed; `dc2-cross` `master_link_status: down`; `KeyDBReplicaDisconnected`, `KeyDBInterDCConnectivityFailure`, `KeyDBReplicationLagHigh` (`76,266 B`) fired; Witness refused promotion (`HTTP 409`); recovered cleanly. |
| **5** | Complete simulated DC1 outage + controlled failover | **PASS** *(Phase 5)* | Local PoC simulation | `evidence/phase5-tests-1-to-5.md` | `dc1-*` stopped; `KeyDBNoActivePrimary` + `KeyDBNodeUnavailable` fired; `safe_failover.py` bumped Witness `epoch 5->7`, promoted `dc2-cross`; `dc2-local` stayed chained; HAProxy routed to `dc2-cross` in `19.5s`; `[OVERALL=PARTIAL \| SURVIVING_DC=PASS]`. |
| **6** | Complete simulated DC2 outage | **PASS** *(Phase 5)* | Local PoC simulation | `evidence/phase5-tests-1-to-5.md` | `dc2-*` stopped; DC1 uninterrupted; `KeyDBNodeUnavailable` + `KeyDBInterDCConnectivityFailure` fired; recovered in `15.48s` (`offset=7703`). |
| **7** | Replication lag (`CLIENT PAUSE 15000 ALL`) | **PARTIAL** *(Phase 5)* | Local PoC simulation | `evidence/phase5-tests-1-to-5.md` | `CLIENT PAUSE 15000 ALL` on `dc2-cross` lagged chained **`dc2-local` by `52,268 B` (`IO_AGO=18s`)**, but did **not** lag `dc2-cross`'s inbound stream from `dc1-primary`. Verdict stays **PARTIAL**; halted cleanly without unapproved injection. *Separately, the Phase 4 WAN cut produced `76,266 B` inter-DC lag (`evidence/phase4-prometheus-alerts-and-isolation.md`), which does not replace or upgrade this incomplete Scenario 7 test.* |
| **8** | Memory pressure (safe reversible `maxmemory=28mb`) | **PASS** *(Phase 5)* | Local PoC simulation | `evidence/phase5-test6-memory-pressure.md` | Wrote `124` keys (`~7.75 MiB`), hit `-OOM command not allowed when used memory > 'maxmemory'` (`99.82%` of `28M`), `KeyDBMemoryCritical` **`firing`**, container RSS `26.16 MiB / 192 MiB`; restored `64M` + `volatile-lru`, deleted `scen8:mem:*`, alerts cleared. |
| **9** | Node restoration, resync & fenced switchback | **PASS** *(Phase 5)* | Local PoC simulation | `evidence/phase5-tests-1-to-5.md` | Initial Test 3 failed due to HAProxy stale Docker DNS IP caching (`dc1-local` UP instead of `dc1-primary`). Fixed `config/haproxy.cfg` with `127.0.0.11:53` resolver. Re-ran Test 3: `resync_restored.py` synced `dc2-wrote-this` (`LAG_BYTES=0`), physically fenced `dc2-cross`, bumped Witness `epoch 7->9`, switched back in `28.09s`, `[OVERALL=PASS]`. |
| **10** | External Alertmanager / PagerDuty / Slack delivery | **NOT TESTED** | Out of scope (Phase 4/5) | — | Prometheus evaluates rules (`/api/v1/alerts`), no external receiver deployed. |
| **11** | AWS Multi-Region 20-node deployment & RDB/S3 restore | **NOT TESTED** | Proposed cloud design only | `docs/hybrid-cloud-architecture.md` | Zero cloud resources provisioned. |

---

## 2. Asynchronous Replication & Data-Loss Uncertainty Note
Across all tests, KeyDB replication remained **asynchronous**. When an abrupt primary failure occurs (`docker stop` / crash) under active writes, any write acknowledged (`+OK`) on `dc1-primary` that has not yet crossed the TCP socket to `dc2-cross` cannot be recovered during failover to DC2 (**RPO > 0**). During planned switchback (`Test 3`), `CLIENT PAUSE 3000 WRITE` + `LAG_BYTES == 0` pre-gate prevented write loss.
