# Replication Design & KeyDB Mode Evaluation

## 1. Fundamental Truth: KeyDB Replication Is Asynchronous

KeyDB (like Redis) replicates writes from primary to replica **asynchronously**:
1. The client sends `SET key val` to the primary.
2. The primary executes the write in memory, appends to its local AOF (if enabled), and immediately returns `+OK` to the client.
3. The replication stream sends the command to connected replicas in the background over TCP.

**Implications:**
- **Do NOT claim zero data loss (RPO = 0):** If the primary suffers an abrupt crash (`kill -9`, kernel panic, sudden power loss) after acknowledging `+OK` to the client but before the TCP replication buffer flushes to a replica, those acknowledged writes are **lost** on failover.
- **`WAIT <numreplicas> <timeout>` nuance:** KeyDB supports the `WAIT` command to block a client connection until N replicas acknowledge receipt of the write offset. However, `WAIT` adds WAN/LAN round-trip latency to every write, degrades availability if replicas lag, and still does not make KeyDB a Raft/Paxos consensus database (e.g., it does not by itself prevent stale-primary reads/writes during a partition without fencing). Our PoC uses standard async replication with `min-replicas-to-write` analyzed as a safety-vs-availability trade-off.

---

## 2. Evaluation of KeyDB Replication & HA Modes

| Mode | How It Works | Verdict for This Architecture |
| :--- | :--- | :--- |
| **Primary-Replica (`REPLICAOF`, Single Writer)** | One authoritative primary per shard accepts writes; replicas stay `replica-read-only yes`. | **SELECTED.** Deterministic write ordering, zero multi-writer conflict ambiguity, cleanest fit for regulated/transactional workloads. |
| **Active-Replica (`active-replica yes`)** | Two or more KeyDB nodes accept writes simultaneously and replicate bi-directionally using timestamp Last-Write-Wins (LWW). | **REJECTED for authoritative PoC.** Does **not** solve split-brain or data consistency: clock skew (NTP drift) or concurrent writes during a WAN cut cause silent overwrites and lost updates. |
| **KeyDB Cluster (`cluster-enabled yes`)** | Built-in 16,384 hash-slot sharding across masters with gossip protocol (`port + 10000`) and majority-master election. | **ENTERPRISE SHARDING OPTION (with caveat).** Useful for scaling 5 shards across 10 nodes in DC1, *but* splitting cluster masters 50/50 across DC1 & DC2 breaks majority election on WAN partition unless DC3 hosts voting masters/arbiters. In our 4-node PoC, we model 1 shard in Primary-Replica mode rather than mixing cluster gossip and manual multi-DC failover. |
| **Sentinel (`redis-sentinel` / `keydb-sentinel`)** | External quorum processes monitor primary `INFO`, trigger `REPLICAOF NO ONE`, and publish new primary IP. | **INSUFFICIENT ALONE.** (1) Sentinel compatibility varies/is deprecated in newer KeyDB builds and must never be assumed without testing; (2) Sentinel cannot reliably fence an old primary across a cross-DC asymmetric partition or switch GSLB/HAProxy VIPs cleanly; (3) Two DCs cannot host a 3-site Sentinel majority without an external DC3 site. |

> **Design Rule:** Do not mix Primary-Replica, Active-Replica, and Cluster modes in the PoC. We use **single-writer Primary-Replica (`REPLICAOF`)** paired with an explicit **DC3 Witness + Pre-Promotion Fencing Controller**.

---

## 3. Chained vs. Direct Replication in DC2 (Experimental Gate)

### Option A — Chained (Cascading) Replication
`DC1 Primary` -> `DC2 Cross-DC Replica` -> `DC2 Local Replica`

- **Why consider it:**
  - Halves WAN replication egress (5 streams cross WAN instead of 10 in enterprise).
  - If DC1 fails and `DC2 Cross-DC Replica` promotes (`REPLICAOF NO ONE`), `DC2 Local Replica` **already replicates from it**, preserving immediate local redundancy in DC2.
- **Limitations & Lag Implications:**
  - **Additive lag:** `DC2 Local` accumulates `DC1->DC2 WAN delay + DC2 Cross-DC->Local processing delay`.
  - **Cascading resync risk:** If `DC2 Cross-DC` disconnects or performs a `FULLRESYNC` from DC1, `DC2 Local` can also experience a resync/reset (`repl-diskless-sync` helps minimize disk bottleneck).

### Option B — Direct Fan-Out Replication (Fallback)
`DC1 Primary` -> `DC2 Cross-DC Replica` **AND** `DC1 Primary` -> `DC2 Local Replica`

- **Why keep as fallback:** Lower lag on `DC2 Local`, no cascading failure from `DC2 Cross-DC` restarts.
- **Trade-off:** Doubles WAN replication traffic (`10` cross-DC streams in enterprise), and requires re-pointing `DC2 Local` to `DC2 Cross-DC` during DC1 failover.

### Phase 2 / Phase 3 Experimental Decision Rule
We will **test chained replication directly on `eqalpha/keydb:x86_64_v6.3.4` in Phase 2/3**:
- Verify `role:slave`, `master_link_status:up`, `slave_repl_offset` propagation end-to-end across all 3 tiers (`DC1 Primary -> DC2 Cross-DC -> DC2 Local`).
- Verify what happens to `DC2 Local` when `DC2 Cross-DC` promotes (`REPLICAOF NO ONE`).
- **If chained replication works reliably**, keep Option A and document measured hop lag. **If any instability or KeyDB version bug appears**, switch immediately to Option B (Direct Fan-Out) and update the topology.
