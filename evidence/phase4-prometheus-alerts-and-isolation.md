# Phase 4 Evidence — Network Isolation, Prometheus Queries & Controlled Alert Verification

## 1. Network Isolation Fix & Re-Verification
- **Change Applied (`docker-compose.yml`):** Replaced shared `deloitte_witness_net` with `deloitte_witness_dc1_net` (DC1 KeyDB + Witness + HAProxy + Exporter) and `deloitte_witness_dc2_net` (DC2 KeyDB + Witness + HAProxy + Exporter), plus `deloitte_mon_net` (Exporter + Prometheus + Grafana + HAProxy).
- **Result:** `deloitte_wan_net` is now the **only** shared network between DC1 and DC2 KeyDB containers.
- **Verification During WAN Disconnect (`docker network disconnect deloitte_wan_net keydb-dc2-cross`):**
  - `docker exec keydb-dc2-cross keydb-cli -h keydb-dc1-primary -p 6379 PING` -> `Could not connect to Redis at keydb-dc1-primary:6379: Name or service not known` (zero alternate path).
  - `dc3-witness` (`/status`) continued probing all 3 targets (`reachable: True` on `dc1-primary`, `dc1-local`, `dc2-cross`).
  - After waiting `42s` (past `30s` `repl-timeout`), `keydb-dc2-cross` reported `master_link_status:down`, `master_link_down_since_seconds:23`, `slave_repl_offset:1197`.

## 2. Prometheus Targets & Live Query Outputs
- **Active Targets (`http://127.0.0.1:19090/api/v1/targets`):** All 6 targets `health=up`:
  - `keydb_nodes`: `keydb-dc1-primary`, `keydb-dc1-local`, `keydb-dc2-cross`, `keydb-dc2-local`
  - `haproxy_router`: `keydb-haproxy-router`
  - `prometheus`: `localhost:9090`
- **Sample Healthy Baseline Queries:**
  - `redis_up`: `1` on all 4 nodes
  - `redis_memory_used_bytes / redis_memory_max_bytes`: `0.2837` – `0.2840` (~28.4%)
  - `redis_connected_slaves`: `2` on `dc1-primary`, `1` on `dc2-cross`, `0` on `dc1-local` & `dc2-local`
  - `redis_master_link_up`: `1` on all 3 replicas
  - `redis_master_last_io_seconds_ago`: `3`–`5` seconds (under `repl-ping-replica-period 5`)
  - Derived byte-offset lag: `0` bytes at steady state (minor negative transient like `-14 B` possible during active writes because `redis-exporter` scrapes each node sequentially by a few milliseconds)
  - `haproxy_backend_active_servers{proxy="be_keydb_writers"}`: `1`

## 3. Controlled Alert Trigger During WAN Disconnect (`http://127.0.0.1:19090/api/v1/alerts`)
- **Healthy Baseline Alerts:** `[]` (0 firing)
- **During WAN Cut (`25 × 3 KB` writes on DC1 + `42s` wait):**
  - `KeyDBInterDCConnectivityFailure` (`keydb-dc2-cross`, severity `critical`): **`firing`** (`value: 0`)
  - `KeyDBReplicaDisconnected` (`keydb-dc2-cross`, severity `critical`): **`firing`** (`value: 0`)
  - `KeyDBReplicationLagHigh` (`keydb-dc2-cross` & `keydb-dc2-local`, severity `warning`): **`firing`** (`value: 76,266` bytes lag)
  - `KeyDBReplicationIOStall` (`keydb-dc2-local`, severity `warning`): **`pending`** (`value: 20` seconds)
- **Post-Recovery (`docker network connect deloitte_wan_net keydb-dc2-cross` + 15s):**
  - All 4 nodes synced `phase4:wan_cut:24` (`3000` bytes).
  - Active alerts returned to `[]`.

> **Notification Delivery Scope:** Alerts are evaluated and verified inside Prometheus (`/api/v1/alerts`). External Alertmanager receivers (Slack/PagerDuty/email) are **not** configured in this local PoC, so production alert delivery is not claimed.

## 4. Grafana Dashboard Screenshots
- Healthy baseline: `evidence/phase4-grafana-healthy.png`
- WAN cut & firing lag/disconnect state: `evidence/phase4-grafana-wan-cut.png`
