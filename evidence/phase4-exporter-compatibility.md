# Phase 4 Evidence — `redis_exporter` Compatibility Against KeyDB v6.3.4

- **Exporter Image:** `oliver006/redis_exporter:v1.62.0-alpine` (`Redis Metrics Exporter v1.62.0`, Go `1.22.5`)
- **Target Database:** `eqalpha/keydb:x86_64_v6.3.4` (`KeyDB server v=6.3.4`)
- **Command Tested:** Multi-target `/scrape?target=redis://keydb-dc1-primary:6379` and `/scrape?target=redis://keydb-dc2-cross:6379` with `--redis.addr="" --include-system-metrics`.

---

## 1. Native Metrics Verified Present on KeyDB v6.3.4

| Category | Verified Native Exporter Metric | Observed Sample (Primary / Replica) |
| :--- | :--- | :--- |
| **Availability & Role** | `redis_up`, `redis_instance_info` | `redis_up 1`, `redis_instance_info{redis_version="6.3.4",role="master"\|"slave",maxmemory_policy="volatile-lru"} 1` |
| **Memory** | `redis_memory_used_bytes`, `redis_memory_max_bytes`, `redis_evicted_keys_total` | `1.9097768e+07` / `6.7108864e+07` (`64 MiB` cap), `0` evictions |
| **Workload & Clients** | `redis_commands_processed_total`, `redis_connected_clients`, `redis_uptime_in_seconds` | `4363` (primary), `2637` (replica), `1`–`2` clients |
| **Primary Replication** | `redis_connected_slaves`, `redis_master_repl_offset`, `redis_connected_slave_lag_seconds`, `redis_connected_slave_offset_bytes` | `2` slaves, `offset 4699`, `lag 0` |
| **Replica Replication** | `redis_master_link_up`, `redis_master_last_io_seconds_ago`, `redis_slave_repl_offset`, `redis_master_sync_in_progress`, `redis_slave_info` | `link_up 1`, `last_io_seconds_ago 3`, `slave_repl_offset 4699`, `read_only="1"` |
| **Persistence** | `redis_aof_enabled`, `redis_aof_last_write_status`, `redis_aof_current_size_bytes`, `redis_rdb_last_bgsave_status`, `redis_rdb_last_save_timestamp_seconds`, `redis_rdb_last_cow_size_bytes` | `aof_enabled 1`, `aof_last_write_status 1`, `rdb_last_bgsave_status 1` |

## 2. Important Compatibility Nuance Discovered
1. **Chained Replica `redis_master_repl_offset`:** Because `keydb-dc2-cross` acts as an intermediate chained master for `keydb-dc2-local`, KeyDB's `INFO replication` outputs `master_repl_offset` on `keydb-dc2-cross` as well (`4699`). Therefore, PromQL lag queries **must** isolate the true active writer via `redis_master_repl_offset and on(instance) redis_instance_info{role="master"}` rather than taking a bare `max(redis_master_repl_offset)`.
2. **Unsupported KeyDB-specific internals:** `redis_exporter` uses standard Redis `INFO` parsing and does **not** expose KeyDB-specific multi-thread breakdown metrics (e.g., per-worker-thread CPU/queue metrics).
3. **HAProxy Native Metrics (`:8404/metrics`):** Confirmed `haproxy_backend_active_servers{proxy="be_keydb_writers"}` (`1`) and `haproxy_server_status{proxy="be_keydb_writers",server=...,state="UP"|"DOWN"}`.

## 3. Derived Metrics (Computed in PromQL / Grafana / Alerts)
- **Memory Utilization Ratio:** `redis_memory_used_bytes / redis_memory_max_bytes`
- **Replication Byte-Offset Lag:** `scalar(max(redis_master_repl_offset and on(instance) redis_instance_info{role="master"})) - redis_slave_repl_offset`
- **Commands/sec Throughput:** `rate(redis_commands_processed_total[30s])`
- **Active Primary Count:** `count(redis_instance_info{role="master"} == 1) or vector(0)`
- **Healthy Replica Link Count:** `sum(redis_master_link_up == 1) or vector(0)`
