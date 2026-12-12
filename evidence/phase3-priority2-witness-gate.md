# Phase 3 Evidence — Priority 2: Witness Safety Gate Validation

> **Scope Disclaimer:** `keydb-dc3-witness` runs in the local Docker Engine on the same Windows host. It validates the protocol/gating logic for pre-promotion fencing and does **not** represent independent production physical quorum or hardware STONITH fencing.

## Test 2A: Promotion Attempted Without Fencing (`fenced_confirmed: false`)
- **Command:** `POST http://127.0.0.1:18080/authorize-promotion` with `{"old_writer":"keydb-dc1-primary","new_writer":"keydb-dc2-cross","fenced_confirmed":false}`
- **Observed Response (`HTTP 409`):**
```json
{
  "authorized": false,
  "reason": "Pre-promotion fencing required before authorizing promotion.",
  "old_writer_probe": {
    "reachable": true,
    "role": "master",
    "master_link_status": ""
  },
  "state": {
    "epoch": 1,
    "authoritative_writer": "keydb-dc1-primary",
    "fenced_nodes": [],
    "last_updated": "2026-12-11T21:51:51Z"
  }
}
```

## Test 2B: `fenced_confirmed: true` + `/fence` Recorded, While Old Primary Still Reachable as `role:master`
- **Commands:**
  1. `POST http://127.0.0.1:18080/fence` with `{"node":"keydb-dc1-primary"}` -> `HTTP 200`, `epoch: 2`, `fenced_nodes: ["keydb-dc1-primary"]`
  2. `POST http://127.0.0.1:18080/authorize-promotion` with `{"old_writer":"keydb-dc1-primary","new_writer":"keydb-dc2-cross","fenced_confirmed":true}`
- **Observed Response (`HTTP 409`):**
```json
{
  "authorized": false,
  "reason": "keydb-dc1-primary is still reachable as role:master from DC3 Witness.",
  "old_writer_probe": {
    "reachable": true,
    "role": "master",
    "master_link_status": ""
  }
}
```

## Test 2C: Old Primary Stopped (Unreachable) After Fencing
- **Commands:**
  1. `docker stop keydb-dc1-primary`
  2. `POST http://127.0.0.1:18080/authorize-promotion` with `{"old_writer":"keydb-dc1-primary","new_writer":"keydb-dc2-cross","fenced_confirmed":true}`
- **Observed Response (`HTTP 200`):**
```json
{
  "authorized": true,
  "state": {
    "epoch": 3,
    "authoritative_writer": "keydb-dc2-cross",
    "fenced_nodes": ["keydb-dc1-primary"],
    "last_updated": "2026-12-11T21:51:45Z"
  }
}
```

## Baseline Restore
- Executed `docker start keydb-dc1-primary`, removed `/data/witness_state.json`, restarted `keydb-dc3-witness`.
- Verified `GET /status` returned `epoch: 1`, `authoritative_writer: keydb-dc1-primary`, `fenced_nodes: []`, and all 3 probed nodes `reachable: true`.
