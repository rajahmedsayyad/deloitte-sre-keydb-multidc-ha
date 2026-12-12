"""Post-failover / post-recovery validation script for the 4-node KeyDB PoC.

- Verifies Witness authoritative writer & that exactly one writable master exists.
- Validates expected replication topology and replica link statuses.
- Supports `--expected-down` during simulated DC outages to distinguish
  surviving-DC PASS from overall PARTIAL (never hiding unavailable nodes).
- Checks HAProxy backend alignment (`be_keydb_writers`).
- Checks `baseline_test` across reachable nodes and optionally performs a unique
  write test (`--write-test`) through HAProxy (`127.0.0.1:16379`).
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.request
from typing import Any

from keydb_common import (
    HAPROXY_HOST,
    HAPROXY_PORT,
    HAPROXY_STATS_URL,
    KEYDB_NODES,
    WITNESS_URL,
    http_json,
    inspect_keydb_node,
    run_keydb_cli,
)
from replication_status import expected_topology_for_writer

HAPROXY_NAME_MAP = {
    "keydb-dc1-primary": "dc1-primary",
    "keydb-dc1-local": "dc1-local",
    "keydb-dc2-cross": "dc2-cross",
    "keydb-dc2-local": "dc2-local",
}


def resp_cmd(host: str, port: int, *args: str) -> str:
    buf = f"*{len(args)}\r\n".encode("utf-8") + b"".join(
        f"${len(str(a).encode('utf-8'))}\r\n{a}\r\n".encode("utf-8") for a in args
    )
    with socket.create_connection((host, port), timeout=3.0) as sock:
        sock.settimeout(3.0)
        sock.sendall(buf)
        return sock.recv(4096).decode("utf-8", errors="replace").strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate single-writer topology, HAProxy routing, and data consistency")
    parser.add_argument("--expected-writer", default=None, choices=KEYDB_NODES, help="Override expected writer (defaults to Witness authoritative_writer)")
    parser.add_argument("--expected-down", nargs="*", default=[], choices=KEYDB_NODES, help="Nodes expected to be down during a simulated outage")
    parser.add_argument("--write-test", action="store_true", help="Write a unique test key via HAProxy and verify replication across reachable nodes")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    args = parser.parse_args()

    expected_down = set(args.expected_down)
    surviving_errors: list[str] = []
    unavailable_notes: list[str] = []

    # 1. Witness check
    auth_writer = args.expected_writer
    witness_state: dict[str, Any] = {}
    try:
        w_code, w_body = http_json(f"{WITNESS_URL}/status", timeout=12.0)
        if w_code == 200:
            witness_state = w_body.get("state", {})
            if not auth_writer:
                auth_writer = witness_state.get("authoritative_writer")
        else:
            surviving_errors.append(f"Witness /status HTTP {w_code}")
    except Exception as exc:
        surviving_errors.append(f"Witness unreachable: {exc}")

    if not auth_writer:
        surviving_errors.append("Expected authoritative_writer unavailable.")
        auth_writer = "keydb-dc1-primary"

    # 2. Check all 4 nodes & single-master invariant
    nodes = {n: inspect_keydb_node(n) for n in KEYDB_NODES}
    masters = [n for n, st in nodes.items() if st["reachable"] and st.get("role") == "master"]
    unreachable = [n for n, st in nodes.items() if not st["reachable"]]
    unexpected_down = [n for n in unreachable if n not in expected_down]

    if unexpected_down:
        surviving_errors.append(f"Unexpectedly unreachable KeyDB nodes: {unexpected_down}")
    for n in unreachable:
        if n in expected_down:
            unavailable_notes.append(f"{n}: UNAVAILABLE (expected during simulated outage)")

    if len(masters) != 1:
        surviving_errors.append(f"Single-master invariant violated: masters={masters} (expected ['{auth_writer}'])")
    elif masters[0] != auth_writer:
        surviving_errors.append(f"Active master mismatch: active={masters[0]}, witness.authoritative_writer={auth_writer}")

    # 3. Validate expected topology on reachable nodes
    exp_map = expected_topology_for_writer(auth_writer)
    for n, exp in exp_map.items():
        st = nodes[n]
        if not st["reachable"]:
            continue
        if st.get("role") != exp["role"]:
            surviving_errors.append(f"{n}: role={st.get('role')} (expected {exp['role']})")
        if exp["role"] == "slave":
            # If the replica's upstream is expected down, note it; otherwise require expected upstream & up link
            if exp["upstream"] in expected_down:
                unavailable_notes.append(f"{n}: upstream {exp['upstream']} is expected down")
            else:
                if st.get("master_host") != exp["upstream"]:
                    surviving_errors.append(f"{n}: upstream={st.get('master_host')} (expected {exp['upstream']})")
                if st.get("master_link_status") != "up":
                    surviving_errors.append(f"{n}: master_link_status={st.get('master_link_status')} (expected up)")

    # 4. HAProxy check
    haproxy_up: list[str] = []
    try:
        with urllib.request.urlopen(HAPROXY_STATS_URL, timeout=3.0) as r:
            for line in r.read().decode("utf-8").splitlines():
                if "be_keydb_writers" in line:
                    cols = line.split(",")
                    if len(cols) > 17 and cols[1] != "BACKEND" and cols[17] == "UP":
                        haproxy_up.append(cols[1])
        expected_hp = HAPROXY_NAME_MAP.get(auth_writer)
        if haproxy_up != [expected_hp]:
            surviving_errors.append(f"HAProxy UP servers={haproxy_up} (expected ['{expected_hp}'])")
    except Exception as exc:
        surviving_errors.append(f"HAProxy stats unreachable: {exc}")

    # 5. Baseline key consistency across reachable nodes (and explicit missing reporting)
    baseline_vals: dict[str, str | None] = {}
    for n in KEYDB_NODES:
        if not nodes[n]["reachable"]:
            baseline_vals[n] = None
        else:
            ok, val = run_keydb_cli(n, "GET", "baseline_test")
            baseline_vals[n] = val if ok else None

    reachable_base = {v for n, v in baseline_vals.items() if nodes[n]["reachable"]}
    if any(baseline_vals[n] is None for n in KEYDB_NODES if nodes[n]["reachable"]) or len(reachable_base) != 1:
        surviving_errors.append(f"baseline_test consistency mismatch on reachable nodes: {baseline_vals}")

    # 6. Optional write test through HAProxy across all reachable nodes
    write_test_result: dict[str, Any] | None = None
    if args.write_test:
        if surviving_errors:
            unavailable_notes.append("Skipped --write-test due to surviving-DC validation errors.")
        else:
            test_key = f"validate:pf:{int(time.time())}"
            test_val = f"ok-{auth_writer}"
            try:
                set_reply = resp_cmd(HAPROXY_HOST, HAPROXY_PORT, "SET", test_key, test_val)
                if set_reply != "+OK":
                    surviving_errors.append(f"HAProxy write test failed: {set_reply}")
                time.sleep(1.5)
                read_back: dict[str, str] = {}
                for n in KEYDB_NODES:
                    if not nodes[n]["reachable"]:
                        read_back[n] = "UNAVAILABLE"
                        continue
                    ok, val = run_keydb_cli(n, "GET", test_key)
                    read_back[n] = val if ok else "UNAVAILABLE"
                    if not ok or val != test_val:
                        surviving_errors.append(
                            f"Consistency failure on reachable node {n} for {test_key}: got={read_back[n]!r}, expected={test_val!r}"
                        )
                resp_cmd(HAPROXY_HOST, HAPROXY_PORT, "DEL", test_key)
                write_test_result = {"key": test_key, "expected": test_val, "observed": read_back}
            except Exception as exc:
                surviving_errors.append(f"HAProxy write test error: {exc}")

    # Determine status cleanly:
    # - PASS: 0 surviving errors AND 0 unreachable nodes
    # - PARTIAL: 0 surviving errors AND >=1 expected unreachable nodes
    # - FAIL: >=1 surviving errors
    if surviving_errors:
        overall_status = "FAIL"
        surviving_status = "FAIL"
        exit_code = 1
    elif unreachable:
        overall_status = "PARTIAL"
        surviving_status = "PASS"
        exit_code = 2 if not expected_down else 0
    else:
        overall_status = "PASS"
        surviving_status = "PASS"
        exit_code = 0

    result = {
        "overall_status": overall_status,
        "surviving_dc_status": surviving_status,
        "authoritative_writer": auth_writer,
        "witness_epoch": witness_state.get("epoch"),
        "active_masters": masters,
        "unreachable_nodes": unreachable,
        "expected_down_nodes": sorted(expected_down),
        "haproxy_up_writers": haproxy_up,
        "baseline_test_values": baseline_vals,
        "write_test": write_test_result,
        "unavailable_notes": unavailable_notes,
        "surviving_errors": surviving_errors,
    }

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"=== Post-Failover Validation [OVERALL={overall_status} | SURVIVING_DC={surviving_status}] ===")
        print(f"Authoritative Writer : {auth_writer} (epoch={result['witness_epoch']})")
        print(f"Active Masters       : {masters}")
        print(f"Unreachable Nodes    : {unreachable}")
        print(f"HAProxy UP Writers   : {haproxy_up}")
        print(f"baseline_test values : {baseline_vals}")
        if write_test_result:
            print(f"Write test ({write_test_result['key']}): {write_test_result['observed']}")
        if unavailable_notes:
            print("Unavailable / Outage Notes:")
            for note in unavailable_notes:
                print(f"  - {note}")
        if surviving_errors:
            print("Surviving-DC / Consistency Errors:")
            for err in surviving_errors:
                print(f"  - {err}")

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
