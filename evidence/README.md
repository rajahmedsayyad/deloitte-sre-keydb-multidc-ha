# Evidence Index — Deloitte KeyDB HA PoC

All evidence files below contain **actual commands, observed outputs, and timestamps** captured from the local Docker Compose PoC (`eqalpha/keydb:x86_64_v6.3.4`). Nothing is fabricated.

---

## Mandatory Scenarios & Proof Matrix

| # | Scenario | Classification | Scope | Evidence Link | Screenshot(s) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | Individual primary failure (`dc1-primary`) | **PASS** *(Phase 3 Manual)* | Local PoC | [phase3-priority3-failure-tests.md](phase3-priority3-failure-tests.md) | — |
| **2** | Replica node failures (`dc1-local`, `dc2-local`, `dc2-cross`) | **PASS** *(Phase 3 Manual)* | Local PoC | [phase3-priority3-failure-tests.md](phase3-priority3-failure-tests.md) | — |
| **3** | Multiple node failures (`dc1-local` + `dc2-local`) | **PASS** *(Phase 5)* | Local PoC | [phase5-tests-1-to-5.md](phase5-tests-1-to-5.md) | — |
| **4** | Inter-DC WAN disconnect & split-brain guard | **PASS** *(Phase 3 & 4)* | Local PoC | [phase4-prometheus-alerts-and-isolation.md](phase4-prometheus-alerts-and-isolation.md) | [Healthy](phase4-grafana-healthy.png), [WAN Cut](phase4-grafana-wan-cut.png) |
| **5** | Complete simulated DC1 outage + controlled failover | **PASS** *(Phase 5)* | Local PoC | [phase5-tests-1-to-5.md](phase5-tests-1-to-5.md) | — |
| **6** | Complete simulated DC2 outage | **PASS** *(Phase 5)* | Local PoC | [phase5-tests-1-to-5.md](phase5-tests-1-to-5.md) | — |
| **7** | Replication lag (`CLIENT PAUSE 15000 ALL`) | **PARTIAL** *(Phase 5)* | Local PoC | [phase5-tests-1-to-5.md](phase5-tests-1-to-5.md) | *(See note below)* |
| **8** | Memory pressure (safe reversible `maxmemory=28mb`) | **PASS** *(Phase 5)* | Local PoC | [phase5-test6-memory-pressure.md](phase5-test6-memory-pressure.md) | — |
| **9** | Node restoration, resync & fenced switchback | **PASS** *(Phase 5)* | Local PoC | [phase5-tests-1-to-5.md](phase5-tests-1-to-5.md) | — |

> **Honest Note on Scenario 7 (Phase 5 Test 5 — `PARTIAL`):**
> `CLIENT PAUSE 15000 ALL` on `keydb-dc2-cross` lagged chained `keydb-dc2-local` by `52,268 bytes` (`IO_AGO=18s`), but did **not** pause `dc2-cross`'s inbound stream from `dc1-primary`. Per safety rules, testing halted without improvising unapproved injection. Separately, Phase 4's `deloitte_wan_net` disconnect demonstrated inter-DC lag of `76,266 bytes` with firing `KeyDBReplicationLagHigh` (`phase4-prometheus-alerts-and-isolation.md` & `phase4-grafana-wan-cut.png`), which does not convert Phase 5 Test 5 into a full PASS.

---

## Supporting Technical Evidence

- **Chained Promotion & `PSYNC` Verification (Phase 3 Priority 1):** [phase3-priority1-chained-promotion.md](phase3-priority1-chained-promotion.md)
- **Witness Safety Gate & `409` Refusal Verification (Phase 3 Priority 2):** [phase3-priority2-witness-gate.md](phase3-priority2-witness-gate.md)
- **`redis_exporter:v1.62.0` vs KeyDB `6.3.4` Compatibility (Phase 4):** [phase4-exporter-compatibility.md](phase4-exporter-compatibility.md)
- **Local `BGSAVE`, `keydb-check-rdb` & Isolated Restore (Phase 6):** [phase6-backup-restore.md](phase6-backup-restore.md)
