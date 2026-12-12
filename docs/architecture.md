# Enterprise & PoC Architecture (`deloitte-keydb-ha-poc`)

> **Provenance & Corrections from Earlier Draft (`Assignment 1/docs/01-architecture-and-topology.md`):**
> - **Reused:** 5-shard distribution across 20 nodes (10 in DC1, 10 in DC2), rack/AZ anti-affinity, staggered primaries, GSLB + HAProxy/Envoy client entry pattern, and the independent DC3 Witness concept.
> - **Corrected:**
>   1. Removed all claims of synchronous intra-DC replication — KeyDB replication is **asynchronous** (`RPO > 0`).
>   2. Narrowed the local PoC to **4 KeyDB nodes** (1 representative shard) to fit a 16 GB Windows host within the 6-hour budget.
>   3. Replaced reliance on Sentinel alone with an explicit **DC3 Quorum Witness + Pre-Promotion Fencing Gate**.
>   4. Verified DC2 chained replication (`dc2-cross -> dc2-local`) experimentally in Phase 3 (`PSYNC` preserved on promotion).
>   5. Split Witness connectivity into `witness_dc1_net` and `witness_dc2_net` in Phase 4 so `wan_net` is the sole KeyDB-to-KeyDB inter-DC link.

---

## 1. Clear Boundary: Production Blueprint vs. Local PoC

| Dimension | Proposed Enterprise Production (20 Nodes) | Local 6-Hour Docker PoC (4 Nodes) |
| :--- | :--- | :--- |
| **Data Centres** | Two geographically separated DCs (`DC1` Active, `DC2` DR) + `DC3` Witness | Simulated via isolated Docker bridge networks (`dc1_net`, `dc2_net`, `wan_net`, `witness_dc1_net`, `witness_dc2_net`, `mon_net`) |
| **KeyDB Nodes** | **20 nodes total:** 10 in DC1 (5 Primaries + 5 Local Replicas), 10 in DC2 (5 Cross-DC + 5 Local Replicas) | **4 nodes total (1 shard):** `keydb-dc1-primary`, `keydb-dc1-local`, `keydb-dc2-cross`, `keydb-dc2-local` |
| **Storage / Memory** | 50 GB logical capacity per node (`250 GB` unique dataset); `250–300 GB` EBS `gp3`; RAM sized per `capacity-planning.md` | `64 MB` `maxmemory` cap (`192 MB` container cap) + persistent Docker volumes |
| **Witness / Quorum** | Dedicated quorum service in independent 3rd site/region (`DC3`) + SG/NLB/Route 53 fencing | `dc3-witness` container bridging `witness_dc1_net` & `witness_dc2_net` (`127.0.0.1:18080`, declaration-only `/fence`) |
| **Traffic Routing** | GSLB (Route 53 / F5 GTM / BGP Anycast) -> redundant HAProxy/Envoy tier per DC | Single `haproxy-router` (`127.0.0.1:16379`, stats `127.0.0.1:18404`) with Docker DNS resolver (`127.0.0.11:53`) |
| **Observability** | HA Prometheus + Alertmanager (Slack/PagerDuty) + Grafana + S3 CRR backups | `redis-exporter` (`127.0.0.1:19121`) + `prometheus` (`127.0.0.1:19090`) + `grafana` (`127.0.0.1:13000`) on `mon_net` |

---

## 2. Enterprise Production Topology (20 Nodes: 10 DC1 + 10 DC2)

A **five-shard, single-writer-per-shard** architecture partitions the `250 GB` logical dataset across 5 independent shards (`50 GB` logical dataset per shard):

| Shard | Logical Data | DC1 Rack/AZ-A | DC1 Rack/AZ-B | DC2 Rack/AZ-A | DC2 Rack/AZ-B |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Shard 1** | 50 GB | `dc1-s1-primary` | `dc1-s1-local` | `dc2-s1-cross` | `dc2-s1-local` |
| **Shard 2** | 50 GB | `dc1-s2-local` | `dc1-s2-primary` | `dc2-s2-local` | `dc2-s2-cross` |
| **Shard 3** | 50 GB | `dc1-s3-primary` | `dc1-s3-local` | `dc2-s3-cross` | `dc2-s3-local` |
| **Shard 4** | 50 GB | `dc1-s4-local` | `dc1-s4-primary` | `dc2-s4-local` | `dc2-s4-cross` |
| **Shard 5** | 50 GB | `dc1-s5-primary` | `dc1-s5-local` | `dc2-s5-cross` | `dc2-s5-local` |

### Failure-Domain & Connectivity Rules
1. **Rack / Power / AZ Anti-Affinity:** A primary and its local replica never share a hypervisor, rack, PDU, or Availability Zone.
2. **Staggered Primaries:** Primaries are split 3/2 across Rack A and Rack B so a single rack outage impacts at most 3 of 5 shards rather than all 5 simultaneously.
3. **Single Authoritative Writer per Shard:** Only the active DC1 primary (or promoted DC2 primary after quorum + fencing) accepts writes. All replicas enforce `replica-read-only yes`.
4. **Application Connectivity:**
   - **Intra-DC:** Clients connect through a local redundant proxy tier (HAProxy/Envoy) or shard-aware SDK routed to active primaries.
   - **Inter-DC Failover:** GSLB (`5–10s` DNS TTL or BGP VIP move) shifts clients from DC1 to DC2 **only** after the quorum & fencing controller completes pre-promotion fencing and promotes DC2.

---

## 3. Local PoC Topology (4 KeyDB Nodes + Witness + Proxy + Monitoring)

See [diagrams/topology.mmd](../diagrams/topology.mmd) and `docker-compose.yml` for exact container definitions.

- **Security / Port Exposure:** None of the 4 KeyDB containers publish host ports (`6379/tcp` remains internal to Docker networks). Operational inspection uses `docker exec <node> keydb-cli`, and applications connect strictly through HAProxy on `127.0.0.1:16379`.
- **`deloitte_dc1_net`:** Internal DC1 network connecting `keydb-dc1-primary` and `keydb-dc1-local` (`--replicaof keydb-dc1-primary 6379`).
- **`deloitte_wan_net`:** Dedicated inter-DC link connecting **only** `keydb-dc1-primary` and `keydb-dc2-cross`. Disconnecting `keydb-dc2-cross` from `deloitte_wan_net` (`docker network disconnect deloitte_wan_net keydb-dc2-cross`) cleanly simulates a complete WAN partition with zero alternate KeyDB-to-KeyDB path.
- **`deloitte_dc2_net`:** Internal DC2 network connecting `keydb-dc2-cross` and `keydb-dc2-local` (`--replicaof keydb-dc2-cross 6379`).
- **`deloitte_witness_dc1_net` & `deloitte_witness_dc2_net`:** Split witness/control segments so `dc3-witness` (`127.0.0.1:18080`), `haproxy-router` (`127.0.0.1:16379`, `127.0.0.1:18404`), and `redis-exporter` (`127.0.0.1:19121`) reach both DCs without bridging DC1 and DC2 KeyDB containers onto a shared network.
- **`deloitte_mon_net`:** Out-of-band monitoring network connecting `redis-exporter`, `haproxy-router`, `prometheus` (`127.0.0.1:19090`), and `grafana` (`127.0.0.1:13000`).
