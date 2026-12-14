# Failover, Quorum Witness, Pre-Promotion Fencing & Recovery Methodology

See [diagrams/failover-sequence.mmd](../diagrams/failover-sequence.mmd) for the step-by-step sequence diagram.

---

## 1. Why Two Data Centres Alone Cannot Guarantee Safe Failover

Consider a WAN fiber cut between DC1 and DC2 while both data centres are actually healthy:
- DC2 sees `DC1 Primary` unreachable and assumes DC1 is dead.
- Meanwhile, clients connected to DC1 are still writing to `DC1 Primary`.
- If DC2 promotes its replica without consulting a 3rd site, **both DC1 and DC2 accept writes simultaneously (Split-Brain)**, causing unrecoverable key divergence.

---

## 2. Independent 3rd Failure Domain (`DC3 Quorum Witness`) & Fencing

### Quorum Model (2-of-3 Sites)
- **Site 1:** DC1
- **Site 2:** DC2
- **Site 3:** DC3 Witness (lightweight independent arbiter in a 3rd failure domain)

**Decision Matrix:**

| Condition Observed | Quorum State | Allowed Action |
| :--- | :--- | :--- |
| DC1 healthy, DC2 healthy, Witness reachable | 3/3 Healthy | DC1 Primary serves writes; DC2 remains `replica-read-only yes`. |
| **WAN cut between DC1 & DC2** (Witness still reaches DC1) | `DC1 + DC3 = 2/3` | **DC1 keeps serving.** DC2 sees Witness still confirms DC1 alive -> **REFUSE promotion**, keep DC2 read-only. |
| **DC1 unreachable from BOTH DC2 and DC3 Witness** | `DC2 + DC3 = 2/3` | Quorum achieved -> execute **Pre-Promotion Fencing** -> promote DC2. |
| **DC2 down**, DC1 + Witness healthy | `DC1 + DC3 = 2/3` | DC1 continues serving uninterrupted; raise DR redundancy critical alert. |
| **DC3 Witness unreachable** while DC1 or DC2 fails | Only `1/3` confirmed | **FAIL-SAFE HOLD:** Automated failover **refuses blind promotion**; escalate to SRE on-call. |

---

## 3. Mandatory Pre-Promotion Fencing Methodology

> **Golden Rule:** Never promote a new primary merely because a health check failed to reach the old primary. **The previous primary MUST be prevented from accepting client writes BEFORE a new primary is promoted.**

### Production Fencing Layers (Defense in Depth)
1. **Traffic/Proxy Fencing (Hard Client Cutoff):** Remove old DC1 primary from HAProxy/Envoy backends and revoke GSLB/BGP VIP routing so no new or pooled client writes reach DC1.
2. **Witness Lease / Epoch Fencing:** Increment the cluster epoch in `DC3 Witness` and mark `DC1 Primary` as `FENCED` so no future automated job or startup script can treat it as authoritative.
3. **Host / Process Fencing (STONITH / Network ACL):** If DC1 is partially reachable (e.g., degraded network partition), apply security-group/iptables block or issue `REPLICAOF` / `SHUTDOWN` / VM power-off via out-of-band management before promotion.
4. **Protocol Safety Belt (`min-replicas-to-write`):** Configured on primaries (`min-replicas-to-write 1`, `min-replicas-max-lag 10`) so a completely isolated primary stops accepting writes within 10s. *(Caveat: documented operational trade-off if all replicas are simultaneously lost during a DC2 outage + local replica crash.)*

### PoC Fencing Implementation (Implemented in Phase 5)
- `dc3-witness` holds the authoritative cluster epoch, active writer lease, and fence registry (`POST /fence`, `POST /authorize-promotion`).
- Before issuing `REPLICAOF NO ONE` on `keydb-dc2-cross`:
  1. Operator/controller confirms physical isolation or `docker stop` of `keydb-dc1-primary` (never promote while old primary is reachable as `role:master`).
  2. Controller calls `POST /fence` on `dc3-witness` to record the fencing declaration and increment `epoch`.
  3. Controller calls `POST /authorize-promotion`; Witness verifies `old_writer` is listed in `fenced_nodes`, `fenced_confirmed=true`, and `old_writer` is not reachable from DC3 as `role:master`.
  4. **Only after fencing and authorization succeed**, controller promotes `keydb-dc2-cross` (`REPLICAOF NO ONE`), verifies `keydb-dc2-local` replication stays `up`, and validates `haproxy-router` (`be_keydb_writers`) alignment.

#### PoC Fencing State Mechanics & Known Limitations
- **`epoch`:** Monotonically increasing state counter incremented by both `POST /fence` and `POST /authorize-promotion` (currently at `epoch=9` after Phase 5 failovers and switchback).
- **`authoritative_writer`:** Single writer name most recently authorized by `/authorize-promotion` (`keydb-dc1-primary` in steady state).
- **`fenced_nodes` (Append-Only Historical Metadata):** `POST /fence` appends the target node name to `fenced_nodes`, and `/authorize-promotion` updates `authoritative_writer` **without removing** the newly promoted writer from `fenced_nodes`. Furthermore, the current Witness API (`scripts/witness_server.py`) has **no verified post-resynchronization `/unfence` endpoint or lifecycle**. As a result, after Test 2 (DC1 failover) and Test 3 (fenced switchback to DC1), live `/status` shows `authoritative_writer="keydb-dc1-primary"` while `fenced_nodes=["keydb-dc1-primary", "keydb-dc2-cross"]`.
- **Presence in `fenced_nodes` != Active Isolation:** Finding `keydb-dc1-primary` inside `fenced_nodes` reflects **historical fencing audit metadata**, not active infrastructure isolation. A healthy returning node can only be distinguished by checking live probes (`role`, `master_link_status`) alongside `authoritative_writer` and `epoch`.
- **Logical State vs. STONITH:** Calling `/fence` only persists JSON state in `/data/witness_state.json`; it does **not** perform STONITH, IPMI power-off, network ACL drops, or container shutdown. The PoC Witness alone does **not** provide physical fencing or production-grade split-brain prevention — real physical fencing requires out-of-band infrastructure action (container stop, SG revoke, NLB target removal, or VM power-off) plus boot-time fencing before KeyDB starts.
- **`safe_failover.py` Candidate Refusal Impact:** Because `fenced_nodes` retains previously fenced nodes permanently, `scripts/safe_failover.py` refuses any candidate present in `fenced_nodes` (`candidate_fence_history` preflight failure) unless the operator explicitly passes `--allow-previously-fenced` (intended for verified resynced switchback or repeat failover tests). This is a **known operational limitation** of the PoC fencing lifecycle rather than a complete automated unfence design.

---

## 4. Failure & Recovery Workflows

### A. Individual Primary Node Failure (Intra-DC1)
- **Detection:** `keydb-dc1-primary` unreachable by controller + `dc3-witness`, while `keydb-dc1-local` is up.
- **Fencing & Promotion:** Fence `keydb-dc1-primary` at proxy + Witness -> promote `keydb-dc1-local` -> re-point `keydb-dc2-cross` to `keydb-dc1-local` -> restore proxy routing.
- **No DC failover occurs.**

### B. Complete DC1 Outage (Failover to DC2)
- **Detection:** All DC1 nodes unreachable from both `DC2` and `dc3-witness`.
- **Action:** Positive quorum + pre-promotion fencing -> promote `keydb-dc2-cross` -> verify `keydb-dc2-local` redundancy -> switch HAProxy/GSLB traffic to DC2 -> run post-failover read/write and key-count validation.

### C. Complete DC2 Outage (Continuity in DC1)
- **Detection:** DC2 nodes unreachable; `DC1 + DC3 Witness` healthy (`2/3` quorum).
- **Action:** DC1 continues serving workload uninterrupted. Alertmanager/Prometheus fires `DC2Outage` / `ReplicationLinkDown` critical alerts; SRE verifies `min-replicas-to-write` stays satisfied by `keydb-dc1-local`.

### D. Restored DC1 / Old Primary Resynchronisation (Zero Auto-Write Rule)
- **Strict Safeguard:** When DC1 recovers, old DC1 primaries start **fenced** from client traffic (startup/proxy blocks writes to any node not holding the current Witness writer lease).
- **Recovery Steps:**
  1. Controller detects restored `keydb-dc1-primary` and **immediately configures it as a replica** of the active DC2 primary (`REPLICAOF keydb-dc2-cross 6379`, `replica-read-only yes`).
  2. Wait for `master_link_status:up` and replication offset convergence (`lag == 0`).
  3. Re-attach `keydb-dc1-local` (replicating from `keydb-dc1-primary` or `keydb-dc2-cross`).
  4. Validate data consistency (key count + checksum digest comparison).
  5. Only during a **planned maintenance / controlled switchback** (with brief `CLIENT PAUSE` write drain -> offset match -> physical fencing of DC2 writer -> role swap -> Witness epoch bump) does DC1 resume as active writer.

---

## 5. Phase 5 Automation Scripts & Operational Procedures

All scripts live in `scripts/` and never hardcode secrets (reading `WITNESS_URL`, `HAPROXY_HOST`, `HAPROXY_KEYDB_PORT` from environment):

1. **Read-Only Health & Replication Inspection:**
   - `python scripts/health_check.py [--json]` — Inspects all 4 KeyDB nodes and Witness `/health` + `/status`; separates `UNREACHABLE` from `UNEXPECTED_ROLE` and `LINK_DOWN`.
   - `python scripts/replication_status.py [--json]` — Validates upstreams against Witness `authoritative_writer` and computes byte lag only when endpoints are reachable and `link=up` (`UNAVAIL` otherwise, never `0`).
2. **Controlled Failover (`safe_failover.py`):**
   - Dry-run by default. Must physically fence/stop/demote the old writer **before** passing `--execute --confirm-fencing`.
   - Calls `POST /fence` (declaration only) and `POST /authorize-promotion`, then runs `REPLICAOF NO ONE`.
   - For planned switchback to a node present in `fenced_nodes`, requires `--allow-previously-fenced` only after verifying `LAG_BYTES == 0` and physically fencing the current DC2 writer.
3. **Resynchronisation (`resync_restored.py`):**
   - Requires explicit `--node` and `--upstream`. Validates `--upstream` is the Witness `authoritative_writer` (`role:master`) unless `--allow-chained` is supplied.
   - Enforces `replica-read-only yes`, executes `REPLICAOF`, verifies `master_link_status:up`, and reports `PARTIAL (PSYNC)` vs `FULL (RDB/Diskless)` from container logs.
4. **Post-Failover & Recovery Validation (`validate_post_failover.py`):**
   - Enforces single `role:master`, HAProxy `be_keydb_writers` alignment (relying on `resolvers docker_dns 127.0.0.11:53` in `config/haproxy.cfg`), `baseline_test` consistency, and `--write-test` across reachable nodes.
   - Uses `--expected-down <nodes...>` during simulated outages to distinguish `SURVIVING_DC=PASS` from `OVERALL=PARTIAL` without hiding unavailable nodes.

