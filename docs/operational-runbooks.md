# KeyDB Multi-DC Operational Runbooks (SOPs 1–10)

> **Usage Note:** Commands shown target the verified local PoC (`python scripts/*.py`, `docker`, `docker-compose`) with explicit notes where production AWS/enterprise operations replace single-host container commands.

---

## Runbook 1: Individual KeyDB Node Failure

### 1A. Replica Node Failure (`keydb-dc1-local`, `keydb-dc2-cross`, or `keydb-dc2-local`)
- **Detection:** Prometheus `KeyDBNodeUnavailable` (`redis_up == 0`); `health_check.py` exits `2` (`UNREACHABLE`).
- **Diagnosis:** `python scripts/health_check.py`, `python scripts/replication_status.py`, `docker logs --tail 50 <node>`.
- **Safety Checks:** Confirm active writer (`keydb-dc1-primary`) is `UP` and HAProxy serves writes (`haproxy_backend_active_servers == 1`). No failover needed.
- **Execution Steps:**
  1. Restart/replace failed node (`docker start <node>` or recreate container without deleting volume).
  2. If upstream chain broke (e.g., `dc2-cross` restart), verify `dc2-local` automatically reconnects or run `python scripts/resync_restored.py --node <node> --upstream <upstream> --execute`.
- **Verification:** `python scripts/replication_status.py` (`LAG_BYTES=0`, `LINK=up`) and `python scripts/validate_post_failover.py --write-test`.
- **Rollback:** If corrupted AOF/RDB prevents boot, isolate node, clean corrupted local file only after confirming primary healthy, and resync from healthy upstream.
- **Escalation:** Page Storage/Infra SRE if container/host fails repeatedly (>2 restarts in 10 min) or EBS/disk I/O errors appear in `dmesg`.

### 1B. Individual Primary Node Failure (`keydb-dc1-primary`, Intra-DC Failover)
- **Detection:** `KeyDBNodeUnavailable` (`dc1-primary`), `KeyDBNoActivePrimary`, HAProxy `be_keydb_writers` `0` UP.
- **Diagnosis:** `python scripts/health_check.py`, `curl -s http://127.0.0.1:18080/status`, `docker logs --tail 50 keydb-dc1-primary`.
- **Safety Checks:** Confirm `keydb-dc1-local` is reachable as `role:slave`, `keydb-dc1-primary` is genuinely unreachable/fenced (never promote if primary is still accepting writes!).
- **Execution Steps:**
  1. Physically fence/stop `keydb-dc1-primary` (`docker stop keydb-dc1-primary`; in prod: revoke SG/VIP/NLB target).
  2. Dry-run first: `python scripts/safe_failover.py --candidate keydb-dc1-local --old-writer keydb-dc1-primary`.
  3. Execute gated promotion & repoint `dc2-cross`: `python scripts/safe_failover.py --candidate keydb-dc1-local --old-writer keydb-dc1-primary --repoint keydb-dc2-cross --execute --confirm-fencing`.
- **Verification:** `python scripts/validate_post_failover.py --expected-writer keydb-dc1-local --expected-down keydb-dc1-primary --write-test`.
- **Rollback:** If promotion fails before `REPLICAOF NO ONE`, restart `dc1-primary` only after verifying no split-brain.
- **Escalation:** Escalate to Lead SRE if `dc1-local` is also down or Witness is unreachable (`HTTP != 200`).

---

## Runbook 2: Multiple Node Failures
- **Detection:** Multiple `KeyDBNodeUnavailable` alerts; `health_check.py` reports >1 `UNREACHABLE` node.
- **Diagnosis:** Identify whether failure is **non-writer replicas only** (e.g., `dc1-local` + `dc2-local`) or **primary + replica** (cross-rack/DC incident).
- **Safety Checks:** Check if active writer still holds `role:master` and HAProxy `dc1-primary` is `UP`. Do **not** trigger DC failover if DC1 primary is healthy.
- **Execution Steps:**
  1. If active primary is healthy: keep serving on DC1, validate surviving nodes (`python scripts/validate_post_failover.py --expected-down <down_nodes> --write-test`), and restore failed replicas (`docker start <nodes>`).
  2. If DC1 primary AND `dc1-local` are both down: escalate immediately to **Runbook 3 (Complete DC1 Outage)**.
- **Verification:** `health_check.py` (`exit 0`), `replication_status.py` (`LAG_BYTES=0`), `validate_post_failover.py --write-test`.
- **Rollback:** Undo any manual config changes; re-attach replicas via `resync_restored.py`.
- **Escalation:** Immediate P1 bridge if both copies of any shard in DC1 are simultaneously offline.

---

## Runbook 3: Complete DC1 Outage (Failover to DC2)
- **Detection:** All DC1 nodes `KeyDBNodeUnavailable`, `KeyDBNoActivePrimary`, `KeyDBReplicaDisconnected` on `dc2-cross`, Witness `/status` shows DC1 unreachable from DC3.
- **Diagnosis:** `python scripts/health_check.py`, `python scripts/replication_status.py`, `curl -s http://127.0.0.1:18080/status`.
- **Safety Checks:**
  1. Confirm **both** DC2 and DC3 Witness see DC1 unreachable (2-of-3 quorum).
  2. **Mandatory Physical Fencing:** Ensure DC1 cannot accept client writes (PoC: `docker stop keydb-dc1-primary keydb-dc1-local`; Prod: revoke Route 53 DC1 record, deregister NLB targets, revoke SG ingress).
  3. Confirm `keydb-dc2-cross` is reachable and `role:slave`.
- **Execution Steps:**
  1. Dry-run: `python scripts/safe_failover.py --candidate keydb-dc2-cross --old-writer keydb-dc1-primary`
  2. Execute (add `--allow-previously-fenced` only if `dc2-cross` was fenced in an earlier switchback):
     `python scripts/safe_failover.py --candidate keydb-dc2-cross --old-writer keydb-dc1-primary --execute --confirm-fencing`
  3. Allow `~4–6s` for HAProxy `tcp-check` + DNS resolution to mark `dc2-cross` `UP`.
- **Verification:** `python scripts/validate_post_failover.py --expected-writer keydb-dc2-cross --expected-down keydb-dc1-primary keydb-dc1-local --write-test` must return `SURVIVING_DC=PASS` (`HAProxy UP Writers: ['dc2-cross']`).
- **Rollback:** Do **not** blindly revert to DC1; once DC2 accepts writes, DC1 must recover via **Runbook 8** and **Runbook 9**.
- **Escalation:** Page Incident Commander + Network/Cloud On-Call if `dc2-cross` fails promotion or Witness is unreachable.

---

## Runbook 4: Complete DC2 Outage
- **Detection:** `KeyDBNodeUnavailable` on `dc2-cross` & `dc2-local`; `KeyDBInterDCConnectivityFailure`; `dc1-primary` shows `connected_slaves: 1` (`dc1-local` only).
- **Diagnosis:** `python scripts/health_check.py`, `python scripts/replication_status.py`.
- **Safety Checks:** Confirm DC1 primary + `dc1-local` are healthy and serving writes via HAProxy (`validate_post_failover.py --expected-down keydb-dc2-cross keydb-dc2-local --write-test`). Do **not** fail over.
- **Execution Steps:**
  1. Verify DC1 remains uninterrupted; monitor DC1 disk (`appendonly.aof`) and `repl-backlog` while DR is offline.
  2. Restore DC2 infrastructure (`docker start keydb-dc2-cross keydb-dc2-local`).
  3. Confirm `dc2-cross` reconnects to `dc1-primary` and `dc2-local` reconnects to `dc2-cross` (use `resync_restored.py` if upstream drifted).
- **Verification:** `replication_status.py` (`LAG_BYTES=0`), `validate_post_failover.py --write-test` (`OVERALL=PASS`), alerts cleared.
- **Rollback:** N/A (no writer change occurred).
- **Escalation:** Escalate to WAN/DR Region team if DC2 outage exceeds `repl-backlog` window (~6.8 min at prod write rates), as recovery will require `FULLRESYNC`.

---

## Runbook 5: WAN Partition & Split-Brain Prevention
- **Detection:** `KeyDBInterDCConnectivityFailure` + `KeyDBReplicationIOStall` (`>10s`) + `KeyDBReplicaDisconnected` (`dc2-cross`), while Witness `/status` **still probes `keydb-dc1-primary` as `reachable: true, role: master`**.
- **Diagnosis:** `python scripts/health_check.py`, `curl -s http://127.0.0.1:18080/status`, check WAN/TGW link health.
- **Safety Checks:** **DO NOT PROMOTE DC2.** DC1 + DC3 Witness hold 2-of-3 quorum; promoting DC2 would create split-brain.
- **Execution Steps:**
  1. Verify `dc2-cross` & `dc2-local` remain `slave_read_only:1` (rejecting writes with `READONLY`).
  2. Keep application traffic on DC1 via HAProxy / Route 53.
  3. Restore WAN connectivity (`docker network connect deloitte_wan_net keydb-dc2-cross`; in prod: repair TGW peering / fiber).
- **Verification:** Wait for `PSYNC` / `FULLRESYNC` catch-up -> `replication_status.py` (`LAG_BYTES=0`, `LINK=up`) -> `validate_post_failover.py --write-test` -> alerts cleared.
- **Rollback:** If DC2 was accidentally promoted manually, immediately fence DC2 (`docker stop` / `REPLICAOF`), audit divergent keys via backup diff, and force `resync_restored.py` against DC1.
- **Escalation:** Escalate to Network Engineering if WAN cut persists > `repl-backlog` retention.

---

## Runbook 6: Replication Lag & Disconnected Replicas
- **Detection:** `KeyDBReplicationIOStall` (`master_last_io_seconds_ago > 10`), `KeyDBReplicationLagHigh` (`>64 KiB` PoC / >threshold prod or `slave_lag_seconds > 5`), or `KeyDBReplicaDisconnected`.
- **Diagnosis:** `python scripts/replication_status.py`, inspect `INFO replication` (`master_repl_offset`, `slave_repl_offset`, `master_last_io_seconds_ago`), check Grafana lag panels and container/NIC stats (`docker stats --no-stream`).
- **Safety Checks:** Do not restart healthy primary during transient lag spike (restarting forces `FULLRESYNC` on replicas).
- **Execution Steps:**
  1. Identify whether bottleneck is **WAN** (only `dc2-cross` & `dc2-local` lagging), **chained hop** (only `dc2-local` lagging), or **replica CPU/disk saturation** (`AOF` rewrite / `BGSAVE`).
  2. Unblock network/paused client (`CLIENT UNPAUSE`, clear QoS congestion, pause heavy `BGSAVE` on lagging replica).
  3. If `master_link_status:down` persists after network recovery, run `resync_restored.py` on affected replica.
- **Verification:** `replication_status.py` shows `IO_AGO <= 5`, `LAG_BYTES = 0`, and alerts clear.
- **Rollback:** If replica cannot keep up with write rate, temporarily shed read traffic from replica or scale instance network/CPU.
- **Escalation:** Escalate if lag approaches `repl-backlog-size` (`16 MB` PoC / `4 GB` prod), risking `FULLRESYNC` storm.

---

## Runbook 7: Memory Exhaustion & OOM
- **Detection:** `KeyDBMemoryThresholdExceeded` (`>80%`), `KeyDBMemoryCritical` (`>92%`), rising `redis_evicted_keys_total`, or clients receiving `-OOM command not allowed when used memory > 'maxmemory'`.
- **Diagnosis:** `docker exec <node> keydb-cli INFO memory`, `docker exec <node> keydb-cli --bigkeys`, `docker stats --no-stream`.
- **Safety Checks:** Check `mem_fragmentation_ratio` and CoW fork headroom before running `BGSAVE` or `BGREWRITEAOF` (a `fork()` under >80% RAM can trigger Linux OOM-Killer).
- **Execution Steps:**
  1. Identify runaway key prefix (`SCAN` / `--bigkeys`) or missing TTLs.
  2. Apply safe mitigation: expire/delete confirmed rogue keys (`UNLINK` non-blocking rather than `DEL` for huge keys!), or temporarily raise `maxmemory` only if host RAM headroom is verified safe.
  3. If `volatile-lru` is required for cache workloads instead of `noeviction`, confirm with app owner before changing `maxmemory-policy`.
- **Verification:** `INFO memory` returns `<80%` `maxmemory`, `KeyDBMemoryCritical` clears, `validate_post_failover.py --write-test` passes.
- **Rollback:** Restore original `maxmemory` / `maxmemory-policy` once rogue keys are purged.
- **Escalation:** Page Application Team for runaway key growth / missing TTLs, or Infra Team for horizontal sharding expansion (>5 shards).

---

## Runbook 8: Node Restoration & Resynchronisation
- **Detection:** Previously stopped/failed primary or replica node recovers after outage.
- **Diagnosis:** `python scripts/health_check.py`, inspect restored node role (`INFO replication`). **Never allow a restored old primary to stay `role:master` or rejoin HAProxy write pool.**
- **Safety Checks:** Confirm Witness `authoritative_writer` matches the currently active writer before attaching restored node.
- **Execution Steps:**
  1. Verify restored node is isolated from client writes while starting.
  2. Dry-run: `python scripts/resync_restored.py --node <restored_node> --upstream <authoritative_writer>`
  3. Execute: `python scripts/resync_restored.py --node <restored_node> --upstream <authoritative_writer> --execute`
  4. If restoring downstream replicas (`dc1-local` or `dc2-local`), run `resync_restored.py` with `--allow-chained` if chained.
- **Verification:** `resync_restored.py` reports `role=slave`, `master_link_status=up`, `sync_mode=PARTIAL (PSYNC)` or `FULL`; `replication_status.py` shows `LAG_BYTES=0`.
- **Rollback:** If resync stalls or fails checksum, fence/stop the restored node again (`docker stop`) without touching active writer.
- **Escalation:** Escalate if `FULLRESYNC` repeatedly loops (`repl-timeout` too low for dataset size over WAN).

---

## Runbook 9: Controlled Failback / Switchback (DC2 -> DC1)
- **Detection:** Planned maintenance window after DC1 has been fully restored and resynchronised via Runbook 8.
- **Diagnosis:** `python scripts/health_check.py`, `python scripts/replication_status.py`.
- **Safety Checks (Mandatory Gates):**
  1. Confirm **all 4 nodes** are `UP` and **`LAG_BYTES == 0`** (`dc1-primary` offset == `dc2-cross` offset). **Abort if lag > 0.**
  2. Confirm physical fencing plan for current DC2 writer (`keydb-dc2-cross`).
- **Execution Steps:**
  1. Briefly pause writes on DC2 writer to drain final in-flight bytes: `docker exec keydb-dc2-cross keydb-cli CLIENT PAUSE 3000 WRITE`.
  2. Re-verify `replication_status.py` shows `LAG_BYTES == 0`.
  3. Physically fence DC2 writer: `docker stop keydb-dc2-cross` (Prod: revoke NLB target/SG/Route 53).
  4. Promote DC1 primary via Witness gate:
     `python scripts/safe_failover.py --candidate keydb-dc1-primary --old-writer keydb-dc2-cross --allow-previously-fenced --repoint keydb-dc1-local --execute --confirm-fencing`
  5. Restart DC2 node (`docker start keydb-dc2-cross`) and immediately attach as replica:
     `python scripts/resync_restored.py --node keydb-dc2-cross --upstream keydb-dc1-primary --execute`
- **Verification:** `python scripts/validate_post_failover.py --write-test` returns `[OVERALL=PASS | SURVIVING_DC=PASS]`, `HAProxy UP Writers: ['dc1-primary']`, alerts cleared.
- **Rollback:** If DC1 fails during cutover before `REPLICAOF NO ONE`, un-fence and resume DC2 writer; if after promotion, treat as DC1 primary failure (**Runbook 1B/3**).
- **Escalation:** Page Incident Commander if Witness rejects authorization or HAProxy fails to converge within 15s.

---

## Runbook 10: Backup Restoration & Disaster Recovery
- **Detection:** Logical data corruption (`FLUSHALL`, bad application deployment), dual-DC total loss, or periodic DR drill.
- **Diagnosis:** Identify latest verified clean `dump.rdb` + SHA-256 manifest prior to corruption timestamp (`backups/` locally; `s3://prod-keydb-backups-*` in prod).
- **Safety Checks:** Never overwrite live cluster volumes before verifying the backup in an isolated container/subnet (`--network none`).
- **Execution Steps:**
  1. Verify RDB integrity: `docker run --rm --network none -v <backup_dir>:/backup:ro eqalpha/keydb:x86_64_v6.3.4 keydb-check-rdb /backup/dump.rdb`.
  2. Perform isolated test restore (`--appendonly no`) and verify `DBSIZE` + critical sample keys.
  3. For live DR cutover: drain/stop client traffic at HAProxy -> stop target KeyDB primary & clear stale `appendonly.aof` (or regenerate AOF after load so stale AOF doesn't overwrite restored `dump.rdb`) -> place verified `dump.rdb` in `/data/dump.rdb` -> start primary -> verify `DBSIZE` -> re-attach all replicas via `resync_restored.py` -> re-enable AOF (`BGREWRITEAOF`) and HAProxy traffic.
- **Verification:** `python scripts/validate_post_failover.py --write-test` passes across all nodes; `DBSIZE` & application smoke checks match expected state.
- **Rollback:** Keep pre-restore snapshot of `/data` before overwriting so previous state can be recovered if wrong backup timestamp was selected.
- **Escalation:** Escalate to Database Architect & Application Owner to validate business-level consistency before reopening public traffic.
