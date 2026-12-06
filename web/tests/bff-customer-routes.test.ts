import { describe, expect, it, vi } from "vitest";
import { DEFAULT_REFRESH_TTL_SECONDS, sealSessionCookie } from "@/lib/auth/session";
import {
  handleCustomerAddressCreatePost,
  handleCustomerAddressDelete,
  handleCustomerAddressPatch,
  handleCustomerAddressesGet,
  handleCustomerProfileGet,
  handleCustomerProfilePatch,
} from "@/lib/customers/bff-handlers";

const CUSTOMER_ID = "77777777-7777-4777-8777-777777777777";
const USER_ID = "88888888-8888-4888-8888-888888888888";
const ADDRESS_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";

const SAMPLE_PROFILE = {
  id: CUSTOMER_ID,
  user_id: USER_ID,
  email: "shopper@example.ie",
  first_name: "Aoife",
  last_name: "Byrne",
  phone: "+353871234567",
  default_substitution_pref: "ALLOW_SIMILAR",
  marketing_opt_in: false,
  anonymized_at: null,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};

const SAMPLE_ADDRESS = {
  id: ADDRESS_ID,
  customer_id: CUSTOMER_ID,
  label: "Home",
  line_1: "12 Grafton Street",
  line_2: null,
  city: "Dublin 2",
  county: "Dublin",
  eircode: "D02 X285",
  delivery_notes: "Ring doorbell",
  is_default: true,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("customer profile and address BFF handlers", () => {
  const nowSec = 1_700_000_000;
  const validCookie = sealSessionCookie({
    at: "cust-at",
    rt: "cust-rt",
    exp: nowSec + 600,
    rexp: nowSec + DEFAULT_REFRESH_TTL_SECONDS,
  });

  it("rejects unauthenticated requests and cross-origin mutations", async () => {
    const unauth = await handleCustomerProfileGet(undefined, { isProduction: false });
    expect(unauth.status).toBe(401);

    const csrfProfile = await handleCustomerProfilePatch(
      new Request("http://localhost:3000/api/customer/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "https://evil.example" },
        body: JSON.stringify({ first_name: "Maeve" }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfProfile.status).toBe(403);

    const csrfAddress = await handleCustomerAddressDelete(
      new Request(`http://localhost:3000/api/customer/addresses/${ADDRESS_ID}`, {
        method: "DELETE",
        headers: { Origin: "https://evil.example" },
      }),
      ADDRESS_ID,
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(csrfAddress.status).toBe(403);
  });

  it("reads and updates customer profile and validates empty updates", async () => {
    const emptyPatch = await handleCustomerProfilePatch(
      new Request("http://localhost:3000/api/customer/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({}),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(emptyPatch.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_PROFILE))
      .mockResolvedValueOnce(makeJsonResponse({ ...SAMPLE_PROFILE, first_name: "Maeve" }));

    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const getResp = await handleCustomerProfileGet(validCookie, deps);
    expect(getResp.status).toBe(200);
    const getText = await getResp.text();
    expect(getText).not.toContain("cust-at");
    expect(JSON.parse(getText).first_name).toBe("Aoife");

    const patchResp = await handleCustomerProfilePatch(
      new Request("http://localhost:3000/api/customer/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ first_name: "  Maeve  ", default_substitution_pref: "REFUND" }),
      }),
      validCookie,
      deps,
    );
    expect(patchResp.status).toBe(200);
    expect((await patchResp.json()) as { first_name: string }).toMatchObject({
      first_name: "Maeve",
    });

    const patchReq = fetchMock.mock.calls[1]?.[0] as Request;
    expect(patchReq.url).toBe("http://api.test/api/v1/customers/me");
    expect(patchReq.headers.get("Authorization")).toBe("Bearer cust-at");
    expect(await patchReq.json()).toEqual({
      first_name: "Maeve",
      default_substitution_pref: "REFUND",
    });
  });

  it("lists, creates, updates, and deletes customer addresses cleanly", async () => {
    const badUuidPatch = await handleCustomerAddressPatch(
      new Request("http://localhost:3000/api/customer/addresses/not-a-uuid", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ label: "Work" }),
      }),
      "not-a-uuid",
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(badUuidPatch.status).toBe(400);

    const badCreate = await handleCustomerAddressCreatePost(
      new Request("http://localhost:3000/api/customer/addresses", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ label: "Home" }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(badCreate.status).toBe(422);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeJsonResponse([SAMPLE_ADDRESS]))
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_ADDRESS, 201))
      .mockResolvedValueOnce(makeJsonResponse({ ...SAMPLE_ADDRESS, label: "Work" }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));

    const deps = {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    };

    const listResp = await handleCustomerAddressesGet(validCookie, deps);
    expect(listResp.status).toBe(200);
    expect(await listResp.json()).toHaveLength(1);

    const createResp = await handleCustomerAddressCreatePost(
      new Request("http://localhost:3000/api/customer/addresses", {
        method: "POST",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({
          label: "Home",
          line_1: "12 Grafton Street",
          city: "Dublin 2",
          county: "Dublin",
          eircode: "D02 X285",
          delivery_notes: "Ring doorbell",
          is_default: true,
        }),
      }),
      validCookie,
      deps,
    );
    expect(createResp.status).toBe(201);

    const patchResp = await handleCustomerAddressPatch(
      new Request(`http://localhost:3000/api/customer/addresses/${ADDRESS_ID}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ label: "Work", is_default: false }),
      }),
      ADDRESS_ID,
      validCookie,
      deps,
    );
    expect(patchResp.status).toBe(200);
    expect((await patchResp.json()) as { label: string }).toMatchObject({ label: "Work" });

    const delResp = await handleCustomerAddressDelete(
      new Request(`http://localhost:3000/api/customer/addresses/${ADDRESS_ID}`, {
        method: "DELETE",
        headers: { Origin: "http://localhost:3000" },
      }),
      ADDRESS_ID,
      validCookie,
      deps,
    );
    expect(delResp.status).toBe(204);
  });

  it("rotates expired access token transparently via withCustomerSession on profile fetch", async () => {
    const expiredCookie = sealSessionCookie({
      at: "old-at",
      rt: "old-rt",
      exp: nowSec - 10,
      rexp: nowSec + 300,
    });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          access_token: "fresh-at",
          refresh_token: "fresh-rt",
          token_type: "bearer",
          expires_in: 900,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          id: USER_ID,
          email: "shopper@example.ie",
          role: "CUSTOMER",
          is_active: true,
          email_verified_at: null,
          created_at: "2026-12-01T10:00:00Z",
        }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_PROFILE))
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_PROFILE));

    const resp = await handleCustomerProfileGet(expiredCookie, {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
      isProduction: false,
      nowMs: nowSec * 1000,
    });

    expect(resp.status).toBe(200);
    expect(resp.headers.get("Set-Cookie")).toContain("grocery_customer_session=");
    const text = await resp.text();
    expect(text).not.toContain("fresh-at");
    expect(text).not.toContain("fresh-rt");
  });

  it("normalizes Irish phone numbers and rejects malformed phones on profile patch", async () => {
    const badPhone = await handleCustomerProfilePatch(
      new Request("http://localhost:3000/api/customer/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ phone: "abcde" }),
      }),
      validCookie,
      { isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(badPhone.status).toBe(422);

    const fetchMock = vi.fn().mockResolvedValueOnce(makeJsonResponse(SAMPLE_PROFILE));
    const okPatch = await handleCustomerProfilePatch(
      new Request("http://localhost:3000/api/customer/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Origin: "http://localhost:3000" },
        body: JSON.stringify({ phone: "087 123 4567" }),
      }),
      validCookie,
      { apiBaseUrl: "http://api.test", fetch: fetchMock, isProduction: false, nowMs: nowSec * 1000 },
    );
    expect(okPatch.status).toBe(200);
    const forwardedReq = fetchMock.mock.calls[0]?.[0] as Request;
    const forwardedBody = (await forwardedReq.clone().json()) as { phone: string };
    expect(forwardedBody.phone).toBe("+353871234567");
  });
});
