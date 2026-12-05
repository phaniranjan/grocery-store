"""Deterministic local mock Stripe HTTP server for Playwright E2E tests."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4


class _StripeMockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.intents_by_id: dict[str, dict[str, Any]] = {}
            self.intent_id_by_idem_key: dict[str, str] = {}
            self.refunds_by_id: dict[str, dict[str, Any]] = {}
            self.create_rules: list[dict[str, Any]] = []
            self.retrieve_rules: list[dict[str, Any]] = []
            self.create_calls: int = 0
            self.retrieve_calls: int = 0

    def pop_create_rule(self) -> dict[str, Any] | None:
        with self.lock:
            return self.create_rules.pop(0) if self.create_rules else None

    def pop_retrieve_rule(self) -> dict[str, Any] | None:
        with self.lock:
            return self.retrieve_rules.pop(0) if self.retrieve_rules else None

    def create_or_get_intent(
        self,
        *,
        amount_cents: int,
        currency: str,
        order_id: str | None,
        order_number: str | None,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        with self.lock:
            if idempotency_key and idempotency_key in self.intent_id_by_idem_key:
                existing_id = self.intent_id_by_idem_key[idempotency_key]
                return dict(self.intents_by_id[existing_id])

            pi_id = f"pi_mock_{uuid4().hex[:16]}"
            intent: dict[str, Any] = {
                "id": pi_id,
                "object": "payment_intent",
                "status": "requires_payment_method",
                "amount": amount_cents,
                "amount_received": 0,
                "currency": currency.lower(),
                "client_secret": f"{pi_id}_secret_mock",
                "metadata": {
                    **({"order_id": order_id} if order_id else {}),
                    **({"order_number": order_number} if order_number else {}),
                },
                "created": int(time.time()),
            }
            self.intents_by_id[pi_id] = intent
            if idempotency_key:
                self.intent_id_by_idem_key[idempotency_key] = pi_id
            return dict(intent)

    def set_intent_status(
        self,
        *,
        payment_intent_id: str | None = None,
        order_id: str | None = None,
        status: str,
    ) -> dict[str, Any] | None:
        with self.lock:
            target: dict[str, Any] | None = None
            if payment_intent_id and payment_intent_id in self.intents_by_id:
                target = self.intents_by_id[payment_intent_id]
            elif order_id:
                for intent in self.intents_by_id.values():
                    if intent.get("metadata", {}).get("order_id") == order_id:
                        target = intent
                        break
            if target is None:
                return None
            target["status"] = status
            if status == "succeeded":
                target["amount_received"] = target["amount"]
            elif status in ("requires_payment_method", "requires_action", "canceled"):
                target["amount_received"] = 0
            return dict(target)


STATE = _StripeMockState()


class _FakeStripeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        _ = (format, args)

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body_bytes(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length > 0 else b""

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path

        if path == "/health":
            self._send_json(200, {"ok": True})
            return

        if path == "/__control/inspect":
            with STATE.lock:
                snapshot = {
                    "create_calls": STATE.create_calls,
                    "retrieve_calls": STATE.retrieve_calls,
                    "intents_by_id": STATE.intents_by_id,
                    "create_rules_remaining": len(STATE.create_rules),
                    "retrieve_rules_remaining": len(STATE.retrieve_rules),
                }
            self._send_json(200, snapshot)
            return

        if path.startswith("/v1/payment_intents/"):
            pi_id = path.removeprefix("/v1/payment_intents/").strip("/")
            with STATE.lock:
                STATE.retrieve_calls += 1
            rule = STATE.pop_retrieve_rule()
            if rule is not None:
                action = rule.get("action")
                if action == "timeout":
                    time.sleep(float(rule.get("delay_seconds", 2.5)))
                    self._send_json(504, {"error": {"message": "Mock Stripe timeout"}})
                    return
                if action == "http_503":
                    self._send_json(503, {"error": {"message": "Mock Stripe temporarily unavailable"}})
                    return

            with STATE.lock:
                intent = STATE.intents_by_id.get(pi_id)
            if intent is None:
                self._send_json(
                    404,
                    {"error": {"code": "resource_missing", "message": "No such payment_intent"}},
                )
                return
            self._send_json(200, intent)
            return

        self._send_json(404, {"error": {"message": f"Unhandled GET path: {path}"}})

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        raw_body = self._read_body_bytes()

        if path == "/__control/reset":
            STATE.reset()
            self._send_json(200, {"ok": True})
            return

        if path == "/__control/queue-create-rule":
            payload = json.loads(raw_body.decode("utf-8"))
            with STATE.lock:
                STATE.create_rules.append(payload)
            self._send_json(200, {"queued": len(STATE.create_rules)})
            return

        if path == "/__control/queue-retrieve-rule":
            payload = json.loads(raw_body.decode("utf-8"))
            with STATE.lock:
                STATE.retrieve_rules.append(payload)
            self._send_json(200, {"queued": len(STATE.retrieve_rules)})
            return

        if path == "/__control/set-intent-status":
            payload = json.loads(raw_body.decode("utf-8"))
            updated = STATE.set_intent_status(
                payment_intent_id=payload.get("payment_intent_id"),
                order_id=payload.get("order_id"),
                status=str(payload["status"]),
            )
            if updated is None:
                self._send_json(404, {"error": {"message": "PaymentIntent not found"}})
                return
            self._send_json(200, updated)
            return

        if path == "/v1/payment_intents":
            form = urllib.parse.parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
            amount_cents = int((form.get("amount") or ["0"])[0])
            currency = (form.get("currency") or ["eur"])[0]
            order_ids = form.get("metadata[order_id]")
            order_numbers = form.get("metadata[order_number]")
            order_id = order_ids[0] if order_ids else None
            order_number = order_numbers[0] if order_numbers else None
            idem_key = self.headers.get("Idempotency-Key")

            with STATE.lock:
                STATE.create_calls += 1

            rule = STATE.pop_create_rule()
            if rule is not None:
                action = rule.get("action")
                if rule.get("create_remotely"):
                    STATE.create_or_get_intent(
                        amount_cents=amount_cents,
                        currency=currency,
                        order_id=order_id,
                        order_number=order_number,
                        idempotency_key=idem_key,
                    )
                if action == "reject_402":
                    self._send_json(
                        402,
                        {
                            "error": {
                                "code": rule.get("code", "card_declined"),
                                "message": rule.get(
                                    "message", "Your card was declined during payment setup."
                                ),
                            }
                        },
                    )
                    return
                if action == "timeout":
                    time.sleep(float(rule.get("delay_seconds", 2.5)))
                    self._send_json(504, {"error": {"message": "Mock Stripe create timeout"}})
                    return
                if action == "http_503":
                    self._send_json(503, {"error": {"message": "Mock Stripe temporarily unavailable"}})
                    return

            intent = STATE.create_or_get_intent(
                amount_cents=amount_cents,
                currency=currency,
                order_id=order_id,
                order_number=order_number,
                idempotency_key=idem_key,
            )
            self._send_json(200, intent)
            return

        if path.startswith("/v1/payment_intents/") and path.endswith("/cancel"):
            pi_id = path.removeprefix("/v1/payment_intents/").removesuffix("/cancel").strip("/")
            updated = STATE.set_intent_status(payment_intent_id=pi_id, status="canceled")
            if updated is None:
                self._send_json(404, {"error": {"message": "No such payment_intent"}})
                return
            self._send_json(200, updated)
            return

        if path == "/v1/refunds":
            form = urllib.parse.parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
            amount_cents = int((form.get("amount") or ["0"])[0])
            pi_id = (form.get("payment_intent") or [""])[0]
            refund_id = f"re_mock_{uuid4().hex[:16]}"
            refund = {
                "id": refund_id,
                "object": "refund",
                "amount": amount_cents,
                "currency": "eur",
                "payment_intent": pi_id,
                "status": "succeeded",
                "created": int(time.time()),
            }
            with STATE.lock:
                STATE.refunds_by_id[refund_id] = refund
            self._send_json(200, refund)
            return

        self._send_json(404, {"error": {"message": f"Unhandled POST path: {path}"}})


def main() -> None:
    host = os.environ.get("FAKE_STRIPE_HOST", "127.0.0.1")
    port = int(os.environ.get("FAKE_STRIPE_PORT", "8002"))
    server = ThreadingHTTPServer((host, port), _FakeStripeHandler)
    print(f"Fake Stripe server listening on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
