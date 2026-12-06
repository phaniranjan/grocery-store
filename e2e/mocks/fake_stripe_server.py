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
            self.intent_order: list[str] = []
            self.intent_id_by_idem_key: dict[str, str] = {}
            self.refunds_by_id: dict[str, dict[str, Any]] = {}
            self.refund_order: list[str] = []
            self.refund_id_by_idem_key: dict[str, str] = {}
            self.create_rules: list[dict[str, Any]] = []
            self.retrieve_rules: list[dict[str, Any]] = []
            self.refund_rules: list[dict[str, Any]] = []
            self.create_calls: int = 0
            self.retrieve_calls: int = 0
            self.refund_create_calls: int = 0
            self.refund_retrieve_calls: int = 0
            self.refund_list_calls: int = 0

    def pop_create_rule(self) -> dict[str, Any] | None:
        with self.lock:
            return self.create_rules.pop(0) if self.create_rules else None

    def pop_retrieve_rule(self) -> dict[str, Any] | None:
        with self.lock:
            return self.retrieve_rules.pop(0) if self.retrieve_rules else None

    def pop_refund_rule(self) -> dict[str, Any] | None:
        with self.lock:
            return self.refund_rules.pop(0) if self.refund_rules else None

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
            self.intent_order.append(pi_id)
            if idempotency_key:
                self.intent_id_by_idem_key[idempotency_key] = pi_id
            return dict(intent)

    def create_or_get_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        status: str = "succeeded",
        idempotency_key: str | None = None,
        metadata_idem_key: str | None = None,
        system_reason: str | None = None,
        created_ts: int | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            dedupe_key = idempotency_key or metadata_idem_key
            if dedupe_key and dedupe_key in self.refund_id_by_idem_key:
                existing_id = self.refund_id_by_idem_key[dedupe_key]
                return dict(self.refunds_by_id[existing_id])

            refund_id = f"re_mock_{uuid4().hex[:16]}"
            metadata: dict[str, str] = {}
            effective_meta_idem = metadata_idem_key or idempotency_key
            if effective_meta_idem:
                metadata["idempotency_key"] = effective_meta_idem
            if system_reason:
                metadata["system_reason"] = system_reason
            refund: dict[str, Any] = {
                "id": refund_id,
                "object": "refund",
                "amount": amount_cents,
                "currency": "eur",
                "payment_intent": payment_intent_id,
                "status": status,
                "metadata": metadata,
                "created": created_ts if created_ts is not None else int(time.time()),
            }
            self.refunds_by_id[refund_id] = refund
            self.refund_order.append(refund_id)
            if dedupe_key:
                self.refund_id_by_idem_key[dedupe_key] = refund_id
            return dict(refund)

    def set_refund_status(
        self,
        *,
        refund_id: str,
        status: str,
    ) -> dict[str, Any] | None:
        with self.lock:
            target = self.refunds_by_id.get(refund_id)
            if target is None:
                return None
            target["status"] = status
            return dict(target)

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
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if path == "/health":
            self._send_json(200, {"ok": True})
            return

        if path == "/__control/inspect":
            with STATE.lock:
                snapshot = {
                    "create_calls": STATE.create_calls,
                    "retrieve_calls": STATE.retrieve_calls,
                    "refund_create_calls": STATE.refund_create_calls,
                    "refund_retrieve_calls": STATE.refund_retrieve_calls,
                    "refund_list_calls": STATE.refund_list_calls,
                    "intents_by_id": STATE.intents_by_id,
                    "refunds_by_id": STATE.refunds_by_id,
                    "create_rules_remaining": len(STATE.create_rules),
                    "retrieve_rules_remaining": len(STATE.retrieve_rules),
                    "refund_rules_remaining": len(STATE.refund_rules),
                }
            self._send_json(200, snapshot)
            return

        if path == "/v1/payment_intents":
            created_gte_raw = (query.get("created[gte]") or [None])[0]
            created_lt_raw = (query.get("created[lt]") or [None])[0]
            starting_after = (query.get("starting_after") or [None])[0]
            limit = int((query.get("limit") or ["100"])[0])
            created_gte = int(created_gte_raw) if created_gte_raw is not None else None
            created_lt = int(created_lt_raw) if created_lt_raw is not None else None

            with STATE.lock:
                items = [STATE.intents_by_id[pid] for pid in STATE.intent_order]
            filtered = [
                dict(item)
                for item in items
                if (created_gte is None or int(item["created"]) >= created_gte)
                and (created_lt is None or int(item["created"]) < created_lt)
            ]
            if starting_after is not None:
                start_idx = next(
                    (
                        idx + 1
                        for idx, it in enumerate(filtered)
                        if it["id"] == starting_after
                    ),
                    len(filtered),
                )
                filtered = filtered[start_idx:]
            page = filtered[:limit]
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": page,
                    "has_more": len(filtered) > limit,
                },
            )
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
                    self._send_json(
                        503,
                        {"error": {"message": "Mock Stripe temporarily unavailable"}},
                    )
                    return

            with STATE.lock:
                intent = STATE.intents_by_id.get(pi_id)
            if intent is None:
                self._send_json(
                    404,
                    {
                        "error": {
                            "code": "resource_missing",
                            "message": "No such payment_intent",
                        }
                    },
                )
                return
            self._send_json(200, intent)
            return

        if path == "/v1/refunds":
            pi_filter = (query.get("payment_intent") or [None])[0]
            created_gte_raw = (query.get("created[gte]") or [None])[0]
            created_lt_raw = (query.get("created[lt]") or [None])[0]
            starting_after = (query.get("starting_after") or [None])[0]
            limit = int((query.get("limit") or ["100"])[0])
            created_gte = int(created_gte_raw) if created_gte_raw is not None else None
            created_lt = int(created_lt_raw) if created_lt_raw is not None else None

            with STATE.lock:
                STATE.refund_list_calls += 1
                items = [STATE.refunds_by_id[rid] for rid in STATE.refund_order]
            filtered = [
                dict(item)
                for item in items
                if (pi_filter is None or item.get("payment_intent") == pi_filter)
                and (created_gte is None or int(item["created"]) >= created_gte)
                and (created_lt is None or int(item["created"]) < created_lt)
            ]
            if starting_after is not None:
                start_idx = next(
                    (
                        idx + 1
                        for idx, it in enumerate(filtered)
                        if it["id"] == starting_after
                    ),
                    len(filtered),
                )
                filtered = filtered[start_idx:]
            page = filtered[:limit]
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": page,
                    "has_more": len(filtered) > limit,
                },
            )
            return

        if path.startswith("/v1/refunds/"):
            refund_id = path.removeprefix("/v1/refunds/").strip("/")
            with STATE.lock:
                STATE.refund_retrieve_calls += 1
                refund = STATE.refunds_by_id.get(refund_id)
            if refund is None:
                self._send_json(
                    404,
                    {
                        "error": {
                            "code": "resource_missing",
                            "message": "No such refund",
                        }
                    },
                )
                return
            self._send_json(200, refund)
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

        if path == "/__control/queue-refund-rule":
            payload = json.loads(raw_body.decode("utf-8"))
            with STATE.lock:
                STATE.refund_rules.append(payload)
            self._send_json(200, {"queued": len(STATE.refund_rules)})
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

        if path == "/__control/set-refund-status":
            payload = json.loads(raw_body.decode("utf-8"))
            updated = STATE.set_refund_status(
                refund_id=str(payload["refund_id"]),
                status=str(payload["status"]),
            )
            if updated is None:
                self._send_json(404, {"error": {"message": "Refund not found"}})
                return
            self._send_json(200, updated)
            return

        if path == "/__control/create-external-refund":
            payload = json.loads(raw_body.decode("utf-8"))
            refund = STATE.create_or_get_refund(
                payment_intent_id=str(payload["payment_intent_id"]),
                amount_cents=int(payload["amount_cents"]),
                status=str(payload.get("status", "succeeded")),
                idempotency_key=payload.get("idempotency_key"),
                metadata_idem_key=payload.get("metadata_idem_key"),
                system_reason=payload.get("system_reason"),
                created_ts=(
                    int(payload["created_ts"])
                    if payload.get("created_ts") is not None
                    else None
                ),
            )
            self._send_json(200, refund)
            return

        if path == "/v1/payment_intents":
            form = urllib.parse.parse_qs(
                raw_body.decode("utf-8"), keep_blank_values=True
            )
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
                                    "message",
                                    "Your card was declined during payment setup.",
                                ),
                            }
                        },
                    )
                    return
                if action == "timeout":
                    time.sleep(float(rule.get("delay_seconds", 2.5)))
                    self._send_json(
                        504, {"error": {"message": "Mock Stripe create timeout"}}
                    )
                    return
                if action == "http_503":
                    self._send_json(
                        503,
                        {"error": {"message": "Mock Stripe temporarily unavailable"}},
                    )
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
            pi_id = (
                path.removeprefix("/v1/payment_intents/")
                .removesuffix("/cancel")
                .strip("/")
            )
            updated = STATE.set_intent_status(
                payment_intent_id=pi_id, status="canceled"
            )
            if updated is None:
                self._send_json(404, {"error": {"message": "No such payment_intent"}})
                return
            self._send_json(200, updated)
            return

        if path == "/v1/refunds":
            form = urllib.parse.parse_qs(
                raw_body.decode("utf-8"), keep_blank_values=True
            )
            amount_cents = int((form.get("amount") or ["0"])[0])
            pi_id = (form.get("payment_intent") or [""])[0]
            meta_idem_keys = form.get("metadata[idempotency_key]")
            meta_reasons = form.get("metadata[system_reason]")
            meta_idem = meta_idem_keys[0] if meta_idem_keys else None
            system_reason = meta_reasons[0] if meta_reasons else None
            idem_key = self.headers.get("Idempotency-Key") or meta_idem

            with STATE.lock:
                STATE.refund_create_calls += 1

            rule = STATE.pop_refund_rule()
            if rule is not None:
                action = rule.get("action")
                if rule.get("create_remotely"):
                    STATE.create_or_get_refund(
                        payment_intent_id=pi_id,
                        amount_cents=amount_cents,
                        status=str(rule.get("remote_status", "succeeded")),
                        idempotency_key=idem_key,
                        metadata_idem_key=meta_idem,
                        system_reason=system_reason,
                    )
                if action == "timeout":
                    time.sleep(float(rule.get("delay_seconds", 2.5)))
                    self._send_json(
                        504, {"error": {"message": "Mock Stripe refund timeout"}}
                    )
                    return
                if action == "http_503":
                    self._send_json(
                        503, {"error": {"message": "Mock Stripe refund unavailable"}}
                    )
                    return
                if action in ("reject_400", "reject_402"):
                    status_code = 400 if action == "reject_400" else 402
                    self._send_json(
                        status_code,
                        {
                            "error": {
                                "code": rule.get("code", "charge_already_refunded"),
                                "message": rule.get(
                                    "message",
                                    "Mock Stripe rejected the refund request.",
                                ),
                            }
                        },
                    )
                    return
                if action == "amount_mismatch":
                    delta_cents = int(rule.get("amount_delta_cents", -100))
                    refund = STATE.create_or_get_refund(
                        payment_intent_id=pi_id,
                        amount_cents=max(1, amount_cents + delta_cents),
                        status=str(rule.get("status", "succeeded")),
                        idempotency_key=idem_key,
                        metadata_idem_key=meta_idem,
                        system_reason=system_reason,
                    )
                    self._send_json(200, refund)
                    return
                if action == "pending":
                    refund = STATE.create_or_get_refund(
                        payment_intent_id=pi_id,
                        amount_cents=amount_cents,
                        status="pending",
                        idempotency_key=idem_key,
                        metadata_idem_key=meta_idem,
                        system_reason=system_reason,
                    )
                    self._send_json(200, refund)
                    return
                if action == "failed":
                    refund = STATE.create_or_get_refund(
                        payment_intent_id=pi_id,
                        amount_cents=amount_cents,
                        status="failed",
                        idempotency_key=idem_key,
                        metadata_idem_key=meta_idem,
                        system_reason=system_reason,
                    )
                    self._send_json(200, refund)
                    return

            refund = STATE.create_or_get_refund(
                payment_intent_id=pi_id,
                amount_cents=amount_cents,
                status="succeeded",
                idempotency_key=idem_key,
                metadata_idem_key=meta_idem,
                system_reason=system_reason,
            )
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
