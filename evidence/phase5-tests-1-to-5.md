# Phase 5 Evidence — Script Validation, HAProxy DNS Finding & Tests 1–5

---

## 1. Non-Destructive Script Validation (Steps 4 & 6)
- `scripts/health_check.py`: `[HEALTHY]`, `HC_EXIT=0` (`--json` `HC_JSON_EXIT=0`).
- `scripts/replication_status.py`: `[VALID]`, `Master Offset: 2889`, `LAG_BYTES=0`, `RS_EXIT=0`.
- `scripts/safe_failover.py --candidate keydb-dc2-cross` (both dry-run and `--execute --confirm-fencing --yes` while `dc1-primary` live): **REFUSED** (`exit=2`, `old_writer_not_master: REFUSED: keydb-dc1-primary is STILL reachable as role:master`).
- `scripts/resync_restored.py` dry-run: `exit=0` for `keydb-dc1-primary`; **REFUSED** (`exit=2`) for non-authoritative `keydb-dc2-cross`.
- `scripts/validate_post_failover.py --write-test`: `[OVERALL=PASS | SURVIVING_DC=PASS]`, `VPF_EXIT=0`.

---

## 2. Test 1: Multiple KeyDB Node Failures — **PASS** *(Local PoC Simulation)*
- **Timestamp:** `2026-12-13T01:32:14+05:30` to `01:33:12+05:30`
- **Fault Command:** `docker stop keydb-dc1-local keydb-dc2-local`
- **Observed Impact:**
  - `dc1-primary` (`connected_slaves:1`) and `dc2-cross` remained healthy; HAProxy writes/reads continued uninterrupted.
  - `health_check.py` -> `[CRITICAL]` (`HC_DURING_T1_EXIT=2`); `replication_status.py` -> `ANOMALIES_DETECTED` (`UNAVAIL`, `RS_DURING_T1_EXIT=1`).
  - `validate_post_failover.py --expected-down keydb-dc1-local keydb-dc2-local --write-test` -> **`[OVERALL=PARTIAL | SURVIVING_DC=PASS]`** (`VPF_DURING_T1_EXIT=0`).
  - Prometheus alerts: `KeyDBNodeUnavailable` (`firing` on `dc1-local`, `pending` on `dc2-local`) + `KeyDBInterDCConnectivityFailure` (`pending`).
- **Recovery (`docker start keydb-dc1-local keydb-dc2-local`, `15.55s`):**
  - Converged at `offset=5513, LAG_BYTES=0`; `VPF_AFTER_T1_EXIT=0`; alerts cleared.

---

## 3. Genuine Engineering Finding: HAProxy Dynamic DNS Bug (Caught in Initial Test 3)
- **Incident:** After initial Test 2 & Test 3 restarted `keydb-dc1-primary` and `keydb-dc1-local`, Docker bridge `deloitte_witness_dc1_net` reassigned container IPs (`keydb-dc1-primary=172.23.0.2`, `keydb-dc1-local=172.23.0.6`). Because `config/haproxy.cfg` previously resolved hostnames only at startup, HAProxy kept stale IPs and reported `HAProxy UP servers=['dc1-local']` instead of `dc1-primary` (`validate_post_failover.py` failed with `VPF_AFTER_T3_EXIT=1`, halting progression per safety rule).
- **Root Cause & Fix:** Added `resolvers docker_dns` (`nameserver dns1 127.0.0.11:53`, `hold valid/nx/obsolete 5s`) and `init-addr last,libc,none resolve-prefer ipv4` to all 4 backend servers in `config/haproxy.cfg`, validated with `haproxy -c`, and restarted `keydb-haproxy-router`.
- **Verification:** `validate_post_failover.py --write-test` returned `[OVERALL=PASS | SURVIVING_DC=PASS]` (`HAProxy UP Writers: ['dc1-primary']`) before re-running Tests 2 & 3.

---

## 4. Test 2 (Re-Run): Complete Simulated DC1 Outage + Controlled Failover — **PASS** *(Local PoC Simulation)*
- **Timestamp:** `2026-12-13T01:39:21+05:30`
- **Fault Command:** `docker stop keydb-dc1-primary keydb-dc1-local`
- **Observed Impact (Unpromoted):** `health_check.py` `[CRITICAL]` (`HC_DURING_T2_EXIT=2`); `replication_status.py` showed `dc1-*` `UNREACH`, `dc2-*` `link=down`, `offset=6767`, `LAG_BYTES=UNAVAIL`. Prometheus fired `KeyDBNodeUnavailable` (both DC1 nodes), `KeyDBReplicaDisconnected`, `KeyDBReplicationIOStall` (`22s` on `dc2-local`), `KeyDBNoActivePrimary`, and `KeyDBInterDCConnectivityFailure`.
- **Controlled Failover (`safe_failover.py --candidate keydb-dc2-cross --old-writer keydb-dc1-primary --allow-previously-fenced --execute --confirm-fencing --yes`):**
  - Witness `/fence` -> `epoch: 6`; `/authorize-promotion` -> `epoch: 7`, `authoritative_writer: keydb-dc2-cross`; `REPLICAOF NO ONE` -> `OK`.
  - Failover + HAProxy convergence elapsed: **`19.5s`**.
  - `validate_post_failover.py --expected-writer keydb-dc2-cross --expected-down keydb-dc1-primary keydb-dc1-local --write-test` -> **`[OVERALL=PARTIAL | SURVIVING_DC=PASS]`** (`HAProxy UP Writers: ['dc2-cross']`).
  - App write `SET phase5:dc2_failover_key dc2-wrote-this` via HAProxy -> `+OK`.

---

## 5. Test 3 (Re-Run): DC1 Restoration, Resync & Fenced Switchback — **PASS** *(Local PoC Simulation)*
- **Timestamp:** `2026-12-13T01:40:21+05:30` to `01:41:29+05:30`
- **Resync:** Started DC1 containers; ran `resync_restored.py` for `dc1-primary -> dc2-cross` (`PARTIAL (PSYNC)`, `offset=7019`) and `dc1-local -> dc1-primary` (`FULL (RDB/Diskless)`, `offset=7056`). Confirmed all 4 nodes at `offset=7070, LAG_BYTES=0` and `phase5:dc2_failover_key=dc2-wrote-this`.
- **Fenced Switchback:** Ran `CLIENT PAUSE 3000 WRITE` -> physically fenced DC2 writer (`docker stop keydb-dc2-cross`) -> `safe_failover.py` incremented Witness `epoch 7 -> 8 -> 9`, promoted `dc1-primary`, repointed `dc1-local` -> started `dc2-cross` & ran `resync_restored.py` (`PARTIAL (PSYNC)`).
- **Elapsed & Post-Check:** Switchback + HAProxy DNS convergence + resync elapsed **`28.09s`**. `health_check.py` `[HEALTHY]`, `replication_status.py` `[VALID]` (`offset=7220, LAG_BYTES=0`), `validate_post_failover.py --write-test` **`[OVERALL=PASS]`** (`HAProxy UP Writers: ['dc1-primary']`), alerts cleared (`[]`).

---

## 6. Test 4: Complete Simulated DC2 Outage — **PASS** *(Local PoC Simulation)*
- **Timestamp:** `2026-12-13T01:42:01+05:30`
- **Fault Command:** `docker stop keydb-dc2-cross keydb-dc2-local`
- **Observed Impact:** DC1 + HAProxy served writes/reads uninterrupted. `health_check.py` `[CRITICAL]`; `validate_post_failover.py --expected-down keydb-dc2-cross keydb-dc2-local --write-test` -> **`[OVERALL=PARTIAL | SURVIVING_DC=PASS]`** (`VPF_DURING_T4_EXIT=0`). Prometheus fired `KeyDBNodeUnavailable` and `KeyDBInterDCConnectivityFailure` on both DC2 nodes.
- **Recovery (`docker start keydb-dc2-cross keydb-dc2-local`, `15.48s`):** All 4 converged at `offset=7703, LAG_BYTES=0`; `VPF_AFTER_T4_EXIT=0`; alerts cleared.

---

## 7. Test 5: Replication Lag (`CLIENT PAUSE 15000 ALL` Verification) — **PARTIAL** *(Local PoC Simulation)*
- **Timestamp:** `2026-12-13T01:42:54+05:30`
- **Command:** `docker exec keydb-dc2-cross keydb-cli CLIENT PAUSE 15000 ALL` + `25 × 2 KB` burst writes via HAProxy.
- **Actual Observation on `eqalpha/keydb:x86_64_v6.3.4`:**
  - `keydb-dc2-cross` **continued ingesting** inbound replication from `keydb-dc1-primary` (`offset=60110` vs primary `60096`, `LAG_BYTES=0`, `IO_AGO=1`).
  - However, `CLIENT PAUSE 15000 ALL` paused `dc2-cross`'s **outbound** stream to chained replica `keydb-dc2-local`, producing **`LAG_BYTES=52,268`** and **`IO_AGO=18s`** on `keydb-dc2-local`.
- **Disposition:** Halted per safeguard rather than improvising an unapproved lag-injection method (`TEST5_PAUSE_NO_LAG=1`). Cleaned up test keys and confirmed baseline `[OVERALL=PASS]`. *(Note: Inter-DC replication lag of `76,266 bytes` with firing Prometheus `KeyDBReplicationLagHigh` was separately captured during Phase 4's WAN disconnect test in `evidence/phase4-prometheus-alerts-and-isolation.md`.)*
