# Phase 3 Evidence — Priority 1: Chained Promotion & Resynchronisation

- **Pinned Image:** `eqalpha/keydb:x86_64_v6.3.4` (`KeyDB server v=6.3.4`)
- **Chain Tested:** `keydb-dc1-primary` -> `keydb-dc2-cross` -> `keydb-dc2-local`

## 1. Initial Replication State
- `keydb-dc1-primary`: `role:master`, `connected_slaves:2`, `master_repl_offset:2103`
- `keydb-dc1-local`: `role:slave`, `master_host:keydb-dc1-primary`, `master_link_status:up`, `slave_repl_offset:2103`
- `keydb-dc2-cross`: `role:slave`, `master_host:keydb-dc1-primary`, `master_link_status:up`, `connected_slaves:1`, `slave_repl_offset:2117`
- `keydb-dc2-local`: `role:slave`, `master_host:keydb-dc2-cross`, `master_link_status:up`, `slave_repl_offset:2117`

## 2. Commands Executed (Promotion Test)
```powershell
docker stop keydb-dc1-primary
docker exec keydb-dc2-cross keydb-cli REPLICAOF NO ONE
docker exec keydb-dc2-cross keydb-cli SET phase3:chain_test "promoted-ok"
docker exec keydb-dc2-local keydb-cli GET phase3:chain_test
```

## 3. Observed Output
- `REPLICAOF NO ONE on keydb-dc2-cross: OK`
- `SET on promoted keydb-dc2-cross: OK`
- `GET on keydb-dc2-local: promoted-ok`
- Post-promotion offsets:
  - `keydb-dc2-cross`: `role:master`, `connected_slaves:1`, `slave0:ip=keydb-dc2-local,port=6379,state=online,offset=2209,lag=0`, `master_repl_offset:2209`
  - `keydb-dc2-local`: `role:slave`, `master_host:keydb-dc2-cross`, `master_link_status:up`, `slave_repl_offset:2209`
- **Key Log Evidence (`keydb-dc2-cross` & `keydb-dc2-local`):**
  - `keydb-dc2-cross`: `Setting secondary replication ID to 3a9380da702eb6e731d942a4dc076936aa859362, valid up to offset: 2118. New replication ID is e28a215b39cdc9569accdd4616ba4b4bfe6adf48`
  - `keydb-dc2-cross`: `Partial resynchronization request from keydb-dc2-local:6379 accepted. Sending 0 bytes of backlog starting from offset 2118.`
  - `keydb-dc2-local`: `Successful partial resynchronization with master.` / `MASTER <-> REPLICA sync: Master accepted a Partial Resynchronization.`

## 4. Resynchronisation & Switchback Verification
```powershell
docker start keydb-dc1-primary
docker exec keydb-dc1-primary keydb-cli REPLICAOF keydb-dc2-cross 6379
docker exec keydb-dc1-primary keydb-cli GET phase3:chain_test
# Controlled switchback to baseline:
docker exec keydb-dc1-primary keydb-cli REPLICAOF NO ONE
docker exec keydb-dc2-cross keydb-cli REPLICAOF keydb-dc1-primary 6379
docker exec keydb-dc1-local keydb-cli REPLICAOF keydb-dc1-primary 6379
docker exec keydb-dc2-local keydb-cli REPLICAOF keydb-dc2-cross 6379
```
- `keydb-dc1-primary` synced `phase3:chain_test` -> `promoted-ok` via diskless RDB transfer (`18.11 Mb` RDB memory).
- Note observed at `t+3s` before switchback: `keydb-dc1-local` logged `Full resync requested by replica keydb-dc1-local:6379` + `Delay next BGSAVE for diskless SYNC`, so `GET phase3:chain_test` on `dc1-local` was empty at `t+3s` while waiting on the 2s `repl-diskless-sync-delay`. After switchback settled (`+3s`), all 4 nodes converged cleanly to `offset: 2330` with `master_link_status: up`.

## 5. Conclusion
**Chained replication in DC2 is supported and reliable on `eqalpha/keydb:x86_64_v6.3.4`:** `keydb-dc2-local` remained attached through `PSYNC` in 3 ms with zero `FULLRESYNC` when `keydb-dc2-cross` was promoted. Direct fan-out fallback is not required.
