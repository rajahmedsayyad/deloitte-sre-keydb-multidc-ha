"""Shared read-only KeyDB, HAProxy, and Witness inspection helpers for Phase 5 scripts.

Uses `docker exec <container> keydb-cli` so KeyDB ports remain unexposed on the host.
Reads endpoint configuration from environment variables (`.env`), never hardcoding secrets.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Any

KEYDB_NODES = (
    "keydb-dc1-primary",
    "keydb-dc1-local",
    "keydb-dc2-cross",
    "keydb-dc2-local",
)

WITNESS_URL = os.environ.get("WITNESS_URL", "http://127.0.0.1:18080").rstrip("/")
HAPROXY_HOST = os.environ.get("HAPROXY_HOST", "127.0.0.1")
HAPROXY_PORT = int(os.environ.get("HAPROXY_KEYDB_PORT", "16379"))
HAPROXY_STATS_URL = os.environ.get("HAPROXY_STATS_URL", "http://127.0.0.1:18404/stats;csv")
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:19090").rstrip("/")


def run_keydb_cli(container: str, *args: str, timeout: float = 4.0) -> tuple[bool, str]:
    """Execute keydb-cli inside a KeyDB container via docker exec."""
    try:
        proc = subprocess.run(
            ["docker", "exec", container, "keydb-cli", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode != 0:
            return False, err or out or f"exit_code={proc.returncode}"
        return True, out
    except subprocess.TimeoutExpired:
        return False, "timeout"
    except Exception as exc:
        return False, str(exc)


def parse_info_section(raw_info: str) -> dict[str, str]:
    """Parse KeyDB INFO output into key->value strings."""
    parsed: dict[str, str] = {}
    for line in raw_info.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        parsed[k.strip()] = v.strip()
    return parsed


def inspect_keydb_node(container: str) -> dict[str, Any]:
    """Inspect a single KeyDB node without modifying any state."""
    ping_ok, ping_out = run_keydb_cli(container, "PING")
    if not ping_ok or ping_out != "PONG":
        return {
            "node": container,
            "reachable": False,
            "error": ping_out or "PING failed",
            "role": None,
            "master_host": None,
            "master_port": None,
            "master_link_status": None,
            "master_last_io_seconds_ago": None,
            "connected_slaves": None,
            "master_repl_offset": None,
            "slave_repl_offset": None,
            "used_memory": None,
            "maxmemory": None,
        }

    info_ok, raw_repl = run_keydb_cli(container, "INFO", "replication")
    mem_ok, raw_mem = run_keydb_cli(container, "INFO", "memory")
    repl = parse_info_section(raw_repl) if info_ok else {}
    mem = parse_info_section(raw_mem) if mem_ok else {}

    def _to_int(val: str | None) -> int | None:
        if val is None or val == "":
            return None
        try:
            return int(val)
        except ValueError:
            return None

    return {
        "node": container,
        "reachable": True,
        "error": None,
        "role": repl.get("role"),
        "master_host": repl.get("master_host"),
        "master_port": _to_int(repl.get("master_port")),
        "master_link_status": repl.get("master_link_status"),
        "master_last_io_seconds_ago": _to_int(repl.get("master_last_io_seconds_ago")),
        "connected_slaves": _to_int(repl.get("connected_slaves")),
        "master_repl_offset": _to_int(repl.get("master_repl_offset")),
        "slave_repl_offset": _to_int(repl.get("slave_repl_offset")),
        "slave_read_only": repl.get("slave_read_only"),
        "used_memory": _to_int(mem.get("used_memory")),
        "maxmemory": _to_int(mem.get("maxmemory")),
    }


def http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 10.0) -> tuple[int, dict[str, Any]]:
    """Send an HTTP JSON request (used for Witness and Prometheus APIs)."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return err.code, parsed
