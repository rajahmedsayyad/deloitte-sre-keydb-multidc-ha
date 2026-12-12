# Capacity Planning, Sizing Assumptions & Initial RPO/RTO Objectives

> **Provenance & Corrections from Earlier Draft (`Assignment 1/docs/02-capacity-and-rpo-rto.md`):**
> - **Reused:** `5 shards × 50 GB = 250 GB` logical dataset (`1,000 GB` total across 20 nodes), kernel tuning baseline (`vm.overcommit_memory=1`, THP disabled), and WAN bandwidth formula structure.
> - **Corrected:**
>   1. The earlier `128 GB RAM` figure is explicitly reclassified as an **unverified hypothesis**, replaced by a transparent parametric formula with low/medium/high write-rate cases.
>   2. Explicitly separated **logical dataset capacity** vs. **persistent disk volume allocation** vs. **RAM capacity** (and why the PoC does NOT allocate 50 GB locally).
>   3. Corrected RPO targets to reflect **asynchronous replication (`RPO > 0`)** rather than claiming zero data loss.

---

## 1. Logical Storage vs. Persistent Volume vs. Memory Capacity

Interviewers often catch candidates confusing these three distinct layers:

1. **Logical Dataset Capacity (`50 GB / node` requirement):**
   - Represents the maximum active in-memory user data (keys + values + TTLs) assigned to each KeyDB node (`maxmemory = 50gb`).
   - Across **20 enterprise nodes (5 shards × 4 copies)**:
     - **Unique logical dataset:** `5 primaries × 50 GB = 250 GB`
     - **DC1 total (primaries + local replicas):** `10 × 50 GB = 500 GB`
     - **DC2 total (cross-DC + local replicas):** `10 × 50 GB = 500 GB`
     - **Enterprise aggregate logical footprint:** `20 × 50 GB = 1,000 GB`
2. **Memory Capacity (RAM per node):**
   - KeyDB keeps the entire dataset in RAM *plus* allocator overhead, buffers, and Linux `fork()` Copy-on-Write (CoW) pages during persistence snapshots. Therefore **RAM must exceed 50 GB**, and the exact amount depends on workload write rate (see Section 2).
3. **Persistence Volume Allocation (Disk per node):**
   - Disk holds `dump.rdb` + `appendonly.aof` (AOF rewrites temporarily store old + new AOF side-by-side, up to `2×` dataset size) + OS/logs.
   - **Recommended Production Volume:** `250–300 GB` NVMe/SSD (`gp3`, `3,000+ IOPS`, `250 MB/s`) per node.
4. **Local PoC Allocation (Windows 16 GB Host):**
   - We do **NOT** allocate 50 GB of RAM or disk per container.
   - Each PoC KeyDB container uses `maxmemory = 64mb` (`192m` container RAM limit) backed by a small persistent Docker volume (`appendonly yes` + `save`). This proves durability, OOM pressure (Scenario 8), and replication mechanics safely on a 16 GB laptop.

---

## 2. Memory Sizing Formula (Treating 128 GB as an Unverified Hypothesis)

Earlier draft notes proposed `128 GB RAM` (`r6i.4xlarge`) per node. Rather than treating `128 GB` as a guaranteed fact, use this **parametric sizing formula** so capacity can be verified by load testing (`memtier_benchmark`):

$$\text{RAM}_{\text{node}} = D_{\text{logical}} + (D_{\text{logical}} \times f_{\text{frag}}) + B_{\text{repl+client}} + (R_{\text{dirty}} \times T_{\text{fork}}) + R_{\text{OS}}$$

Where:
- $D_{\text{logical}} = 50\text{ GB}$ (`maxmemory`)
- $f_{\text{frag}} \approx 0.15\text{ to }0.20$ (KeyDB dict/metadata + `jemalloc` fragmentation -> `7.5–10 GB`)
- $B_{\text{repl+client}} \approx 4\text{–}8\text{ GB}$ (`repl-backlog-size` + client output buffers)
- $R_{\text{dirty}} \times T_{\text{fork}}$ = **CoW dirty-page growth** during `BGSAVE` / AOF rewrite (`write/update page rate × snapshot duration`), bounded above by $D_{\text{logical}}$ (`50 GB` worst-case if 100% of pages mutate during snapshot)
- $R_{\text{OS}} \approx 8\text{–}16\text{ GB}$ (Linux kernel, page cache, `redis_exporter`, `node_exporter`)

### Sizing Scenarios (Sensitivity Analysis)

| Workload Profile | CoW Dirty Pages During Fork | Calculated Minimum RAM | Candidate Host Tier | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Read-Heavy (90% reads, low mutation during `BGSAVE`)** | `~10 GB` (~20% pages dirtied) | `~80–85 GB` | **96 GB RAM** | Safe if `BGSAVE` runs off-peak and replicas absorb snapshot duty |
| **Balanced / Write-Heavy (Sustained mutations during `BGSAVE`)** | `~25–40 GB` (50–80% pages dirtied) | `~95–118 GB` | **128 GB RAM** *(Hypothesis)* | Matches earlier 128 GB hypothesis; **must be validated with production write-rate benchmark** |
| **Worst-Case Churn (100% key overwrite during fork)** | `50 GB` (full 2× CoW) | `~130–134 GB` | **128–192 GB RAM** or disable `BGSAVE` on primary | Run `BGSAVE` primarily on replicas (not primaries) to cut CoW risk |

> **OS Prerequisites:** `vm.overcommit_memory = 1` (prevent `fork()` ENOMEM), Transparent Huge Pages disabled (`never` — avoids 2 MB CoW amplification), swap disabled (`swapoff -a`).

---

## 3. Replication Bandwidth, Backlog, Latency & Disk IOPS

- **Assumption Example (must be calibrated to actual app TPS):** Suppose cluster peak is **25,000–50,000 writes/sec** (`5,000–10,000 writes/sec` per shard) at `1 KB` average serialized command size:
  - Per shard steady-state replication rate = `5–10 MB/s` (`40–80 Mbps`).
  - **5 shards (DC1 -> DC2 chained Tier-1):** `200–400 Mbps` steady-state WAN bandwidth.
  - **Provisioned WAN Target (`2.5×` burst/catch-up headroom):** `1 Gbps` minimum dedicated WAN/inter-region peering link (`2 Gbps` recommended if `FULLRESYNC` of a 50 GB shard must finish within ~4–7 minutes).
- **Replication Backlog (`repl-backlog-size`):**
  - At `10 MB/s` per shard, `repl-backlog-size = 4gb` holds `~409 seconds (~6.8 minutes)` of writes in primary RAM so short WAN interruptions recover via fast partial `PSYNC` instead of a full 50 GB RDB transfer.
- **Network Latency Impact:**
  - Intra-DC LAN RTT (`< 1 ms`) keeps local replica lag sub-millisecond to tens of ms under normal load.
  - Inter-DC WAN RTT (`10–50 ms` depending on geography) does **not** block client writes (because replication is async), *but* increases the async RPO window during high write bursts or packet loss.
- **Disk IOPS & Persistence Overhead:**
  - `appendfsync everysec` batches disk flushes once per second (low write-path latency impact, max ~1s AOF flush risk on local power loss).
  - `no-appendfsync-on-rewrite yes` prevents `fsync` stalls on the primary while a background AOF rewrite or `BGSAVE` consumes sequential SSD bandwidth.

---

## 4. Surviving DC Capacity & Expansion Strategy

- **Failover Load Handling:** DC2 is provisioned with the **identical hardware profile** as DC1 (10 nodes, same vCPU/RAM/NIC, redundant HAProxy tier). During normal operation DC1 runs below `50%` CPU/NIC so DC2 can absorb `100%` of production workload without saturation.
- **Post-Failover Protection:** Proxy connection pooling (`maxconn` limits) prevents thundering-herd TCP storms during cutover; scheduled `BGSAVE` jobs pause for the first 5 minutes post-failover.
- **Expansion Strategy:**
  - *Vertical:* Scale RAM/CPU if write churn pushes CoW overhead above 70% RAM.
  - *Horizontal:* Add shard pairs (e.g., 5 -> 8 or 10 shards) and re-balance key prefixes/hash slots via proxy or KeyDB Cluster resharding; add local read replicas if read QPS outgrows write QPS.

---

## 5. Initial RPO & RTO Objectives and Assumptions

| Failure Scenario | Initial Target RPO | Initial Target RTO | Key Technical Assumptions |
| :--- | :--- | :--- | :--- |
| **Individual Primary Node Failure (Intra-DC)** | **> 0 (Target: < 1s)** | **< 10–15 sec** | Async replication means last in-flight writes before crash can be lost. Assumes Witness + fencing + promotion + HAProxy check (`2s × 2`) completes in <15s. |
| **Replica Node Failure** | **0 (No writer lost)** | **0 (Service uninterrupted)** | Primary stays online; single-node redundancy drops until replica restarts and `PSYNC` catches up. |
| **Inter-DC WAN Disconnection** | **0 on DC1 (DC1 stays active)** | **0 (No DC cutover)** | Witness remains reachable from DC1; DC2 stays fenced read-only. If WAN outage exceeds backlog window (~6.8 min at 10 MB/s), recovery requires `FULLRESYNC`. |
| **Complete DC1 Outage (Failover to DC2)** | **> 0 (Target: < 5s under normal WAN)** | **30–60 sec** | RPO equals actual inter-DC replication lag at the instant DC1 died (`async`!). Assumes Witness confirms outage (`10s`), fences DC1 (`5s`), promotes DC2 (`5s`), and GSLB TTL (`10–30s`) propagates. |
| **Complete DC2 Outage** | **0 on DC1** | **0 (DC1 unaffected)** | DR redundancy is lost until DC2 recovers; if `min-replicas-to-write 1` is active, DC1 local replica keeps it satisfied. |

*(All PoC timings and actual observed lag will be measured experimentally in Phases 3 and 5 — never fabricated.)*
