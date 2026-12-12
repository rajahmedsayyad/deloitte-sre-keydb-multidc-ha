"""Read-only replication topology & lag inspector for the 4-node KeyDB PoC.

- Validates expected topology against Witness authoritative_writer (or baseline).
- Identifies disconnected replicas, unexpected upstreams, and missing metrics.
- Never reports unavailable offset/lag measurements as zero (uses None / UNAVAILABLE).
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from keydb_common import KEYDB_NODES, WITNESS_URL, http_json, inspect_keydb_node


def expected_topology_for_writer(authoritative_writer: str | None) -> dict[str, dict[str, Any]]:
    """Derive expected upstream map for valid single-writer configurations."""
    if authoritative_writer == "keydb-dc1-local":
        return {
            "keydb-dc1-primary": {"role": "slave", "upstream": "keydb-dc1-local"},
            "keydb-dc1-local": {"role": "master", "upstream": None},
            "keydb-dc2-cross": {"role": "slave", "upstream": "keydb-dc1-local"},
            "keydb-dc2-local": {"role": "slave", "upstream": "keydb-dc2-cross"},
        }
    if authoritative_writer == "keydb-dc2-cross":
        return {
            "keydb-dc1-primary": {"role": "slave", "upstream": "keydb-dc2-cross"},
            "keydb-dc1-local": {"role": "slave", "upstream": "keydb-dc1-primary"},
            "keydb-dc2-cross": {"role": "master", "upstream": None},
            "keydb-dc2-local": {"role": "slave", "upstream": "keydb-dc2-cross"},
        }
    # Default baseline: keydb-dc1-primary
    return {
        "keydb-dc1-primary": {"role": "master", "upstream": None},
        "keydb-dc1-local": {"role": "slave", "upstream": "keydb-dc1-primary"},
        "keydb-dc2-cross": {"role": "slave", "upstream": "keydb-dc1-primary"},
        "keydb-dc2-local": {"role": "slave", "upstream": "keydb-dc2-cross"},
    }


def inspect_replication() -> tuple[int, dict[str, Any]]:
    auth_writer = "keydb-dc1-primary"
    witness_ok = False
    try:
        code, status = http_json(f"{WITNESS_URL}/status", timeout=12.0)
        if code == 200:
            witness_ok = True
            auth_writer = status.get("state", {}).get("authoritative_writer") or auth_writer
    except Exception:
        pass

    expected_map = expected_topology_for_writer(auth_writer)
    nodes_raw = {name: inspect_keydb_node(name) for name in KEYDB_NODES}

    writer_info = nodes_raw.get(auth_writer, {})
    writer_master_offset = (
        writer_info.get("master_repl_offset")
        if writer_info.get("reachable") and writer_info.get("role") == "master"
        else None
    )

    anomalies: list[str] = []
    entries: list[dict[str, Any]] = []

    for name in KEYDB_NODES:
        info = nodes_raw[name]
        exp = expected_map[name]
        upstream_actual = info.get("master_host")
        link = info.get("master_link_status")
        repl_offset = (
            info.get("master_repl_offset")
            if info.get("role") == "master"
            else info.get("slave_repl_offset")
        )

        # Calculate lag ONLY when writer & node are reachable, numeric offsets exist, and link is up
        lag_from_writer_bytes: int | None = None
        lag_note = "UNAVAILABLE"
        if not info["reachable"]:
            anomalies.append(f"{name}: UNREACHABLE ({info.get('error')})")
        elif info["role"] != exp["role"]:
            anomalies.append(f"{name}: role={info['role']} (expected {exp['role']})")
        elif exp["role"] == "master":
            if writer_master_offset is not None:
                lag_from_writer_bytes = 0
                lag_note = "AUTHORITATIVE_WRITER"
        else:
            if upstream_actual != exp["upstream"]:
                anomalies.append(f"{name}: unexpected upstream {upstream_actual} (expected {exp['upstream']})")
            if link != "up":
                anomalies.append(f"{name}: disconnected replica (master_link_status={link})")
            if (
                writer_master_offset is not None
                and repl_offset is not None
                and link == "up"
            ):
                lag_from_writer_bytes = max(0, writer_master_offset - repl_offset)
                lag_note = "MEASURED"

        entries.append({
            "node": name,
            "reachable": info["reachable"],
            "role": info.get("role"),
            "expected_role": exp["role"],
            "upstream_actual": upstream_actual,
            "upstream_expected": exp["upstream"],
            "master_link_status": link,
            "master_last_io_seconds_ago": info.get("master_last_io_seconds_ago"),
            "master_repl_offset": info.get("master_repl_offset"),
            "slave_repl_offset": info.get("slave_repl_offset"),
            "lag_from_writer_bytes": lag_from_writer_bytes,
            "lag_measurement_status": lag_note,
        })

    exit_code = 1 if anomalies else 0
    payload = {
        "topology_valid": len(anomalies) == 0,
        "witness_queried": witness_ok,
        "authoritative_writer": auth_writer,
        "writer_master_repl_offset": writer_master_offset,
        "async_replication_note": (
            "KeyDB replication is asynchronous. Equal point-in-time offsets do NOT guarantee "
            "zero data loss (RPO > 0) during an abrupt primary crash before TCP buffers flush."
        ),
        "anomalies": anomalies,
        "nodes": entries,
    }
    return exit_code, payload


def print_human(data: dict[str, Any]) -> None:
    status = "VALID" if data["topology_valid"] else "ANOMALIES_DETECTED"
    print(f"=== KeyDB Replication Status [{status}] ===")
    print(
        f"Authoritative Writer: {data['authoritative_writer']} | "
        f"Master Offset: {data['writer_master_repl_offset'] if data['writer_master_repl_offset'] is not None else 'UNAVAILABLE'}"
    )
    print(f"Async Caveat: {data['async_replication_note']}\n")
    print(f"{'NODE':<20} {'ROLE':<8} {'UPSTREAM':<20} {'LINK':<6} {'IO_AGO':<7} {'OFFSET':<10} {'LAG_BYTES'}")
    print("-" * 92)
    for e in data["nodes"]:
        role = e["role"] or "UNREACH"
        up = e["upstream_actual"] or "-"
        link = e["master_link_status"] or "-"
        io_ago = str(e["master_last_io_seconds_ago"]) if e["master_last_io_seconds_ago"] is not None else "-"
        off = e["master_repl_offset"] if e["role"] == "master" else e["slave_repl_offset"]
        off_str = str(off) if off is not None else "UNAVAIL"
        lag_str = (
            str(e["lag_from_writer_bytes"])
            if e["lag_from_writer_bytes"] is not None
            else f"UNAVAIL ({e['lag_measurement_status']})"
        )
        print(f"{e['node']:<20} {role:<8} {up:<20} {link:<6} {io_ago:<7} {off_str:<10} {lag_str}")

    if data["anomalies"]:
        print("\nDetected Anomalies:")
        for a in data["anomalies"]:
            print(f"  - {a}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only KeyDB replication inspector")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    args = parser.parse_args()

    exit_code, payload = inspect_replication()
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print_human(payload)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
