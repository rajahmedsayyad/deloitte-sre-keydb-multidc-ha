# Hybrid Implementation Strategy — Local PoC vs. AWS Production Cloud Design

> **Cloud Safety Statement:** This document is **architecture and design documentation only**. **Zero AWS resources, EC2 instances, VPCs, load balancers, or charges were created** during this project.

---

## 1. Implementation Boundary & Component Classification

| Component | Status Classification | Local PoC Implementation | Proposed AWS Production Cloud |
| :--- | :--- | :--- | :--- |
| **4-Node KeyDB Replication** | **Implemented and tested locally** | `eqalpha/keydb:x86_64_v6.3.4` (`64mb` cap) in Docker Compose | **Proposed for production cloud:** 20 nodes (`10` DC1 + `10` DC2, 5 shards × `50 GB` logical/node) on EC2 (`r6i` family) |
| **HAProxy Smart Routing & Dynamic DNS** | **Implemented and tested locally** | `haproxy:2.9.9-alpine` probing `role:master` with `127.0.0.11:53` resolver | **Proposed for production cloud:** Multi-AZ HAProxy/Envoy ASG behind internal AWS NLB + Route 53 failover health checks |
| **Safe Failover, Resync & Validation Scripts** | **Implemented and tested locally** | `scripts/*.py` with dry-run defaults & operator gates | **Proposed for production cloud:** Run from bastion/SSM Automation with IAM role + physical/network fencing APIs |
| **Prometheus + `redis_exporter` + Grafana** | **Implemented and tested locally** | `v2.53.0` + `v1.62.0` + `11.1.0` on `mon_net` | **Proposed for production cloud:** HA Prometheus (or Amazon Managed Prometheus) + Alertmanager + Grafana |
| **Cross-Region Quorum Witness & STONITH Fencing** | **Not implemented** *(Local simulation only)* | Single-host `dc3-witness` container (declaration `/fence` only) | **Proposed for production cloud:** Independent witness/etcd cluster in 3rd AWS Region (`ap-southeast-1`) + EC2/SG/NLB fencing |
| **mTLS / Stunnel Inter-DC Tunnel** | **Not implemented / Not tested** | Plain TCP inside local Docker `deloitte_wan_net` | **Proposed for production cloud:** Transit Gateway inter-region peering + TLS/Stunnel encryption |
| **Alertmanager / PagerDuty / Slack Delivery** | **Not implemented / Not tested** | Alerts verified in Prometheus `/api/v1/alerts` only | **Proposed for production cloud:** HA Alertmanager -> SNS -> PagerDuty / Slack |
| **Automated S3 Off-Site RDB Backups** | **Not implemented / Not tested** | Local persistent Docker volumes only | **Proposed for production cloud:** Replica-offloaded `BGSAVE` -> encrypted S3 + Cross-Region Replication |

---

## 2. Proposed AWS Multi-Region Architecture (20 KeyDB Nodes + DC3 Witness)

```mermaid
flowchart TB
    Clients["Production App Tiers (Private Subnets / VPC)"] --> R53["Amazon Route 53 Health Checks (TTL 5-10s)"]
    R53 -->|"Active (Normal)"| NLB1["DC1 Internal NLB (ap-south-1)"]
    R53 -.->|"Failover Only After Quorum + Fencing"| NLB2["DC2 Internal NLB (ap-south-2)"]

    subgraph DC3["DC3 Witness Region — ap-southeast-1 (3rd Failure Domain)"]
        W3["Quorum Witness / Fencing Controller (Multi-AZ EC2 + IAM/SSM Fencing)"]
    end

    subgraph DC1["DC1 — ap-south-1 Mumbai (10 KeyDB Nodes: 5 Shards)"]
        HP1["HAProxy / Envoy Tier (AZ-a, AZ-b)"]
        K1P["5 Primary Shards (50 GB logical each, AZ-a/b)"]
        K1R["5 Local Replicas (Opposite AZ, 50 GB logical each)"]
        NLB1 --> HP1 --> K1P
        K1P -->|"Intra-Region Async"| K1R
    end

    subgraph DC2["DC2 — ap-south-2 Hyderabad (10 KeyDB Nodes: 5 Shards)"]
        HP2["HAProxy / Envoy Tier (AZ-a, AZ-b)"]
        K2C["5 Cross-Region Replicas (Tier-1, 50 GB logical each)"]
        K2L["5 Local Replicas (Tier-2 Chained, Opposite AZ)"]
        NLB2 -.-> HP2 -.-> K2C
        K2C -->|"Intra-Region Chained Async"| K2L
    end

    K1P -->|"TGW Inter-Region Peering + mTLS"| K2C
    W3 -.->|"Probes + Fencing Gate"| DC1
    W3 -.->|"Quorum + Promotion"| DC2
    K2C -.->|"Off-peak RDB Backups"| S3["Amazon S3 (KMS + CRR)"]
```

### Key Cloud Design Decisions
1. **Geographical Separation:** `DC1` in `ap-south-1` (Mumbai), `DC2` in `ap-south-2` (Hyderabad), `DC3 Witness` in `ap-southeast-1` (Singapore). All 3 failure domains are physically isolated against regional power, fiber, or control-plane events.
2. **20-Node Shard & Failure-Domain Placement:** 5 shards (`50 GB` logical data each = `250 GB` unique dataset). Primary and local replica of every shard sit in different Availability Zones (`AZ-a` vs `AZ-b`), with primaries staggered `3/2` across AZs.
3. **50 GB Provisioned Storage != 50 GB Usable In-Memory Dataset:**
   - **Provisioned EBS `gp3` Volume (`250–300 GB` / node):** Stores `dump.rdb`, `appendonly.aof` (up to `2×` dataset during rewrite), and logs — **does not expand RAM capacity**.
   - **Usable In-Memory Capacity (`maxmemory = 50 GB`):** Requires memory-optimized EC2 hosts (e.g., `r6i.4xlarge` `128 GB` RAM as initial hypothesis, subject to `memtier_benchmark` CoW fork validation per `docs/capacity-planning.md`).
4. **Surviving DC Capacity:** `DC2` runs identical instance types (`10 × r6i.4xlarge` + redundant HAProxy/NLB), ensuring `DC1` peak load (`<=50%` utilization normally) fits inside `DC2` on failover without overloading.
5. **Private Networking & Security:**
   - Dedicated private subnets (no public IPs on KeyDB nodes).
   - **AWS Transit Gateway** inter-region peering (`ap-south-1` <-> `ap-south-2`) with Security Groups allowing port `6379` (or `16379` Stunnel mTLS) **only** between authorized shard pairs, plus NACL guardrails.
   - Witness (`ap-southeast-1`) probes both regions over private peering and executes actual fencing (revoking DC1 Security Group ingress / NLB target registration / Route 53 weight) **before** promoting DC2.

---

## 3. Realistic Cost-Estimation Methodology (Framework Only — No Cloud Charges Incurred)

Rather than inventing a static dollar quote, production cost is estimated across 5 measurable drivers using current AWS regional pricing at deployment time:

$$\text{Monthly Cost} = C_{\text{EC2}} + C_{\text{EBS}} + C_{\text{Network/TGW}} + C_{\text{LB/DNS}} + C_{\text{Obs/S3}}$$

1. **Compute (`C_EC2`):** `20 ×` memory-optimized KeyDB nodes (e.g., `r6i.4xlarge` or `r6i.2xlarge` after CoW testing — Savings Plans/RIs reduce on-demand by ~30–40%) + `4 ×` HAProxy nodes (`c6i.large`) + `3 ×` Witness/Monitoring nodes (`t3.small`–`m6i.large`).
2. **Storage (`C_EBS`):** `20 × 250–300 GB` EBS `gp3` (`3,000` baseline IOPS, `250 MB/s` throughput) + snapshot storage.
3. **Inter-Region Replication Transfer (`C_Network/TGW`):** `(Write Bytes/sec × 86,400 × 30) / 10^9 GB/month` across Transit Gateway inter-region peering (typically the largest variable driver under heavy write churn!).
4. **Load Balancing & DNS (`C_LB/DNS`):** 2 internal NLBs (hourly + LCU) + Route 53 hosted zone & health checks.
5. **Backups & Monitoring (`C_Obs/S3`):** S3 Standard/IA for RDB archives (`5 shards × ~35 GB/snapshot × retention`) + CRR + Prometheus storage.

---

## 4. Hybrid Local Simulation Limitations
- **Single Physical Host:** All 9 containers share one Windows 11 host CPU, RAM (`15.4 GB`), and Docker Desktop WSL2 kernel; network outages are simulated via `docker stop` / `docker network disconnect`.
- **Single Representative Shard:** Local PoC runs 4 KeyDB nodes (1 shard) instead of 20 nodes (5 shards).
- **Witness & Fencing Simulation:** Local `dc3-witness` `/fence` records state only; actual node isolation relies on operator `docker stop` rather than cloud SG/Route 53/STONITH APIs.
