"""Deterministic local mock Open Food Facts server for Playwright E2E tests."""

from __future__ import annotations

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class _OpenFoodFactsMockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.products: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        with self.lock:
            self.products = {}

    def set_product(self, barcode: str, payload: dict[str, Any]) -> None:
        with self.lock:
            self.products[barcode] = payload

    def get_product(self, barcode: str) -> dict[str, Any] | None:
        with self.lock:
            return self.products.get(barcode)


_STATE = _OpenFoodFactsMockState()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/health":
            self._send_json(200, {"status": "ok"})
            return

        prefix = "/api/v2/product/"
        if parsed.path.startswith(prefix) and parsed.path.endswith(".json"):
            barcode = parsed.path[len(prefix) : -len(".json")]
            product = _STATE.get_product(barcode)
            if product is None:
                self._send_json(404, {"status": 0, "code": barcode})
                return
            self._send_json(200, {"status": 1, "code": barcode, "product": product})
            return

        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/__test/reset":
            _STATE.reset()
            self._send_json(200, {"ok": True})
            return

        prefix = "/__test/products/"
        if parsed.path.startswith(prefix):
            barcode = parsed.path[len(prefix) :]
            payload = self._read_json()
            _STATE.set_product(barcode, payload)
            self._send_json(200, {"ok": True, "barcode": barcode})
            return

        self._send_json(404, {"error": "not_found"})


def main() -> None:
    host = os.environ.get("FAKE_OFF_HOST", "127.0.0.1")
    port = int(os.environ.get("FAKE_OFF_PORT", "8003"))
    server = ThreadingHTTPServer((host, port), _Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
