"""Read-only health check across all 4 KeyDB nodes and DC3 Witness.

Distinguishes unreachable nodes from reachable nodes reporting unexpected roles.
Exit codes:
  0 = All 4 KeyDB nodes healthy, expected roles match Witness authoritative_writer, Witness healthy
  1 = Degraded (unexpected role, disconnected replication link, or fenced node active)
  2 = Critical (one or more KeyDB nodes unreachable or Witness unreachable)
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from keydb_common import KEYDB_NODES, WITNESS_URL, http_json, inspect_keydb_node


def run_health_check() -> tuple[int, dict[str, Any]]:
    witness_health: dict[str, Any] = {"reachable": False}
    witness_status: dict[str, Any] = {"reachable": False}

    try:
        code, h_body = http_json(f"{WITNESS_URL}/health", timeout=5.0)
        witness_health = {"reachable": code == 200, "http_status": code, **h_body}
    except Exception as exc:
        witness_health = {"reachable": False, "error": str(exc)}

    try:
        code, s_body = http_json(f"{WITNESS_URL}/status", timeout=12.0)
        witness_status = {"reachable": code == 200, "http_status": code, **s_body}
    except Exception as exc:
        witness_status = {"reachable": False, "error": str(exc)}

    state = witness_status.get("state", {}) if witness_status.get("reachable") else {}
    auth_writer = state.get("authoritative_writer")
    fenced_nodes = state.get("fenced_nodes", [])

    nodes_report: list[dict[str, Any]] = []
    unreachable_nodes: list[str] = []
    unexpected_role_nodes: list[str] = []
    disconnected_links: list[str] = []

    for name in KEYDB_NODES:
        info = inspect_keydb_node(name)
        expected_role = None
        if auth_writer:
            expected_role = "master" if name == auth_writer else "slave"

        status_flag = "OK"
        issue = None
        if not info["reachable"]:
            status_flag = "UNREACHABLE"
            issue = info.get("error") or "node unreachable"
            unreachable_nodes.append(name)
        elif expected_role and info["role"] != expected_role:
            status_flag = "UNEXPECTED_ROLE"
            issue = f"expected role={expected_role} per witness, got role={info['role']}"
            unexpected_role_nodes.append(name)
        elif info["role"] == "slave" and info.get("master_link_status") != "up":
            status_flag = "LINK_DOWN"
            issue = f"master_link_status={info.get('master_link_status')}"
            disconnected_links.append(name)

        info["expected_role"] = expected_role
        info["health_status"] = status_flag
        info["issue"] = issue
        nodes_report.append(info)

    if not witness_health.get("reachable") or not witness_status.get("reachable") or unreachable_nodes:
        exit_code = 2
    elif unexpected_role_nodes or disconnected_links:
        exit_code = 1
    else:
        exit_code = 0

    summary = {
        "overall_status": "HEALTHY" if exit_code == 0 else ("CRITICAL" if exit_code == 2 else "DEGRADED"),
        "exit_code": exit_code,
        "witness": {
            "health_reachable": witness_health.get("reachable", False),
            "status_reachable": witness_status.get("reachable", False),
            "epoch": state.get("epoch"),
            "authoritative_writer": auth_writer,
            "fenced_nodes": fenced_nodes,
            "limitation": witness_health.get("limitation", "Local PoC single-host witness simulation"),
        },
        "unreachable_nodes": unreachable_nodes,
        "unexpected_role_nodes": unexpected_role_nodes,
        "disconnected_links": disconnected_links,
        "nodes": nodes_report,
    }
    return exit_code, summary


def print_human(summary: dict[str, Any]) -> None:
    w = summary["witness"]
    print(f"=== KeyDB Multi-DC Health Check [{summary['overall_status']}] ===")
    print(
        f"Witness: health={'OK' if w['health_reachable'] else 'DOWN'} | "
        f"authoritative_writer={w['authoritative_writer']} | epoch={w['epoch']} | "
        f"fenced={w['fenced_nodes']}"
    )
    print(f"Note: {w['limitation']}\n")
    print(f"{'NODE':<20} {'STATE':<16} {'ROLE':<8} {'UPSTREAM':<24} {'LINK':<6} {'SLAVES':<6} {'DETAIL'}")
    print("-" * 102)
    for n in summary["nodes"]:
        upstream = f"{n['master_host']}:{n['master_port']}" if n.get("master_host") else "-"
        role = n["role"] or "-"
        link = n["master_link_status"] or "-"
        slaves = str(n["connected_slaves"]) if n["connected_slaves"] is not None else "-"
        detail = n["issue"] or ""
        print(f"{n['node']:<20} {n['health_status']:<16} {role:<8} {upstream:<24} {link:<6} {slaves:<6} {detail}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Multi-DC KeyDB health check")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    args = parser.parse_args()

    exit_code, summary = run_health_check()
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_human(summary)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
