import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AdminCataloguePage from "@/app/(admin)/admin/catalogue/page";
import { AdminCatalogueWorkspace } from "@/components/admin/catalogue/admin-catalogue-workspace";
import type {
  CategoryTreeNode,
  ProductResponse,
  TaxCategoryResponse,
} from "@/lib/admin-catalogue/types";
import type { AuthenticatedUser } from "@/lib/auth/roles";

const redirectMock = vi.fn((target: string) => {
  throw new Error(`NEXT_REDIRECT:${target}`);
});
const replaceMock = vi.fn();
const pushMock = vi.fn();
const refreshMock = vi.fn();
const getAdminSessionUserMock = vi.fn();

vi.mock("next/navigation", () => ({
  redirect: (target: string) => redirectMock(target),
  usePathname: () => "/admin/catalogue",
  useRouter: () => ({
    push: pushMock,
    replace: replaceMock,
    refresh: refreshMock,
  }),
}));

vi.mock("@/lib/auth/server-session", () => ({
  getAdminSessionUser: (options?: unknown) => getAdminSessionUserMock(options),
}));

const MANAGER_USER: AuthenticatedUser = {
  id: "33333333-3333-3333-3333-333333333333",
  email: "manager@grocerystore.ie",
  role: "STORE_MANAGER",
  is_active: true,
  email_verified_at: null,
  created_at: "2026-12-03T10:00:00Z",
};

const ADMIN_USER: AuthenticatedUser = {
  ...MANAGER_USER,
  id: "44444444-4444-4444-4444-444444444444",
  email: "admin@grocerystore.ie",
  role: "ADMIN",
};

const ZERO_TAX: TaxCategoryResponse = {
  id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  code: "ZERO_0",
  name: "Zero VAT",
  rate: "0.0000",
  is_active: true,
};

const STD_TAX: TaxCategoryResponse = {
  id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
  code: "STANDARD_23",
  name: "Standard 23%",
  rate: "0.2300",
  is_active: true,
};

const DAIRY_CAT: CategoryTreeNode = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  parent_id: null,
  name: "Dairy & Eggs",
  slug: "dairy-eggs",
  image_url: null,
  sort_order: 1,
  is_active: true,
  created_at: "2026-12-03T10:00:00Z",
  children: [],
};

const MILK_PRODUCT: ProductResponse = {
  id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
  category_id: DAIRY_CAT.id,
  tax_category_id: ZERO_TAX.id,
  tax_category: { id: ZERO_TAX.id, code: ZERO_TAX.code, name: ZERO_TAX.name, rate: ZERO_TAX.rate },
  sku: "IE-DAIRY-001",
  barcode: null,
  name: "Whole Milk 2L",
  slug: "whole-milk-2l",
  brand: "Glenisk",
  description: "Organic Irish milk",
  pricing_unit: "UNIT",
  unit_display_label: "2L",
  estimated_weight_grams: null,
  unit_price_incl_vat: "2.45",
  compare_at_price: null,
  deposit_amount_eur: "0.00",
  allergens: ["Milk"],
  dietary_tags: ["organic"],
  image_url: "/images/products/organic-irish-whole-milk-2l.webp",
  is_age_restricted: false,
  is_active: true,
  available_qty: "12.000",
  in_stock: true,
  low_stock: false,
  created_at: "2026-12-03T10:00:00Z",
  updated_at: "2026-12-03T10:00:00Z",
};

describe("AdminCataloguePage and AdminCatalogueWorkspace", () => {
  beforeEach(() => {
    redirectMock.mockClear();
    replaceMock.mockReset();
    getAdminSessionUserMock.mockReset();
    vi.restoreAllMocks();
  });

  it("enforces manager RBAC on AdminCataloguePage", async () => {
    getAdminSessionUserMock.mockResolvedValueOnce({ status: "unauthenticated" });
    await expect(AdminCataloguePage()).rejects.toThrow(
      "NEXT_REDIRECT:/admin/login?next=%2Fadmin%2Fcatalogue",
    );

    getAdminSessionUserMock.mockResolvedValueOnce({
      status: "forbidden",
      reason: "insufficient_role",
      user: { ...MANAGER_USER, role: "PICKER_STAFF" },
    });
    const deniedUi = await AdminCataloguePage();
    render(deniedUi);
    expect(screen.getByRole("heading", { name: /access denied/i })).toBeInTheDocument();
  });

  it("creates products, edits price and VAT category, toggles visibility, and uploads/deletes product images", async () => {
    const user = userEvent.setup();
    const createdProduct: ProductResponse = {
      ...MILK_PRODUCT,
      id: "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
      sku: "NEW-DRINK-1",
      name: "Sparkling Berry Drink",
      slug: "sparkling-berry-drink",
      unit_display_label: "500ml",
      unit_price_incl_vat: "1.80",
      deposit_amount_eur: "0.15",
      image_url: null,
    };
    const uploadedProduct: ProductResponse = {
      ...createdProduct,
      image_url: `/api/media/products/${createdProduct.id}/abcd1234abcd1234abcd1234abcd1234.png`,
    };
    const deletedImgProduct: ProductResponse = {
      ...createdProduct,
      image_url: null,
    };
    const hiddenMilk: ProductResponse = { ...MILK_PRODUCT, is_active: false };
    const repricedMilk: ProductResponse = {
      ...MILK_PRODUCT,
      unit_price_incl_vat: "2.95",
      tax_category_id: STD_TAX.id,
      tax_category: { id: STD_TAX.id, code: STD_TAX.code, name: STD_TAX.name, rate: STD_TAX.rate },
    };

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/api/admin/catalogue/categories") && method === "GET") {
        return new Response(JSON.stringify([DAIRY_CAT]), { status: 200 });
      }
      if (url.includes("/api/admin/tax-categories") && method === "GET") {
        return new Response(JSON.stringify([ZERO_TAX, STD_TAX]), { status: 200 });
      }
      if (url.includes("/api/admin/catalogue/products?") && method === "GET") {
        return new Response(
          JSON.stringify({ items: [MILK_PRODUCT], total: 1, limit: 20, offset: 0 }),
          { status: 200 },
        );
      }
      if (url === "/api/admin/catalogue/products" && method === "POST") {
        return new Response(JSON.stringify(createdProduct), { status: 201 });
      }
      if (url.endsWith(`/api/admin/catalogue/products/${MILK_PRODUCT.id}/price`) && method === "PUT") {
        return new Response(JSON.stringify(repricedMilk), { status: 200 });
      }
      if (url.endsWith(`/api/admin/catalogue/products/${MILK_PRODUCT.id}`) && method === "PATCH") {
        return new Response(JSON.stringify(hiddenMilk), { status: 200 });
      }
      if (url.endsWith(`/api/admin/catalogue/products/${createdProduct.id}/image`) && method === "POST") {
        return new Response(JSON.stringify(uploadedProduct), { status: 200 });
      }
      if (url.endsWith(`/api/admin/catalogue/products/${createdProduct.id}/image`) && method === "DELETE") {
        return new Response(JSON.stringify(deletedImgProduct), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    });

    render(<AdminCatalogueWorkspace user={MANAGER_USER} />);
    expect(await screen.findByText("Whole Milk 2L")).toBeInTheDocument();

    // Create product
    await user.click(screen.getByRole("button", { name: /new product/i }));
    const createDialog = screen.getByRole("dialog", { name: /create product/i });
    await user.type(within(createDialog).getByLabelText(/product name/i), "Sparkling Berry Drink");
    await user.type(within(createDialog).getByLabelText(/^sku/i), "NEW-DRINK-1");
    await user.type(within(createDialog).getByLabelText(/unit label/i), "500ml");
    await user.type(within(createDialog).getByLabelText(/retail price/i), "1.80");
    await user.click(within(createDialog).getByRole("button", { name: /save product/i }));

    expect(await screen.findByText("Sparkling Berry Drink")).toBeInTheDocument();

    // Update price and VAT category on Whole Milk 2L
    const milkRow = screen.getByText("Whole Milk 2L").closest("tr")!;
    await user.click(within(milkRow).getByRole("button", { name: /price & vat/i }));
    const priceDialog = screen.getByRole("dialog", { name: /update price & vat/i });
    const priceInput = within(priceDialog).getByLabelText(/retail price/i);
    await user.clear(priceInput);
    await user.type(priceInput, "2.95");
    await user.selectOptions(within(priceDialog).getByLabelText(/vat category/i), STD_TAX.id);
    await user.click(within(priceDialog).getByRole("button", { name: /save pricing/i }));
    expect(await screen.findByText("€2.95")).toBeInTheDocument();

    // Toggle product visibility
    const updatedMilkRow = screen.getByText("Whole Milk 2L").closest("tr")!;
    await user.click(within(updatedMilkRow).getByRole("button", { name: /hide/i }));
    expect(await within(screen.getByText("Whole Milk 2L").closest("tr")!).findByText("Hidden")).toBeInTheDocument();

    // Upload and delete image on created product
    const berryRow = screen.getByText("Sparkling Berry Drink").closest("tr")!;
    await user.click(within(berryRow).getByRole("button", { name: /^image$/i }));
    const imageDialog = screen.getByRole("dialog", { name: /product image/i });
    const fileInput = within(imageDialog).getByLabelText(/product image file/i);
    await user.upload(fileInput, new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], "berry.png", { type: "image/png" }));
    await user.click(within(imageDialog).getByRole("button", { name: /upload image/i }));

    expect(await screen.findByRole("button", { name: /remove image/i })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /remove image/i }));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /remove image/i })).not.toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalled();

    // STORE_MANAGER sees VAT Categories read-only (no New VAT Category button)
    await user.click(screen.getByRole("tab", { name: /vat categories/i }));
    expect(screen.getByText("STANDARD_23")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /new vat category/i })).not.toBeInTheDocument();
  });

  it("allows ADMIN to manage VAT categories and blocks STORE_MANAGER mutations in UI", async () => {
    const user = userEvent.setup();
    const superReducedTax: TaxCategoryResponse = {
      id: "ffffffff-ffff-ffff-ffff-ffffffffffff",
      code: "REDUCED_13_5",
      name: "Second Reduced 13.5%",
      rate: "0.1350",
      is_active: true,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/api/admin/catalogue/categories") && method === "GET") {
        return new Response(JSON.stringify([DAIRY_CAT]), { status: 200 });
      }
      if (url.includes("/api/admin/tax-categories") && method === "GET") {
        return new Response(JSON.stringify([ZERO_TAX, STD_TAX]), { status: 200 });
      }
      if (url.includes("/api/admin/catalogue/products?") && method === "GET") {
        return new Response(JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }), {
          status: 200,
        });
      }
      if (url === "/api/admin/tax-categories" && method === "POST") {
        return new Response(JSON.stringify(superReducedTax), { status: 201 });
      }
      return new Response("{}", { status: 404 });
    });

    render(<AdminCatalogueWorkspace user={ADMIN_USER} />);
    await screen.findByRole("tab", { name: /vat categories/i });
    await user.click(screen.getByRole("tab", { name: /vat categories/i }));

    await user.click(screen.getByRole("button", { name: /new vat category/i }));
    const vatDialog = screen.getByRole("dialog", { name: /create vat category/i });
    await user.type(within(vatDialog).getByLabelText(/vat code/i), "REDUCED_13_5");
    await user.type(within(vatDialog).getByLabelText(/display name/i), "Second Reduced 13.5%");
    await user.type(within(vatDialog).getByLabelText(/rate decimal/i), "0.1350");
    await user.click(within(vatDialog).getByRole("button", { name: /save vat category/i }));

    expect(await screen.findByText("Second Reduced 13.5%")).toBeInTheDocument();
  });
});
