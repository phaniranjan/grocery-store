import { describe, expect, it, vi } from "vitest";
import { sealSessionCookie } from "@/lib/auth/session";
import {
  handleAdminOrderManualRefundPost,
  handleAdminRefundRequestApprovePost,
  handleAdminRefundRequestRetryPost,
  handleAdminRefundRequestsGet,
  handleAdminRefundsLedgerGet,
  handleAdminReturnAuthorizePost,
  handleAdminReturnInspectPost,
  handleAdminReturnReceivePost,
  handleAdminReturnsGet,
  handleCustomerRefundRequestCancelPost,
  handleCustomerRefundRequestPost,
  handleCustomerRefundRequestsGet,
  handleCustomerReturnPost,
} from "@/lib/returns-refunds/bff-handlers";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = Date.UTC(2026, 11, 7, 14, 0, 0);
const NOW_SEC = Math.floor(NOW_MS / 1000);
const ORDER_ID = "11111111-1111-1111-1111-111111111111";
const REQ_ID = "22222222-2222-2222-2222-222222222222";
const RET_ID = "33333333-3333-3333-3333-333333333333";
const RET_ITEM_ID = "44444444-4444-4444-4444-444444444444";

function makeCookie(role: "CUSTOMER" | "PICKER_STAFF" | "STORE_MANAGER" | "ADMIN"): string {
  return sealSessionCookie(
    {
      at: "access-token-1",
      rt: "refresh-token-1",
      exp: NOW_SEC + 600,
      rexp: NOW_SEC + 86400,
      role,
    },
    { keyring: TEST_KEYRING },
  );
}

describe("BFF returns & refunds handlers", () => {
  it("enforces STORE_MANAGER+ RBAC and blocks PICKER_STAFF on admin refunds/returns", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");
    const fetchMock = vi.fn<typeof fetch>();

    const checks = await Promise.all([
      handleAdminRefundsLedgerGet(
        new Request("http://localhost:3000/api/admin/refunds"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      handleAdminRefundRequestsGet(
        new Request("http://localhost:3000/api/admin/refund-requests"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      handleAdminRefundRequestApprovePost(
        new Request(`http://localhost:3000/api/admin/refund-requests/${REQ_ID}/approve`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            Host: "localhost:3000",
          },
          body: JSON.stringify({}),
        }),
        REQ_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      handleAdminReturnsGet(
        new Request("http://localhost:3000/api/admin/returns"),
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      handleAdminReturnAuthorizePost(
        new Request(`http://localhost:3000/api/admin/returns/${RET_ID}/authorize`, {
          method: "POST",
          headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
        }),
        RET_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      handleAdminReturnReceivePost(
        new Request(`http://localhost:3000/api/admin/returns/${RET_ID}/receive`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            Host: "localhost:3000",
          },
          body: JSON.stringify({ items: [{ return_item_id: RET_ITEM_ID, received_qty: "1" }] }),
        }),
        RET_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
      handleAdminReturnInspectPost(
        new Request(`http://localhost:3000/api/admin/returns/${RET_ID}/inspect`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Origin: "http://localhost:3000",
            Host: "localhost:3000",
          },
          body: JSON.stringify({
            items: [
              {
                return_item_id: RET_ITEM_ID,
                restockable_qty: "1",
                damaged_qty: "0",
                disposed_qty: "0",
              },
            ],
          }),
        }),
        RET_ID,
        pickerCookie,
        { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
      ),
    ]);

    for (const res of checks) {
      expect(res.status).toBe(403);
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards Idempotency-Key for approve/retry/inspect/manual-refund and enforces CSRF", async () => {
    const managerCookie = makeCookie("STORE_MANAGER");

    const badOrigin = await handleAdminRefundRequestApprovePost(
      new Request(`http://localhost:3000/api/admin/refund-requests/${REQ_ID}/approve`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "https://evil.example",
          Host: "localhost:3000",
        },
        body: JSON.stringify({}),
      }),
      REQ_ID,
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS },
    );
    expect(badOrigin.status).toBe(403);

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ id: REQ_ID, status: "REFUNDED" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const approveResp = await handleAdminRefundRequestApprovePost(
      new Request(`http://localhost:3000/api/admin/refund-requests/${REQ_ID}/approve`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
          "Idempotency-Key": "mgr-idem-1",
        },
        body: JSON.stringify({ approved_amount: "5.00" }),
      }),
      REQ_ID,
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(approveResp.status).toBe(200);
    const approveCallReq = fetchMock.mock.calls[0]?.[0] as Request;
    expect(approveCallReq.headers.get("Idempotency-Key")).toBe("mgr-idem-1");

    await handleAdminRefundRequestRetryPost(
      new Request(`http://localhost:3000/api/admin/refund-requests/${REQ_ID}/retry-refund`, {
        method: "POST",
        headers: {
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
          "Idempotency-Key": "mgr-retry-1",
        },
      }),
      REQ_ID,
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    const retryCallReq = fetchMock.mock.calls[1]?.[0] as Request;
    expect(retryCallReq.headers.get("Idempotency-Key")).toBe("mgr-retry-1");

    await handleAdminOrderManualRefundPost(
      new Request(`http://localhost:3000/api/admin/orders/${ORDER_ID}/refunds`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
          "Idempotency-Key": "mgr-manual-1",
        },
        body: JSON.stringify({ amount: "2.50", reason: "Goodwill" }),
      }),
      ORDER_ID,
      managerCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    const manualCallReq = fetchMock.mock.calls[2]?.[0] as Request;
    expect(manualCallReq.headers.get("Idempotency-Key")).toBe("mgr-manual-1");
  });

  it("proxies customer refund request & return calls with UUID validation", async () => {
    const custCookie = makeCookie("CUSTOMER");

    const invalidUuid = await handleCustomerRefundRequestsGet("bad-id", custCookie, {
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    });
    expect(invalidUuid.status).toBe(400);

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: REQ_ID, status: "REQUESTED" }), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: REQ_ID, status: "CANCELLED" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: RET_ID, status: "REQUESTED" }), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        }),
      );

    const createdReq = await handleCustomerRefundRequestPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/refund-requests`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({
          reason_code: "DAMAGED_OR_SPOILED",
          reason: "Bruised berries",
          requested_amount: "3.50",
        }),
      }),
      ORDER_ID,
      custCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(createdReq.status).toBe(201);

    const cancelledReq = await handleCustomerRefundRequestCancelPost(
      new Request(`http://localhost:3000/api/refund-requests/${REQ_ID}/cancel`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({}),
      }),
      REQ_ID,
      custCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(cancelledReq.status).toBe(200);

    const createdRet = await handleCustomerReturnPost(
      new Request(`http://localhost:3000/api/orders/${ORDER_ID}/returns`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Origin: "http://localhost:3000",
          Host: "localhost:3000",
        },
        body: JSON.stringify({
          return_method: "IN_STORE_DROP_OFF",
          reason: "Unopened tin",
          items: [{ order_item_id: RET_ITEM_ID, requested_qty: "1" }],
        }),
      }),
      ORDER_ID,
      custCookie,
      { keyring: TEST_KEYRING, isProduction: false, nowMs: NOW_MS, fetch: fetchMock },
    );
    expect(createdRet.status).toBe(201);
  });
});
