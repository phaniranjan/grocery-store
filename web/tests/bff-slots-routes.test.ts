import { describe, expect, it, vi } from "vitest";
import {
  handleSlotServiceabilityGet,
  handleSlotsGet,
} from "@/lib/slots/bff-handlers";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("slots and serviceability BFF handlers", () => {
  it("validates query parameters and forwards slots queries cleanly", async () => {
    const badType = await handleSlotsGet(
      new Request("http://localhost:3000/api/slots?type=DRONE"),
    );
    expect(badType.status).toBe(422);

    const badDate = await handleSlotsGet(
      new Request("http://localhost:3000/api/slots?from=not-a-date"),
    );
    expect(badDate.status).toBe(422);

    const badSubtotal = await handleSlotServiceabilityGet(
      new Request("http://localhost:3000/api/slots/serviceability?type=DELIVERY&merchandise_subtotal_incl_vat=-5"),
    );
    expect(badSubtotal.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          items: [
            {
              id: "11111111-1111-4111-8111-111111111111",
              slot_type: "DELIVERY",
              slot_date: "2026-12-06",
              starts_at: "2026-12-06T09:00:00Z",
              ends_at: "2026-12-06T11:00:00Z",
              cutoff_at: "2026-12-06T07:00:00Z",
              max_orders: 12,
              reserved_count: 1,
              remaining_capacity: 11,
              is_blocked: false,
              is_open: true,
            },
          ],
          total: 1,
          quote: null,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          slot_type: "DELIVERY",
          serviceable: true,
          reason_code: null,
          message: null,
          normalized_eircode: "D02 X285",
          matched_prefix: "D02",
          merchandise_subtotal_incl_vat: "25.00",
          fee_incl_vat: "4.50",
          min_order_eur: "15.00",
          meets_min_order: true,
          free_delivery_threshold_eur: "50.00",
          free_delivery_applied: false,
        }),
      );

    const slotsResp = await handleSlotsGet(
      new Request(
        "http://localhost:3000/api/slots?type=DELIVERY&from=2026-12-06&to=2026-12-08&eircode=D02%20X285&merchandise_subtotal_incl_vat=25.00",
      ),
      { apiBaseUrl: "http://api.test", fetch: fetchMock },
    );
    expect(slotsResp.status).toBe(200);
    expect(slotsResp.headers.get("Cache-Control")).toBe("no-store");
    const slotsUrl = new URL((fetchMock.mock.calls[0]?.[0] as Request).url);
    expect(slotsUrl.pathname).toBe("/api/v1/slots");
    expect(slotsUrl.searchParams.get("type")).toBe("DELIVERY");
    expect(slotsUrl.searchParams.get("from")).toBe("2026-12-06");
    expect(slotsUrl.searchParams.get("eircode")).toBe("D02 X285");

    const servResp = await handleSlotServiceabilityGet(
      new Request(
        "http://localhost:3000/api/slots/serviceability?type=DELIVERY&eircode=D02%20X285&merchandise_subtotal_incl_vat=25.00",
      ),
      { apiBaseUrl: "http://api.test", fetch: fetchMock },
    );
    expect(servResp.status).toBe(200);
    expect((await servResp.json()) as { serviceable: boolean }).toMatchObject({
      serviceable: true,
    });
  });

  it("maps backend network errors to 503 for slots endpoints", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("ECONNREFUSED"));
    const resp = await handleSlotsGet(
      new Request("http://localhost:3000/api/slots?type=COLLECTION"),
      { apiBaseUrl: "http://api.test", fetch: fetchMock },
    );
    expect(resp.status).toBe(503);
    expect((await resp.json()) as { error: { code: string } }).toMatchObject({
      error: { code: "NETWORK_ERROR" },
    });
  });
});
