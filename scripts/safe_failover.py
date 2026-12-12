"""Safe-by-default controlled failover orchestrator for the KeyDB PoC.

Safety rules enforced:
- Dry-run by default; requires `--execute`, `--confirm-fencing`, and explicit operator confirmation.
- Never promotes a replica solely because the primary appears unreachable from one check.
- Refuses promotion if the old writer is still reachable as `role:master`.
- Uses the existing DC3 Witness API (`/status`, `/fence`, `/authorize-promotion`) unchanged.
- Explicitly notes that Witness `/fence` only records a declaration and does NOT physically fence a node.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from typing import Any

from keydb_common import (
    HAPROXY_STATS_URL,
    KEYDB_NODES,
    WITNESS_URL,
    http_json,
    inspect_keydb_node,
    run_keydb_cli,
)


def check_haproxy_writers() -> dict[str, str]:
    try:
        with urllib.request.urlopen(HAPROXY_STATS_URL, timeout=3.0) as resp:
            lines = [l for l in resp.read().decode("utf-8").splitlines() if "be_keydb_writers" in l]
        return {cols[1]: f"{cols[17]} ({cols[36]})" for cols in (l.split(",") for l in lines) if len(cols) > 36}
    except Exception as exc:
        return {"error": str(exc)}


def run_preflight(
    candidate: str,
    old_writer_arg: str | None,
    allow_previously_fenced: bool,
) -> tuple[bool, dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    passed = True

    def add_check(name: str, ok: bool, detail: str) -> None:
        nonlocal passed
        checks.append({"check": name, "passed": ok, "detail": detail})
        if not ok:
            passed = False

    if candidate not in KEYDB_NODES:
        add_check("candidate_known", False, f"Unknown candidate '{candidate}'. Must be one of {KEYDB_NODES}.")
        return False, {"checks": checks}

    # 1. Witness health & status
    try:
        h_code, h_body = http_json(f"{WITNESS_URL}/health", timeout=5.0)
        s_code, s_body = http_json(f"{WITNESS_URL}/status", timeout=12.0)
        witness_ok = (h_code == 200 and s_code == 200)
        add_check("witness_reachable", witness_ok, f"/health={h_code}, /status={s_code}")
    except Exception as exc:
        add_check("witness_reachable", False, f"Witness unreachable: {exc}")
        return False, {"checks": checks}

    state = s_body.get("state", {})
    probes = s_body.get("probes_from_dc3", {})
    auth_writer = state.get("authoritative_writer")
    fenced_nodes = state.get("fenced_nodes", [])
    old_writer = old_writer_arg or auth_writer

    if not old_writer:
        add_check("old_writer_identified", False, "Could not determine old_writer from Witness or CLI.")
        return False, {"checks": checks, "witness_state": state}

    add_check(
        "old_writer_matches_witness",
        old_writer == auth_writer,
        f"old_writer={old_writer}, witness.authoritative_writer={auth_writer}",
    )
    add_check(
        "candidate_differs_from_old_writer",
        candidate != old_writer,
        f"candidate={candidate}, old_writer={old_writer}",
    )

    if candidate in fenced_nodes:
        add_check(
            "candidate_fence_history",
            allow_previously_fenced,
            (
                f"Candidate '{candidate}' is in witness fenced_nodes={fenced_nodes}. "
                "Use --allow-previously-fenced only for controlled switchback after verified resync."
            ),
        )
    else:
        add_check("candidate_fence_history", True, f"Candidate '{candidate}' not in fenced_nodes.")

    # 2. Candidate health & replica role
    cand_info = inspect_keydb_node(candidate)
    if not cand_info["reachable"]:
        add_check("candidate_reachable", False, f"{candidate} unreachable: {cand_info.get('error')}")
    else:
        add_check("candidate_reachable", True, f"{candidate} responded PONG")
        add_check(
            "candidate_is_replica",
            cand_info["role"] == "slave",
            f"role={cand_info['role']}, upstream={cand_info.get('master_host')}:{cand_info.get('master_port')}, link={cand_info.get('master_link_status')}, slave_repl_offset={cand_info.get('slave_repl_offset')}",
        )
        # If old_writer is still reachable, refuse promotion unless this is NOT an active master (e.g., already demoted)
    # 3. Old writer fencing verification (local probe + Witness DC3 probe)
    old_local = inspect_keydb_node(old_writer)
    old_witness = probes.get(old_writer, {"reachable": False})
    old_acting_master_local = old_local["reachable"] and old_local.get("role") == "master"
    old_acting_master_witness = old_witness.get("reachable") and old_witness.get("role") == "master"

    if old_acting_master_local or old_acting_master_witness:
        add_check(
            "old_writer_not_master",
            False,
            (
                f"REFUSED: {old_writer} is STILL reachable as role:master "
                f"(local_master={old_acting_master_local}, witness_master={old_acting_master_witness}). "
                "Physically stop, isolate, or demote the old writer before promotion."
            ),
        )
    else:
        add_check(
            "old_writer_not_master",
            True,
            (
                f"{old_writer} cannot operate as master "
                f"(local_reachable={old_local['reachable']} role={old_local.get('role')}, "
                f"witness_probe={old_witness})."
            ),
        )

    # 4. Also verify no other rogue master already exists
    other_masters = []
    for n in KEYDB_NODES:
        if n == old_writer:
            continue
        st = inspect_keydb_node(n)
        if st["reachable"] and st.get("role") == "master":
            other_masters.append(n)
    add_check(
        "no_competing_master",
        len(other_masters) == 0,
        "No competing master detected." if not other_masters else f"Competing masters found: {other_masters}",
    )

    return passed, {
        "old_writer": old_writer,
        "new_writer": candidate,
        "witness_state": state,
        "candidate_info": cand_info,
        "old_writer_local": old_local,
        "old_writer_witness_probe": old_witness,
        "haproxy_before": check_haproxy_writers(),
        "checks": checks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe-by-default KeyDB failover orchestrator")
    parser.add_argument("--candidate", required=True, choices=KEYDB_NODES, help="Replica node to promote")
    parser.add_argument("--old-writer", default=None, choices=KEYDB_NODES, help="Old writer (defaults to Witness authoritative_writer)")
    parser.add_argument("--repoint", nargs="*", default=[], choices=KEYDB_NODES, help="Optional surviving replicas to repoint to promoted writer")
    parser.add_argument("--confirm-fencing", action="store_true", help="Operator confirms physical/routing fencing of old writer was completed")
    parser.add_argument("--allow-previously-fenced", action="store_true", help="Allow promoting a node present in witness fenced_nodes (for planned switchback)")
    parser.add_argument("--execute", action="store_true", help="Execute failover (without this flag, runs in safe --dry-run mode)")
    parser.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt after --execute")
    args = parser.parse_args()

    ok, ctx = run_preflight(args.candidate, args.old_writer, args.allow_previously_fenced)

    print("=== Safe Failover Preflight Report ===")
    print("Note: Local DC3 Witness /fence only records a state declaration; it does NOT physically fence a node.\n")
    for c in ctx["checks"]:
        tag = "PASS" if c["passed"] else "FAIL"
        print(f"  [{tag}] {c['check']}: {c['detail']}")

    if not ok:
        print("\n[REFUSED] Safety preflight failed. No state changes were performed.")
        sys.exit(2)

    old_writer = ctx["old_writer"]
    new_writer = ctx["new_writer"]

    if not args.execute:
        print("\n[DRY-RUN] Preflight passed. Planned state-changing steps (NOT executed):")
        print(f"  1. POST {WITNESS_URL}/fence {{\"node\": \"{old_writer}\"}}  (declaration only)")
        print(f"  2. POST {WITNESS_URL}/authorize-promotion {{\"old_writer\": \"{old_writer}\", \"new_writer\": \"{new_writer}\", \"fenced_confirmed\": true}}")
        print(f"  3. docker exec {new_writer} keydb-cli REPLICAOF NO ONE")
        for r in args.repoint:
            print(f"  4. docker exec {r} keydb-cli REPLICAOF {new_writer} 6379")
        sys.exit(0)

    if not args.confirm_fencing:
        print("\n[REFUSED] --execute requires --confirm-fencing (operator confirmation that physical/routing fencing is in place).")
        sys.exit(2)

    if not args.yes:
        expected_phrase = f"PROMOTE {new_writer}"
        entered = input(f"\nConfirm failover {old_writer} -> {new_writer}. Type '{expected_phrase}': ").strip()
        if entered != expected_phrase:
            print("[ABORTED] Confirmation phrase did not match. No changes made.")
            sys.exit(1)

    # Execute gated sequence
    f_code, f_body = http_json(f"{WITNESS_URL}/fence", method="POST", payload={"node": old_writer})
    print(f"\n[1/4] Witness /fence declaration (HTTP {f_code}): {json.dumps(f_body)}")
    if f_code != 200:
        print("[ABORTED] Witness /fence failed.")
        sys.exit(2)

    a_code, a_body = http_json(
        f"{WITNESS_URL}/authorize-promotion",
        method="POST",
        payload={"old_writer": old_writer, "new_writer": new_writer, "fenced_confirmed": True},
    )
    print(f"[2/4] Witness /authorize-promotion (HTTP {a_code}): {json.dumps(a_body)}")
    if a_code != 200 or not a_body.get("authorized"):
        print("[REFUSED] Witness rejected promotion authorization. No KeyDB promotion executed.")
        sys.exit(2)

    p_ok, p_out = run_keydb_cli(new_writer, "REPLICAOF", "NO", "ONE")
    print(f"[3/4] Promote {new_writer} (`REPLICAOF NO ONE`): ok={p_ok} output={p_out}")
    if not p_ok:
        print("[ERROR] Promotion command failed.")
        sys.exit(2)

    post = inspect_keydb_node(new_writer)
    print(f"      Post-promotion state: role={post.get('role')}, master_repl_offset={post.get('master_repl_offset')}")

    for r in args.repoint:
        if r == new_writer:
            continue
        r_ok, r_out = run_keydb_cli(r, "REPLICAOF", new_writer, "6379")
        print(f"[4/4] Repoint {r} -> {new_writer}:6379: ok={r_ok} output={r_out}")

    print("\nHAProxy backend state (allow ~2-4s for tcp-check convergence):", check_haproxy_writers())


if __name__ == "__main__":
    main()
