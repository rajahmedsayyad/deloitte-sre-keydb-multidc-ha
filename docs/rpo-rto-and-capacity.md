# RPO / RTO Analysis & Capacity Planning Summary

> Consolidates measured local PoC timings (never extrapolated as production guarantees) alongside proposed production capacity and RPO/RTO targets for the **20-node enterprise KeyDB architecture (10 DC1 + 10 DC2, 50 GB provisioned storage/node)**.

---

## 1. Measured PoC Timings vs. Proposed Production RTO

| Failure / Recovery Event | Measured Local PoC Time *(Observed)* | Proposed Production Target RTO | Why Production Differs from Local PoC |
| :--- | :--- | :--- | :--- |
| **Multiple Replica Failure Recovery** (`Test 1`) | **`15.55s`** (container restart + converge; 0 client write downtime) | **0s** client downtime (`< 30s` node auto-recovery) | Real EC2/ASB replacement + `50 GB` `PSYNC`/`FULLRESYNC` takes minutes if outside backlog. |
| **DC1 Outage -> Controlled Failover to DC2** (`Test 2`) | **`19.50s`** (`safe_failover.py` + HAProxy `tcp-check` convergence) | **30–60s** (excluding manual approval delay if semi-automated) | Includes multi-AZ Witness quorum verification, Route 53 DNS TTL propagation (`5–10s`), NLB drain, and SG/VIP fencing across 5 shards. |
| **DC1 Restoration, Resync & Fenced Switchback** (`Test 3`) | **`28.09s`** (drain + physical fence + promotion + `PSYNC`) | **2–10 min** (planned maintenance window) | Syncing `50 GB/shard` delta across WAN depends on backlog hit vs. `FULLRESYNC` bandwidth (`1–2 Gbps`). |
| **DC2 Outage Recovery** (`Test 4`) | **`15.48s`** (DC1 uninterrupted) | **0s** DC1 write downtime (`5–15 min` DR resync) | DC1 serves uninterrupted; DC2 recovery speed depends on whether `repl-backlog-size` covers the outage duration. |
| **RDB Backup + Isolated Restore** (`Phase 6`) | **`< 5s`** (`2.58 KB`, `53` keys) | **5–15 min** per `50 GB` shard | Loading `~30–40 GB` compressed RDB from S3/EBS and replaying AOF scales linearly with dataset size & SSD IOPS. |

---

## 2. Asynchronous Replication & Non-Zero Potential RPO

- **Fundamental Rule:** KeyDB replication (`DC1 Primary -> DC1 Local` and `DC1 Primary -> DC2 Cross-DC`) is **asynchronous**. The primary acknowledges `+OK` to the client immediately after local memory/AOF write, before TCP replication buffers flush to replicas.
- **Why RPO Is Non-Zero (`RPO > 0`):**
  - **Abrupt DC1 Primary Crash / Outage:** Any write acknowledged in the final milliseconds (intra-DC) or seconds (inter-DC under WAN RTT/bursts) that has not arrived at `DC2 Cross-DC` is **lost** upon promoting DC2.
  - **Planned Switchback / Maintenance:** Using `CLIENT PAUSE <ms> WRITE` + confirming `LAG_BYTES == 0` before physically fencing the old writer reduces planned-switchover data loss to near-zero (verified in Test 3).
- **Proposed Production RPO Targets:**
  - *Intra-DC primary crash:* **< 1 second** (sub-ms LAN RTT; bounded by local network flush).
  - *Complete DC1 outage:* **< 1–5 seconds** under healthy WAN (`10–40 ms` RTT, `1–2 Gbps` link); degrades proportionally if WAN saturates (`KeyDBReplicationLagHigh` / `KeyDBReplicationIOStall` alert early!).

---

## 3. 50 GB Provisioned Storage vs. Usable RAM / Dataset Capacity

| Dimension | Per Node (Prod) | 20-Node Total | Critical Distinction |
| :--- | :--- | :--- | :--- |
| **Assignment Storage Spec** | `50 GB` | `1,000 GB` (`250 GB` unique across 5 shards × 4 copies) | Logical dataset budget (`maxmemory = 50gb`), **not** total RAM or disk needed. |
| **Usable RAM Required (Hypothesis)** | **~96–128 GB** (initial hypothesis; see `capacity-planning.md` formula) | `1,920–2,560 GB` | Must cover `50 GB` data + `~8 GB` allocator/metadata + `~8 GB` buffers/backlog + **CoW `fork()` dirty pages during `BGSAVE`/AOF rewrite** + `~16 GB` OS. |
| **Persistent Disk (EBS `gp3`)** | **250–300 GB** (`3,000+` IOPS) | `5,000–6,000 GB` | Stores `dump.rdb` (`~30–40 GB`) + `appendonly.aof` (peaks at `2×` = `100 GB` mid-rewrite) + logs. Provisioning `50 GB` disk would fail AOF rewrite! |
| **Local PoC Equivalent** | `64 MB` `maxmemory`, `192 MB` container cap | `256 MB` `maxmemory` across 4 containers | Sized safely for a `16 GB` Windows laptop while exercising real `-OOM` and persistence behavior. |

---

## 4. Replication Backlog, Bandwidth & Surviving-DC Failover Capacity

- **Replication Backlog (`repl-backlog-size`):**
  - Example assumption: `10,000 writes/sec` per shard × `1 KB` = `10 MB/s` (`80 Mbps`/shard; `400 Mbps` across 5 shards DC1->DC2).
  - Setting `repl-backlog-size = 4gb` per shard buffers `4,096 / 10 ≈ 409 seconds (~6.8 minutes)` of writes in RAM so brief WAN blips recover via fast `PSYNC` rather than `50 GB` `FULLRESYNC`.
- **Network Bandwidth:** Provision **`1–2 Gbps`** dedicated inter-region link (`2.5×` burst/catch-up headroom over `400 Mbps` steady state).
- **Surviving DC Capacity:** DC2 matches DC1 hardware (`10` nodes, identical vCPU/RAM/NIC, redundant HAProxy tier). Keeping DC1 steady-state CPU/NIC `<= 50%` ensures DC2 absorbs `100%` of production load during DC1 outage without overload, aided by HAProxy `maxconn` pooling and pausing non-critical snapshots during the first 5 minutes post-failover.
