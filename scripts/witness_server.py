"""Minimal DC3 Quorum Witness & Fencing State Service (PoC).

IMPORTANT LIMITATION:
This container runs in the same Docker Engine on a single Windows host.
It simulates a 3rd failure domain (`witness_net`) for controlled failover
testing and does NOT provide independent production-grade physical quorum or
hardware STONITH fencing.
"""

from __future__ import annotations

import json
import os
import socket
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

STATE_FILE = Path(os.environ.get("WITNESS_STATE_FILE", "/data/witness_state.json"))
PORT = int(os.environ.get("WITNESS_PORT", "8080"))

TARGETS = {
    "keydb-dc1-primary": ("keydb-dc1-primary", 6379),
    "keydb-dc1-local": ("keydb-dc1-local", 6379),
    "keydb-dc2-cross": ("keydb-dc2-cross", 6379),
}


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {
        "epoch": 1,
        "authoritative_writer": "keydb-dc1-primary",
        "fenced_nodes": [],
        "last_updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def save_state(state: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["last_updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def probe_keydb(host: str, port: int, timeout: float = 1.5) -> dict[str, Any]:
    """Send PING and INFO replication over RESP2 without external libraries."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"*1\r\n$4\r\nPING\r\n*2\r\n$4\r\nINFO\r\n$11\r\nreplication\r\n")
            chunks: list[bytes] = []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"slave_repl_offset" in b"".join(chunks) or b"connected_slaves" in b"".join(chunks):
                    # Give a tiny slice for any trailing bytes, then break cleanly
                    sock.settimeout(0.1)
                    try:
                        extra = sock.recv(4096)
                        if extra:
                            chunks.append(extra)
                    except socket.timeout:
                        pass
                    break
            raw = b"".join(chunks).decode("utf-8", errors="replace")
            role = "unknown"
            link = ""
            for line in raw.splitlines():
                if line.startswith("role:"):
                    role = line.split(":", 1)[1].strip()
                elif line.startswith("master_link_status:"):
                    link = line.split(":", 1)[1].strip()
            return {"reachable": "+PONG" in raw, "role": role, "master_link_status": link}
    except Exception as exc:
        return {"reachable": False, "error": str(exc)}


class WitnessHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        # Suppress noisy healthcheck logs unless debugging
        if "/health" in (args[0] if args else ""):
            return
        super().log_message(fmt, *args)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {
                "status": "ok",
                "service": "dc3-witness",
                "limitation": "Local PoC witness container; not independent production quorum.",
            })
            return

        if self.path == "/status":
            state = load_state()
            probes = {name: probe_keydb(h, p) for name, (h, p) in TARGETS.items()}
            self._send_json(200, {"state": state, "probes_from_dc3": probes})
            return

        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        state = load_state()

        if self.path == "/fence":
            node = body.get("node")
            if not node:
                self._send_json(400, {"error": "node is required"})
                return
            if node not in state["fenced_nodes"]:
                state["fenced_nodes"].append(node)
            state["epoch"] += 1
            save_state(state)
            self._send_json(200, {"action": "fenced", "state": state})
            return

        if self.path == "/authorize-promotion":
            old_writer = body.get("old_writer")
            new_writer = body.get("new_writer")
            fenced_confirmed = bool(body.get("fenced_confirmed", False))
            if not old_writer or not new_writer:
                self._send_json(400, {"error": "old_writer and new_writer are required"})
                return
            # Safe-by-default gate: refuse promotion unless old_writer is fenced & unreachable
            probe = probe_keydb(*TARGETS[old_writer]) if old_writer in TARGETS else {"reachable": False}
            if old_writer not in state["fenced_nodes"] or not fenced_confirmed:
                self._send_json(409, {
                    "authorized": False,
                    "reason": "Pre-promotion fencing required before authorizing promotion.",
                    "old_writer_probe": probe,
                    "state": state,
                })
                return
            if probe.get("reachable") and probe.get("role") == "master":
                self._send_json(409, {
                    "authorized": False,
                    "reason": f"{old_writer} is still reachable as role:master from DC3 Witness.",
                    "old_writer_probe": probe,
                })
                return
            state["epoch"] += 1
            state["authoritative_writer"] = new_writer
            save_state(state)
            self._send_json(200, {"authorized": True, "state": state})
            return

        self._send_json(404, {"error": "not found"})


if __name__ == "__main__":
    if not STATE_FILE.exists():
        save_state(load_state())
    server = HTTPServer(("0.0.0.0", PORT), WitnessHandler)
    print(f"[dc3-witness] Listening on 0.0.0.0:{PORT}")
    server.serve_forever()
