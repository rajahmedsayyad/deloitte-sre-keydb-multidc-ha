# Phase 5 Evidence — Test 6: Reversible KeyDB Memory Pressure

**Classification:** **PASS** *(Local PoC Simulation)*  
**Timestamp:** `2026-12-13T01:55:16+05:30` to `2026-12-13T01:56:07+05:30`  
**Witness State Preserved:** `epoch=9`, `authoritative_writer=keydb-dc1-primary`, `fenced_nodes=['keydb-dc1-primary', 'keydb-dc2-cross']` (not reset)

---

## 1. Objective
Verify that KeyDB safely enforces `maxmemory` boundaries under write pressure (`noeviction` returning `-OOM`), Prometheus fires `KeyDBMemoryCritical` (>92% utilization), container memory stays well below the `192 MiB` Docker cap (no host or container OOM kill), and exact original configuration + data consistency are cleanly restored.

---

## 2. Pre-Flight Baseline (Captured Before Test)
- **All 4 KeyDB Nodes:** `maxmemory=67108864` (`64.00M`), `maxmemory-policy=volatile-lru`
- **`keydb-dc1-primary` `INFO memory`:**
  - `used_memory:19137448` (`18.25M`), `used_memory_rss_human:20.42M`
  - `used_memory_overhead:18992864` (~`18.11M`, includes `16 MiB` `repl-backlog-size`)
  - `used_memory_dataset:144584` (~`0.14M`)
  - `mem_fragmentation_ratio:1.12`
- **`docker stats --no-stream` (`keydb-dc1-primary`):** `7.434MiB / 192MiB (3.87%)`
- **Prometheus Alerts:** `[]` (none)
- **Post-Failover Baseline Validation:** `[OVERALL=PASS | SURVIVING_DC=PASS]`, `baseline_test=phase5-ready` on all 4 nodes.

---

## 3. Safe Pressure Test Design & Commands Executed
Because `used_memory_overhead` is `~18.11M` (`repl-backlog-size 16mb` + process metadata), a temporary `maxmemory` of **`28mb`** (`28.00M`) with `maxmemory-policy noeviction` was chosen on `keydb-dc1-primary` only:
- Provides `~9.75 MiB` headroom above baseline so small control/replication metadata does not immediately fault.
- Triggers `KeyDBMemoryCritical` (`>92%`) and genuine `-OOM` well under the `192 MiB` container cap.
- Replicas remain at `64.00M` (`volatile-lru`) so replicated `~7.75 MiB` test keys do not threaten replica stability.

**Commands Executed:**
```powershell
docker exec keydb-dc1-primary keydb-cli CONFIG SET maxmemory 28mb
docker exec keydb-dc1-primary keydb-cli CONFIG SET maxmemory-policy noeviction
# Bounded Python loop writing 64 KiB keys (scen8:mem:0 .. max 200) via HAProxy 127.0.0.1:16379
```

---

## 4. Actual Observations & OOM Response
- **Write Loop Output:**
  - `Stopped at key index 124 after 124 keys: -OOM command not allowed when used memory > 'maxmemory'.`
  - `Total keys written before OOM: 124 (~7.75 MiB payload) in 0.16s`
- **Memory During Pressure (`t+18s`):**
  - `keydb-dc1-primary`: `used_memory_human:27.95M` / `maxmemory_human:28.00M` (`99.82%`), `used_memory_rss_human:37.22M`, `maxmemory_policy:noeviction`
  - `keydb-dc1-local`: `used_memory_human:28.06M` / `maxmemory_human:64.00M`
  - `keydb-dc2-cross`: `used_memory_human:28.03M` / `maxmemory_human:64.00M`
  - `keydb-dc2-local`: `used_memory_human:28.02M` / `maxmemory_human:64.00M`
- **Container Memory (`docker stats --no-stream`):**
  - `keydb-dc1-primary`: `26.16MiB / 192MiB (13.63%)` (replicas `23.72–24.57MiB / 192MiB`) — zero container OOM risk.

---

## 5. Prometheus Alert Evidence (`/api/v1/alerts`)
- **`KeyDBMemoryCritical` (`state: "firing"`):**
  - `instance="keydb-dc1-primary"`, `value="0.9982062748500279"` (`99.82% > 92%`)
- **`KeyDBMemoryThresholdExceeded` (`state: "pending"` at `t+18s`):**
  - `instance="keydb-dc1-primary"`, `description="Derived memory ratio is 99.82% of configured maxmemory."`

---

## 6. Restoration & Post-Test Validation
```powershell
docker exec keydb-dc1-primary keydb-cli CONFIG SET maxmemory 67108864
docker exec keydb-dc1-primary keydb-cli CONFIG SET maxmemory-policy volatile-lru
# Deleted only the 124 keys matching scen8:mem:*
```
- **Observed Post-Restoration:**
  - All 4 nodes: `maxmemory=67108864`, `maxmemory-policy=volatile-lru`, `used_memory_human:18.25M–18.36M`, `remaining_scen8_keys=0`.
  - `health_check.py`: `[HEALTHY]`, `epoch=9` preserved.
  - `replication_status.py`: `[VALID]`, all 4 nodes converged at `offset=8197498`, `LAG_BYTES=0`.
  - `validate_post_failover.py --write-test`: **`[OVERALL=PASS | SURVIVING_DC=PASS]`** (`VPF_AFTER_T6_EXIT=0`), `baseline_test=phase5-ready` on all 4 nodes.
  - Prometheus alerts after 20s wait: `[]` (all cleared).

---

## 7. Limitations
- Uses a temporary PoC `28mb` cap on a `192 MiB` container rather than `50 GB` production dataset pressure or `BGSAVE` Copy-on-Write fork amplification under write churn.
- Alerts are verified in Prometheus `/api/v1/alerts` only (no external Alertmanager/Slack/PagerDuty delivery configured).
