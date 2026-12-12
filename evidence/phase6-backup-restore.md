# Phase 6 Evidence — Practical Local RDB Backup & Isolated Restore Validation

**Classification:** **PASS** *(Local PoC Simulation — Live Volumes Untouched)*  
**Timestamp:** `2026-12-13T02:01:47+05:30`

---

## 1. Pre-Backup Live Persistence Inspection
- **Config on `keydb-dc1-primary`:**
  - `save`: `900 1 300 10 60 10000`
  - `appendonly`: `yes` (`appendfsync everysec`, `aof-use-rdb-preamble yes`)
  - `INFO persistence`: `rdb_bgsave_in_progress:0`, `rdb_last_bgsave_status:ok`, `rdb_last_save_time:1797107418`, `aof_enabled:1`, `aof_last_write_status:ok`, `aof_current_size:8190533`
  - Live `DBSIZE`: `53`
- **Live Docker Volumes Preserved:** `deloitte-keydb-ha_dc1_primary_data`, `dc1_local_data`, `dc2_cross_data`, `dc2_local_data`, `witness_data`, `prometheus_data`, `grafana_data`.

---

## 2. Backup Execution & Integrity Verification
```powershell
docker exec keydb-dc1-primary keydb-cli BGSAVE
docker cp "keydb-dc1-primary:/data/dump.rdb" ".\backups\rdb-20261213-020147\dump.rdb"
docker run --rm --network none -v "${PWD}\backups\rdb-20261213-020147:/backup:ro" eqalpha/keydb:x86_64_v6.3.4 keydb-check-rdb /backup/dump.rdb
```
- **Observed Output:**
  - `BGSAVE => Background saving started` -> completed with `rdb_last_save_time=1797107507 status=ok`.
  - **Backup Artifact:** `backups\rdb-20261213-020147\dump.rdb`
  - **Size:** `2582 bytes`
  - **SHA-256:** `61dfc70c505b50608d001264ce971301e00aa8a71e092f23d2589f8cbee92738`
  - **`keydb-check-rdb` (`RDB_CHECK_EXIT=0`):**
    - `AUX FIELD redis-ver = '6.3.4'`, `AUX FIELD repl-offset = '8198575'`
    - `Checksum OK`
    - `\o/ RDB looks OK! \o/`
    - `[info] 53 keys read` (`0 expires`, `0 already expired`)

---

## 3. Isolated Restore Verification (`--network none`)
```powershell
docker create --name keydb-restore-verify --network none --memory 128m eqalpha/keydb:x86_64_v6.3.4 keydb-server --port 6379 --dir /data --dbfilename dump.rdb --appendonly no --save ""
docker cp ".\backups\rdb-20261213-020147\dump.rdb" "keydb-restore-verify:/data/dump.rdb"
docker start keydb-restore-verify
```
- **Observed Comparisons (Live Primary vs. Isolated Restore Container):**
  - `PING`: `PONG`
  - `DBSIZE`: `live=53 | isolated_restore=53`
  - `baseline_test`: `live='phase5-ready' | restored='phase5-ready'`
  - `phase2:smoke`: `live='deloitte-ok' | restored='deloitte-ok'`
  - `p3:t1..p3:t5`: all 5 values matched identically (`dc1-local-down`, `dc2-local-down`, `dc2-cross-down`, `dc1-local-promoted`, `wan-partition-dc1-ok`)
  - `phase4:base:0`: `live='ok-0' | restored='ok-0'`
  - `phase4:wan_cut:24` length: `live=3000 | restored=3000`
  - Logs: `Loading RDB produced by version 6.3.4`, `DB loaded from disk: 0.000 seconds`.
- **Cleanup:** Removed only `keydb-restore-verify` (`docker rm -f keydb-restore-verify`). All 7 live Docker volumes and backups remained untouched.

---

## 4. Limitations
- Verified on a small PoC dataset (`53` keys, `2,582`-byte RDB) rather than a `50 GB` shard RDB transfer/load duration.
- Point-in-time AOF replay (`appendonly.aof`) and automated S3 upload/cross-region restore were not executed locally (documented as proposed production design in `docs/backup-and-disaster-recovery.md`).
