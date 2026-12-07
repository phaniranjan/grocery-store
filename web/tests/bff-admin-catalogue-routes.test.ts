import { describe, expect, it, vi } from "vitest";
import {
  handleAdminCategoriesGet,
  handleAdminCategoryCreatePost,
  handleAdminCategoryDelete,
  handleAdminCategoryUpdatePatch,
  handleAdminProductCreatePost,
  handleAdminProductImageDelete,
  handleAdminProductImagePost,
  handleAdminProductPricePut,
  handleAdminProductsGet,
  handleAdminProductUpdatePatch,
  handleAdminTaxCategoriesGet,
  handleAdminTaxCategoryCreatePost,
  handleAdminTaxCategoryUpdatePatch,
  handlePublicMediaGet,
} from "@/lib/admin-catalogue/bff-handlers";
import type { UserRole } from "@/lib/auth/roles";
import { sealSessionCookie } from "@/lib/auth/session";

const TEST_KEYRING = {
  activeVersion: "v1",
  keys: { v1: "test-web-session-secret-at-least-32-chars!!" },
};

const NOW_MS = 1_800_000_000_000;
const UUID_1 = "11111111-1111-1111-1111-111111111111";
const UUID_2 = "22222222-2222-2222-2222-222222222222";

function makeCookie(role: UserRole = "STORE_MANAGER"): string {
  const nowSec = Math.floor(NOW_MS / 1000);
  return sealSessionCookie(
    {
      at: "valid-token",
      rt: "valid-refresh",
      exp: nowSec + 600,
      rexp: nowSec + 3600,
      role,
    },
    { keyring: TEST_KEYRING },
  );
}

function sameOriginHeaders(contentType = "application/json"): Record<string, string> {
  return {
    "Content-Type": contentType,
    Origin: "http://localhost:3000",
    Host: "localhost:3000",
  };
}

describe("Admin catalogue, VAT, and media BFF handlers", () => {
  it("independently rejects PICKER_STAFF on manager catalogue routes and STORE_MANAGER on VAT definition writes", async () => {
    const pickerCookie = makeCookie("PICKER_STAFF");
    const managerCookie = makeCookie("STORE_MANAGER");
    const fetchMock = vi.fn<typeof fetch>();
    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    };

    const pickerCats = await handleAdminCategoriesGet(pickerCookie, deps);
    expect(pickerCats.status).toBe(403);

    const pickerProds = await handleAdminProductsGet(
      new Request("http://localhost:3000/api/admin/catalogue/products"),
      pickerCookie,
      deps,
    );
    expect(pickerProds.status).toBe(403);

    const pickerPrice = await handleAdminProductPricePut(
      new Request(`http://localhost:3000/api/admin/catalogue/products/${UUID_1}/price`, {
        method: "PUT",
        headers: sameOriginHeaders(),
        body: JSON.stringify({
          unit_price_incl_vat: "2.50",
          deposit_amount_eur: "0.00",
          tax_category_id: UUID_2,
        }),
      }),
      UUID_1,
      pickerCookie,
      deps,
    );
    expect(pickerPrice.status).toBe(403);

    // STORE_MANAGER cannot create or edit VAT categories (ADMIN only)
    const managerVatCreate = await handleAdminTaxCategoryCreatePost(
      new Request("http://localhost:3000/api/admin/tax-categories", {
        method: "POST",
        headers: sameOriginHeaders(),
        body: JSON.stringify({ code: "TEST_VAT", name: "Test", rate: "0.1350" }),
      }),
      managerCookie,
      deps,
    );
    expect(managerVatCreate.status).toBe(403);
    expect(managerVatCreate.headers.get("Set-Cookie")).toBeNull();

    const managerVatPatch = await handleAdminTaxCategoryUpdatePatch(
      new Request(`http://localhost:3000/api/admin/tax-categories/${UUID_1}`, {
        method: "PATCH",
        headers: sameOriginHeaders(),
        body: JSON.stringify({ name: "Updated" }),
      }),
      UUID_1,
      managerCookie,
      deps,
    );
    expect(managerVatPatch.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards category, product, price/VAT, and ADMIN tax-category mutations with Bearer auth", async () => {
    const adminCookie = makeCookie("ADMIN");
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(JSON.stringify([{ id: UUID_1 }]), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: UUID_1, name: "Bakery" }), { status: 201 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: UUID_1, is_active: false }), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }), {
          status: 200,
        }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: UUID_2 }), { status: 201 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: UUID_2, is_active: false }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: UUID_2, unit_price_incl_vat: "4.50" }), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify([{ id: UUID_1 }]), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: UUID_1 }), { status: 201 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: UUID_1, rate: "0.1350" }), { status: 200 }),
      );

    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    };

    expect((await handleAdminCategoriesGet(adminCookie, deps)).status).toBe(200);
    expect(
      (
        await handleAdminCategoryCreatePost(
          new Request("http://localhost:3000/api/admin/catalogue/categories", {
            method: "POST",
            headers: sameOriginHeaders(),
            body: JSON.stringify({ name: "Bakery" }),
          }),
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(201);
    expect(
      (
        await handleAdminCategoryUpdatePatch(
          new Request(`http://localhost:3000/api/admin/catalogue/categories/${UUID_1}`, {
            method: "PATCH",
            headers: sameOriginHeaders(),
            body: JSON.stringify({ is_active: false }),
          }),
          UUID_1,
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(200);
    expect(
      (
        await handleAdminCategoryDelete(
          new Request(`http://localhost:3000/api/admin/catalogue/categories/${UUID_1}`, {
            method: "DELETE",
            headers: sameOriginHeaders(),
          }),
          UUID_1,
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(204);

    const prodsGet = await handleAdminProductsGet(
      new Request("http://localhost:3000/api/admin/catalogue/products?q=loaf&is_active=false"),
      adminCookie,
      deps,
    );
    expect(prodsGet.status).toBe(200);
    const getProdUrl = (fetchMock.mock.calls[4]?.[0] as Request).url;
    expect(getProdUrl).toContain("q=loaf");
    expect(getProdUrl).toContain("is_active=false");

    expect(
      (
        await handleAdminProductCreatePost(
          new Request("http://localhost:3000/api/admin/catalogue/products", {
            method: "POST",
            headers: sameOriginHeaders(),
            body: JSON.stringify({ sku: "LOAF-1", name: "Loaf" }),
          }),
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(201);

    expect(
      (
        await handleAdminProductUpdatePatch(
          new Request(`http://localhost:3000/api/admin/catalogue/products/${UUID_2}`, {
            method: "PATCH",
            headers: sameOriginHeaders(),
            body: JSON.stringify({ is_active: false }),
          }),
          UUID_2,
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(200);

    expect(
      (
        await handleAdminProductPricePut(
          new Request(`http://localhost:3000/api/admin/catalogue/products/${UUID_2}/price`, {
            method: "PUT",
            headers: sameOriginHeaders(),
            body: JSON.stringify({
              unit_price_incl_vat: "4.50",
              deposit_amount_eur: "0.00",
              tax_category_id: UUID_1,
            }),
          }),
          UUID_2,
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(200);

    expect(
      (
        await handleAdminTaxCategoriesGet(
          new Request("http://localhost:3000/api/admin/tax-categories"),
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(200);
    expect(
      (
        await handleAdminTaxCategoryCreatePost(
          new Request("http://localhost:3000/api/admin/tax-categories", {
            method: "POST",
            headers: sameOriginHeaders(),
            body: JSON.stringify({ code: "SECOND", name: "Second", rate: "0.0900" }),
          }),
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(201);
    expect(
      (
        await handleAdminTaxCategoryUpdatePatch(
          new Request(`http://localhost:3000/api/admin/tax-categories/${UUID_1}`, {
            method: "PATCH",
            headers: sameOriginHeaders(),
            body: JSON.stringify({ rate: "0.1350" }),
          }),
          UUID_1,
          adminCookie,
          deps,
        )
      ).status,
    ).toBe(200);
  });

  it("validates image multipart uploads, forwards deletions, and proxies public media securely", async () => {
    const managerCookie = makeCookie("STORE_MANAGER");
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ id: UUID_1, image_url: `/api/media/products/${UUID_1}/abc.png` }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: UUID_1, image_url: null }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(new Uint8Array([0x89, 0x50, 0x4e, 0x47]), {
          status: 200,
          headers: { "Content-Type": "image/png" },
        }),
      );

    const deps = {
      apiBaseUrl: "http://localhost:8000",
      fetch: fetchMock,
      keyring: TEST_KEYRING,
      isProduction: false,
      nowMs: NOW_MS,
    };

    // Empty file rejected before hitting backend
    const emptyForm = new FormData();
    emptyForm.append("file", new Blob([], { type: "image/png" }), "empty.png");
    const emptyReq = new Request(
      `http://localhost:3000/api/admin/catalogue/products/${UUID_1}/image`,
      { method: "POST", headers: { Origin: "http://localhost:3000", Host: "localhost:3000" } },
    );
    Object.defineProperty(emptyReq, "formData", { value: async () => emptyForm });
    expect((await handleAdminProductImagePost(emptyReq, UUID_1, managerCookie, deps)).status).toBe(
      422,
    );

    // Unsupported MIME type rejected before hitting backend
    const svgForm = new FormData();
    svgForm.append("file", new Blob(["<svg/>"], { type: "image/svg+xml" }), "bad.svg");
    const svgReq = new Request(
      `http://localhost:3000/api/admin/catalogue/products/${UUID_1}/image`,
      { method: "POST", headers: { Origin: "http://localhost:3000", Host: "localhost:3000" } },
    );
    Object.defineProperty(svgReq, "formData", { value: async () => svgForm });
    expect((await handleAdminProductImagePost(svgReq, UUID_1, managerCookie, deps)).status).toBe(
      422,
    );
    expect(fetchMock).not.toHaveBeenCalled();

    // Valid PNG upload
    const okForm = new FormData();
    okForm.append(
      "file",
      new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], { type: "image/png" }),
      "milk.png",
    );
    const okReq = new Request(
      `http://localhost:3000/api/admin/catalogue/products/${UUID_1}/image`,
      { method: "POST", headers: { Origin: "http://localhost:3000", Host: "localhost:3000" } },
    );
    Object.defineProperty(okReq, "formData", { value: async () => okForm });
    const uploadResp = await handleAdminProductImagePost(okReq, UUID_1, managerCookie, deps);
    expect(uploadResp.status).toBe(200);

    // Delete image
    const delResp = await handleAdminProductImageDelete(
      new Request(`http://localhost:3000/api/admin/catalogue/products/${UUID_1}/image`, {
        method: "DELETE",
        headers: { Origin: "http://localhost:3000", Host: "localhost:3000" },
      }),
      UUID_1,
      managerCookie,
      deps,
    );
    expect(delResp.status).toBe(200);

    // Traversal rejected on public media proxy
    const badMedia = await handlePublicMediaGet(["..", "..", "etc", "passwd"], deps);
    expect(badMedia.status).toBe(404);

    // Valid media proxy streams image cleanly with nosniff
    const hex32 = "0123456789abcdef0123456789abcdef";
    const okMedia = await handlePublicMediaGet(["products", UUID_1, `${hex32}.png`], deps);
    expect(okMedia.status).toBe(200);
    expect(okMedia.headers.get("Content-Type")).toBe("image/png");
    expect(okMedia.headers.get("X-Content-Type-Options")).toBe("nosniff");
  });
});
