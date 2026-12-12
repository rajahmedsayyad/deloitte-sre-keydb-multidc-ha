# Phase 3 Evidence — Priority 3: Controlled Failure Tests (Tests 1–5)

All 5 tests were executed sequentially, one at a time, with full topology restoration and consistency verification between tests.

---

## Test 1: DC1 Local Replica Failure (`keydb-dc1-local`)
- **Reproduce Command:** `docker stop keydb-dc1-local`
- **Observed Impact on Reads/Writes (via HAProxy `127.0.0.1:16379`):** `SET p3:t1 dc1-local-down` -> `+OK`; `GET p3:t1` -> `dc1-local-down` (zero client interruption).
- **HAProxy Status:** `dc1-primary=UP(L7OK)`, `dc1-local=DOWN(* L7RSP)`, `dc2-cross=DOWN(* L7TOUT)`, `dc2-local=DOWN(L7TOUT)`
- **Witness `/status` (`HTTP 200`, took `4.25s` due to Docker DNS lookup):** `keydb-dc1-primary` `reachable: true (master)`; `keydb-dc1-local` `reachable: false ([Errno -2] Name does not resolve)`; `keydb-dc2-cross` `reachable: true (slave, up)`.
- **KeyDB Replication & Logs:** `keydb-dc1-primary` logged `Connection with replica keydb-dc1-local:6379 lost`, `connected_slaves:1` (`dc2-cross` only, `offset: 264`).
- **Recovery & Consistency:** `docker start keydb-dc1-local` -> after 5s, `GET p3:t1` on `keydb-dc1-local` returned `dc1-local-down`; `dc1-primary` & `dc1-local` converged at `offset: 315`, `master_link_status: up`.

---

## Test 2: DC2 Local Replica Failure (`keydb-dc2-local`)
- **Reproduce Command:** `docker stop keydb-dc2-local`
- **Observed Impact on Reads/Writes (via HAProxy):** `SET p3:t2 dc2-local-down` -> `+OK`; `GET p3:t2` -> `dc2-local-down` (uninterrupted).
- **HAProxy Status:** `dc1-primary=UP(L7OK)`, `dc2-local=DOWN(* L7TOUT)`.
- **Witness `/status` (`HTTP 200`, `0.31s`):** `dc1-primary`, `dc1-local`, `dc2-cross` all `reachable: true`.
- **KeyDB Replication & Logs:** `keydb-dc2-cross` logged `Connection with replica keydb-dc2-local:6379 lost`, `connected_slaves:0`, while remaining synced with `dc1-primary` at `offset: 374`.
- **Recovery & Consistency:** `docker start keydb-dc2-local` -> `GET p3:t2` on `keydb-dc2-local` returned `dc2-local-down`; `dc2-cross` & `dc2-local` converged at `offset: 388`, `master_link_status: up`.

---

## Test 3: DC2 Cross-DC Replica Failure (`keydb-dc2-cross`)
- **Reproduce Command:** `docker stop keydb-dc2-cross`
- **Observed Impact on Reads/Writes (via HAProxy):** `SET p3:t3 dc2-cross-down` -> `+OK`; `GET p3:t3` -> `dc2-cross-down` (DC1 uninterrupted).
- **HAProxy Status:** `dc1-primary=UP(L7OK)`, `dc2-cross=DOWN(* L7TOUT)`, `dc2-local=DOWN(* L7TOUT)`.
- **Witness `/status` (`HTTP 200`):** `keydb-dc2-cross` `reachable: false ([Errno -2] Name does not resolve)`; `dc1-primary` & `dc1-local` `reachable: true`.
- **KeyDB Replication & Logs:** Because `keydb-dc2-local` is chained to `dc2-cross`, `dc2-local` logged `Connection with master lost` / `Error condition on socket for SYNC: Connection refused` and reported `master_link_status: down` (`offset: 472` vs DC1 `531`).
- **Recovery & Consistency:** `docker start keydb-dc2-cross` -> after 6s, `GET p3:t3` returned `dc2-cross-down` on **all 4 nodes**.

---

## Test 4: DC1 Primary Failure (`keydb-dc1-primary`) — Safe Gated Intra-DC Failover
- **Reproduce Command:** `docker stop keydb-dc1-primary`
- **Observed Unpromoted Impact (Safety Rule Verified):**
  - HAProxy did **not** auto-promote any replica: `dc1-primary=UP 1/2(* L4TOUT)` -> `DOWN`, and client write via HAProxy raised `TimeoutError('timed out')`.
  - Witness `/status` reported `keydb-dc1-primary` `reachable: false`, `dc1-local` & `dc2-cross` `master_link_status: down`, `offset: 582` (`epoch: 1`).
- **Gated Manual Promotion Commands:**
  1. `POST /fence` `{"node":"keydb-dc1-primary"}` -> `HTTP 200` (`epoch: 2`)
  2. `POST /authorize-promotion` `{"old_writer":"keydb-dc1-primary","new_writer":"keydb-dc1-local","fenced_confirmed":true}` -> `HTTP 200` (`authorized: true`, `epoch: 3`)
  3. `docker exec keydb-dc1-local keydb-cli REPLICAOF NO ONE` -> `OK`
  4. `docker exec keydb-dc2-cross keydb-cli REPLICAOF keydb-dc1-local 6379` -> `OK`
- **Post-Promotion Behavior:** HAProxy shifted `dc1-local=UP(L7OK)`; `SET p3:t4 dc1-local-promoted` -> `+OK`; `GET p3:t4` -> `dc1-local-promoted`; `dc2-cross` & `dc2-local` converged at `offset: 668`.
- **Recovery (Zero-Auto-Write Rule) & Switchback:**
  - Started `keydb-dc1-primary` and immediately ran `REPLICAOF keydb-dc1-local 6379` -> synced `p3:t4 => dc1-local-promoted`.
  - Controlled switchback restored `dc1-primary` as master, `dc1-local` & `dc2-cross` as replicas, reset Witness state; all 4 nodes converged at `offset: 770, lag: 0`.

---

## Test 5: Inter-DC Connectivity Failure (WAN Disconnect)
- **Reproduce Command:** `docker network disconnect deloitte_wan_net keydb-dc2-cross`
- **Observed Impact at `t+6s`:**
  - HAProxy writes/reads on DC1 continued unaffected (`SET p3:t5 wan-partition-dc1-ok` -> `+OK`, `GET p3:t5` -> `wan-partition-dc1-ok`).
  - Rogue write on `keydb-dc2-cross` rejected: `READONLY You can't write against a read only replica.`
  - Replication stalled across partition: `dc1-primary` & `dc1-local` advanced to `offset: 905`, while `dc2-cross` & `dc2-local` remained at `offset: 840` (`master_last_io_seconds_ago: 9`, `lag: 7`, `GET p3:t5` on `dc2-cross` returned `''`).
  - Witness `/status` still saw `keydb-dc1-primary` `reachable: true (master)`, and `/authorize-promotion` refused with `HTTP 409`.
- **Important Network Isolation Finding (Unresolved Item for Phase 4/5):**
  - Because `keydb-dc1-primary` and `keydb-dc2-cross` both sit on `deloitte_witness_net` (so `dc3-witness` and `haproxy-router` can reach them), disconnecting `deloitte_wan_net` stalled the active socket for `repl-timeout` (`30s`), **but** if KeyDB fully reconnects after `30s`, Docker DNS can resolve `keydb-dc1-primary` via `deloitte_witness_net`! To make `wan_net` a 100% hard partition in Phase 4/5, `dc3-witness` & `haproxy-router` should sit on separate DC1/DC2 witness subnets rather than sharing one common `witness_net` bridge between DC1 and DC2 KeyDB containers.
  - Also observed: during the first `9s` of WAN stall, `master_link_status` still reported `up` while `master_last_io_seconds_ago` climbed to `9` — confirming Phase 4 must alert on **both** `master_link_up == 0` AND `master_last_io_seconds_ago > 5` / offset lag!
- **Recovery & Consistency:** `docker network connect deloitte_wan_net keydb-dc2-cross` -> converged within `5s`; `GET p3:t5` returned `wan-partition-dc1-ok` on **all 4 nodes**, all matching at `offset: 933`.
