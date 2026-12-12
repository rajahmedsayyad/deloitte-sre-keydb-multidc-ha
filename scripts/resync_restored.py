"""Safe resynchronisation helper for restored KeyDB nodes.

- Requires explicit --node and --upstream.
- Validates both are reachable and that --upstream is the Witness authoritative writer (role:master).
- Dry-run by default; requires `--execute` and operator confirmation before running `REPLICAOF`.
- Never restores an old primary as a writable master.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time

from keydb_common import KEYDB_NODES, WITNESS_URL, http_json, inspect_keydb_node, run_keydb_cli


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely resynchronise a restored KeyDB node as a replica")
    parser.add_argument("--node", required=True, choices=KEYDB_NODES, help="Restored node to attach as replica")
    parser.add_argument("--upstream", required=True, choices=KEYDB_NODES, help="Authoritative upstream master node")
    parser.add_argument("--allow-chained", action="store_true", help="Allow attaching to a healthy chained slave (e.g. dc2-local -> dc2-cross)")
    parser.add_argument("--execute", action="store_true", help="Execute REPLICAOF (without this flag, runs in --dry-run mode)")
    parser.add_argument("--yes", action="store_true", help="Skip interactive prompt after --execute")
    args = parser.parse_args()

    if args.node == args.upstream:
        print("[REFUSED] --node and --upstream cannot be the same node.")
        sys.exit(2)

    # 1. Witness state check
    try:
        w_code, w_body = http_json(f"{WITNESS_URL}/status", timeout=12.0)
        if w_code != 200:
            print(f"[REFUSED] Witness /status returned HTTP {w_code}.")
            sys.exit(2)
    except Exception as exc:
        print(f"[REFUSED] Witness unreachable: {exc}")
        sys.exit(2)

    auth_writer = w_body.get("state", {}).get("authoritative_writer")
    node_info = inspect_keydb_node(args.node)
    up_info = inspect_keydb_node(args.upstream)

    print("=== Safe Resynchronisation Preflight ===")
    print(f"Witness authoritative_writer : {auth_writer} (epoch={w_body.get('state', {}).get('epoch')})")
    print(f"Target restored node ({args.node}) : reachable={node_info['reachable']}, role={node_info.get('role')}, upstream={node_info.get('master_host')}")
    print(f"Intended upstream ({args.upstream})   : reachable={up_info['reachable']}, role={up_info.get('role')}, link={up_info.get('master_link_status')}")

    if not node_info["reachable"]:
        print(f"[REFUSED] Restored node {args.node} is unreachable: {node_info.get('error')}")
        sys.exit(2)
    if not up_info["reachable"]:
        print(f"[REFUSED] Intended upstream {args.upstream} is unreachable: {up_info.get('error')}")
        sys.exit(2)

    if not args.allow_chained:
        if args.upstream != auth_writer or up_info.get("role") != "master":
            print(
                f"[REFUSED] Intended upstream {args.upstream} is not the active authoritative master "
                f"(witness={auth_writer}, upstream_role={up_info.get('role')})."
            )
            sys.exit(2)
    else:
        if up_info.get("role") not in ("master", "slave"):
            print(f"[REFUSED] Upstream {args.upstream} has invalid role {up_info.get('role')}.")
            sys.exit(2)

    if node_info.get("role") == "master":
        print(f"[WARNING] {args.node} is currently reporting role=master! Demoting to replica of {args.upstream} will replace any divergent local state.")

    if not args.execute:
        print(f"\n[DRY-RUN] Validation passed. Would execute:")
        print(f"  1. docker exec {args.node} keydb-cli CONFIG SET replica-read-only yes")
        print(f"  2. docker exec {args.node} keydb-cli REPLICAOF {args.upstream} 6379")
        sys.exit(0)

    if not args.yes:
        expected = f"RESYNC {args.node} TO {args.upstream}"
        entered = input(f"\nConfirm resync. Type '{expected}': ").strip()
        if entered != expected:
            print("[ABORTED] Confirmation mismatch. No changes made.")
            sys.exit(1)

    ro_ok, ro_out = run_keydb_cli(args.node, "CONFIG", "SET", "replica-read-only", "yes")
    rep_ok, rep_out = run_keydb_cli(args.node, "REPLICAOF", args.upstream, "6379")
    print(f"\n[1/3] CONFIG SET replica-read-only yes: ok={ro_ok} out={ro_out}")
    print(f"[2/3] REPLICAOF {args.upstream} 6379: ok={rep_ok} out={rep_out}")
    if not rep_ok:
        sys.exit(2)

    # Poll for replication link up
    deadline = time.time() + 30
    final_info = node_info
    while time.time() < deadline:
        final_info = inspect_keydb_node(args.node)
        if final_info.get("role") == "slave" and final_info.get("master_link_status") == "up":
            break
        time.sleep(1.0)

    logs = subprocess.run(
        ["docker", "logs", "--tail", "25", args.node],
        capture_output=True,
        text=True,
    )
    log_text = (logs.stdout + logs.stderr).strip()
    sync_mode = "UNKNOWN"
    if "Partial resynchronization" in log_text or "Partial Resynchronization" in log_text:
        sync_mode = "PARTIAL (PSYNC)"
    elif "MASTER <-> REPLICA sync: Finished with success" in log_text or "Full resync" in log_text or "Diskless" in log_text:
        sync_mode = "FULL (RDB/Diskless)"

    print(
        f"[3/3] Post-resync status: role={final_info.get('role')}, "
        f"master_host={final_info.get('master_host')}, "
        f"master_link_status={final_info.get('master_link_status')}, "
        f"slave_repl_offset={final_info.get('slave_repl_offset')}, sync_mode={sync_mode}"
    )
    if final_info.get("role") != "slave" or final_info.get("master_link_status") != "up":
        print("[ERROR] Restored node failed to establish a healthy replica link.")
        sys.exit(1)


if __name__ == "__main__":
    main()
