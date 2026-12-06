import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockRouter = {
  push: vi.fn(),
  replace: vi.fn(),
  refresh: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  prefetch: vi.fn(),
};

vi.mock("next/navigation", () => ({
  useRouter: () => mockRouter,
  notFound: () => {
    throw new Error("NEXT_NOT_FOUND");
  },
}));

import CataloguePage from "@/app/(storefront)/catalogue/page";
import ProductDetailPage from "@/app/(storefront)/products/[productId]/page";
import {
  ProductImageFrame,
  sanitizeSafeImageUrl,
} from "@/components/storefront/catalogue-helpers";
import { StorefrontCatalogueBrowser } from "@/components/storefront/storefront-catalogue-browser";
import {
  handlePublicCategoriesGet,
  handlePublicProductDetailGet,
  handlePublicProductsGet,
} from "@/lib/catalogue/api";
import type {
  CategoryTreeNode,
  StorefrontProduct,
  StorefrontProductListResponse,
} from "@/lib/catalogue/types";

const DEPT_ID = "11111111-1111-4111-8111-111111111111";
const SUBCAT_ID = "22222222-2222-4222-8222-222222222222";
const PRODUCT_A_ID = "33333333-3333-4333-8333-333333333333";
const PRODUCT_B_ID = "44444444-4444-4444-8444-444444444444";

const SAMPLE_CATEGORIES: CategoryTreeNode[] = [
  {
    id: DEPT_ID,
    name: "Fresh Produce",
    slug: "fresh-produce",
    parent_id: null,
    sort_order: 1,
    image_url: null,
    is_active: true,
    created_at: "2026-01-10T10:00:00Z",
    children: [
      {
        id: SUBCAT_ID,
        name: "Fruit",
        slug: "fruit",
        parent_id: DEPT_ID,
        sort_order: 1,
        image_url: null,
        is_active: true,
        created_at: "2026-01-10T10:00:00Z",
      },
    ],
  },
];

const SAMPLE_PRODUCT_A: StorefrontProduct = {
  id: PRODUCT_A_ID,
  sku: "FRT-APL-001",
  name: "Irish Honeycrisp Apples",
  slug: "irish-honeycrisp-apples",
  description: "Crisp hand-picked orchard apples grown in County Armagh.",
  brand: "Orchard Vale",
  category_id: SUBCAT_ID,
  pricing_unit: "KG",
  unit_display_label: "1 kg",
  estimated_weight_grams: 1000,
  unit_price_incl_vat: "2.99",
  compare_at_price: "3.49",
  tax_category_id: "55555555-5555-4555-8555-555555555555",
  tax_category: {
    id: "55555555-5555-4555-8555-555555555555",
    code: "ZERO_0",
    name: "Zero-rated Food",
    rate: "0.0000",
  },
  deposit_amount_eur: "0.00",
  image_url: null,
  dietary_tags: ["vegan", "organic"],
  allergens: [],
  barcode: "5390001000012",
  is_age_restricted: false,
  is_active: true,
  available_qty: "18.000",
  in_stock: true,
  low_stock: false,
  created_at: "2026-01-10T10:00:00Z",
  updated_at: "2026-01-12T10:00:00Z",
};

const SAMPLE_PRODUCT_B: StorefrontProduct = {
  id: PRODUCT_B_ID,
  sku: "DRK-SPK-002",
  name: "Sparkling Ballygowan Water",
  slug: "sparkling-ballygowan-water",
  description: "Naturally sparkling Irish spring water in recyclable PET bottle.",
  brand: "Ballygowan",
  category_id: DEPT_ID,
  pricing_unit: "UNIT",
  unit_display_label: "500 ml bottle",
  estimated_weight_grams: 520,
  unit_price_incl_vat: "1.45",
  compare_at_price: null,
  tax_category_id: "66666666-6666-4666-8666-666666666666",
  tax_category: {
    id: "66666666-6666-4666-8666-666666666666",
    code: "STANDARD_23",
    name: "Standard VAT",
    rate: "0.2300",
  },
  deposit_amount_eur: "0.15",
  image_url: "https://cdn.example.com/water.jpg",
  dietary_tags: ["gluten-free"],
  allergens: ["Sulphites (trace)"],
  barcode: "5390001000099",
  is_age_restricted: true,
  is_active: true,
  available_qty: "3.000",
  in_stock: true,
  low_stock: true,
  created_at: "2026-01-11T10:00:00Z",
  updated_at: "2026-01-12T11:00:00Z",
};

const SAMPLE_LIST: StorefrontProductListResponse = {
  items: [SAMPLE_PRODUCT_A, SAMPLE_PRODUCT_B],
  total: 2,
  limit: 24,
  offset: 0,
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("public catalogue BFF handlers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("returns category tree with no-store cache headers", async () => {
    const fetchMock = vi.fn().mockResolvedValue(makeJsonResponse(SAMPLE_CATEGORIES));

    const response = await handlePublicCategoriesGet({
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
    });

    expect(response.status).toBe(200);
    expect(response.headers.get("Cache-Control")).toBe("no-store");
    expect(await response.json()).toEqual(SAMPLE_CATEGORIES);
    const [requestArg] = fetchMock.mock.calls[0] as [Request];
    expect(requestArg.url).toBe("http://api.test/api/v1/categories");
  });

  it("returns 503 when category directory backend fetch fails", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("connect ECONNREFUSED"));

    const response = await handlePublicCategoriesGet({
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
    });

    expect(response.status).toBe(503);
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("NETWORK_ERROR");
  });

  it("rejects invalid category_id UUID with 400 before contacting backend", async () => {
    const fetchMock = vi.fn();

    const response = await handlePublicProductsGet(
      new Request("http://localhost/api/catalogue/products?category_id=not-a-uuid"),
      { apiBaseUrl: "http://api.test", fetch: fetchMock },
    );

    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("INVALID_CATEGORY_ID");
  });

  it("rejects unsupported sort values with 422 before contacting backend", async () => {
    const fetchMock = vi.fn();

    const response = await handlePublicProductsGet(
      new Request("http://localhost/api/catalogue/products?sort=invalid_sort"),
      { apiBaseUrl: "http://api.test", fetch: fetchMock },
    );

    expect(response.status).toBe(422);
    expect(fetchMock).not.toHaveBeenCalled();
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("INVALID_SORT_ORDER");
  });

  it("forwards search, category, dietary list, stock flag, sort, clamped limit, and offset", async () => {
    const fetchMock = vi.fn().mockResolvedValue(makeJsonResponse(SAMPLE_LIST));

    const response = await handlePublicProductsGet(
      new Request(
        `http://localhost/api/catalogue/products?q=apple&category_id=${SUBCAT_ID}&dietary=vegan,organic&in_stock_only=true&sort=price_asc&limit=200&offset=24`,
      ),
      { apiBaseUrl: "http://api.test", fetch: fetchMock },
    );

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [requestArg] = fetchMock.mock.calls[0] as [Request];
    const targetUrl = new URL(requestArg.url);
    expect(targetUrl.pathname).toBe("/api/v1/products");
    expect(targetUrl.searchParams.get("q")).toBe("apple");
    expect(targetUrl.searchParams.get("category_id")).toBe(SUBCAT_ID);
    expect(targetUrl.searchParams.getAll("dietary")).toEqual(["vegan", "organic"]);
    expect(targetUrl.searchParams.get("in_stock_only")).toBe("true");
    expect(targetUrl.searchParams.get("sort")).toBe("price_asc");
    expect(targetUrl.searchParams.get("limit")).toBe("100");
    expect(targetUrl.searchParams.get("offset")).toBe("24");
  });

  it("validates product UUID and forwards 404 product detail errors", async () => {
    const invalidResponse = await handlePublicProductDetailGet("bad-id", {
      apiBaseUrl: "http://api.test",
      fetch: vi.fn(),
    });
    expect(invalidResponse.status).toBe(400);

    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        makeJsonResponse({ detail: { code: "PRODUCT_NOT_FOUND", message: "Missing" } }, 404),
      );
    const notFoundResponse = await handlePublicProductDetailGet(PRODUCT_A_ID, {
      apiBaseUrl: "http://api.test",
      fetch: fetchMock,
    });
    expect(notFoundResponse.status).toBe(404);
  });
});

describe("StorefrontCatalogueBrowser interactive UI", () => {
  beforeEach(() => {
    mockRouter.replace.mockReset();
    mockRouter.push.mockReset();
    window.history.replaceState(null, "", "/catalogue");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("renders categories and product cards with VAT, DRS deposit, stock badges, and detail links", () => {
    render(
      <StorefrontCatalogueBrowser
        initialCategories={SAMPLE_CATEGORIES}
        initialProducts={SAMPLE_LIST}
        initialQuery={{
          q: "",
          categoryId: null,
          dietary: [],
          inStockOnly: false,
          sort: "relevance",
          offset: 0,
        }}
      />,
    );

    expect(screen.getByRole("button", { name: "All Departments" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByRole("button", { name: "Fresh Produce" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Fruit" })).toBeInTheDocument();

    expect(screen.getByRole("link", { name: "Irish Honeycrisp Apples" })).toHaveAttribute(
      "href",
      `/products/${PRODUCT_A_ID}`,
    );
    expect(screen.getByText("€2.99")).toBeInTheDocument();
    expect(screen.getByText("VAT 0%")).toBeInTheDocument();
    expect(screen.getByText("In Stock")).toBeInTheDocument();

    expect(screen.getByText("€1.45")).toBeInTheDocument();
    expect(screen.getByText("VAT 23%")).toBeInTheDocument();
    expect(screen.getByText("+ €0.15 DRS deposit (0% VAT)")).toBeInTheDocument();
    expect(screen.getByText("Low Stock")).toBeInTheDocument();
  });

  it("filters by category, search, dietary chip, sort, and in-stock checkbox via /api/catalogue/products", async () => {
    const filteredList: StorefrontProductListResponse = {
      items: [SAMPLE_PRODUCT_A],
      total: 1,
      limit: 24,
      offset: 0,
    };
    const fetchMock = vi.fn().mockResolvedValue(makeJsonResponse(filteredList));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCatalogueBrowser
        initialCategories={SAMPLE_CATEGORIES}
        initialProducts={SAMPLE_LIST}
        initialQuery={{
          q: "",
          categoryId: null,
          dietary: [],
          inStockOnly: false,
          sort: "relevance",
          offset: 0,
        }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Fruit" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    expect(fetchMock.mock.calls[0]?.[0]).toContain(`category_id=${SUBCAT_ID}`);
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      `/catalogue?category_id=${SUBCAT_ID}`,
    );

    const searchInput = screen.getByLabelText("Search products, brands, or descriptions");
    fireEvent.change(searchInput, { target: { value: "apples" } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    expect(fetchMock.mock.calls[1]?.[0]).toContain("q=apples");

    fireEvent.click(screen.getByRole("button", { name: "vegan" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(3);
    });
    expect(fetchMock.mock.calls[2]?.[0]).toContain("dietary=vegan");

    fireEvent.click(screen.getByLabelText("In stock only"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(4);
    });
    expect(fetchMock.mock.calls[3]?.[0]).toContain("in_stock_only=true");

    fireEvent.change(screen.getByLabelText("Sort products"), {
      target: { value: "price_asc" },
    });
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(5);
    });
    expect(fetchMock.mock.calls[4]?.[0]).toContain("sort=price_asc");

    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(6);
    });
    expect(`${window.location.pathname}${window.location.search}`).toBe("/catalogue");
  });

  it("restores filter state on browser popstate navigation and initialQuery updates", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({
          items: [SAMPLE_PRODUCT_A],
          total: 1,
          limit: 24,
          offset: 0,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          items: [SAMPLE_PRODUCT_A],
          total: 1,
          limit: 24,
          offset: 0,
        }),
      )
      .mockResolvedValueOnce(makeJsonResponse(SAMPLE_LIST));
    vi.stubGlobal("fetch", fetchMock);
    const pushStateSpy = vi.spyOn(window.history, "pushState");

    const { rerender } = render(
      <StorefrontCatalogueBrowser
        initialCategories={SAMPLE_CATEGORIES}
        initialProducts={SAMPLE_LIST}
        initialQuery={{
          q: "",
          categoryId: null,
          dietary: [],
          inStockOnly: false,
          sort: "relevance",
          offset: 0,
        }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Fruit" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    expect(pushStateSpy).toHaveBeenCalledTimes(1);

    const pushCallsBeforePopState = pushStateSpy.mock.calls.length;

    window.history.replaceState(
      null,
      "",
      `/catalogue?q=honeycrisp&category_id=${DEPT_ID}&dietary=vegan&in_stock_only=true&sort=price_desc`,
    );
    window.dispatchEvent(new PopStateEvent("popstate"));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    expect(pushStateSpy).toHaveBeenCalledTimes(pushCallsBeforePopState);
    expect(fetchMock.mock.calls[1]?.[0]).toContain("q=honeycrisp");
    expect(fetchMock.mock.calls[1]?.[0]).toContain(`category_id=${DEPT_ID}`);
    expect(screen.getByLabelText("Search products, brands, or descriptions")).toHaveValue(
      "honeycrisp",
    );
    expect(screen.getByRole("button", { name: "Fresh Produce" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByRole("button", { name: "vegan" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("In stock only")).toBeChecked();
    expect(screen.getByLabelText("Sort products")).toHaveValue("price_desc");

    window.history.replaceState(null, "", "/catalogue");
    window.dispatchEvent(new PopStateEvent("popstate"));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(3);
    });
    expect(screen.getByLabelText("Search products, brands, or descriptions")).toHaveValue("");
    expect(screen.getByRole("button", { name: "All Departments" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByLabelText("In stock only")).not.toBeChecked();

    rerender(
      <StorefrontCatalogueBrowser
        initialCategories={SAMPLE_CATEGORIES}
        initialProducts={{
          items: [SAMPLE_PRODUCT_B],
          total: 1,
          limit: 24,
          offset: 0,
        }}
        initialQuery={{
          q: "sparkling",
          categoryId: DEPT_ID,
          dietary: ["gluten-free"],
          inStockOnly: false,
          sort: "name_asc",
          offset: 0,
        }}
      />,
    );

    expect(screen.getByLabelText("Search products, brands, or descriptions")).toHaveValue(
      "sparkling",
    );
    expect(screen.getByRole("button", { name: "gluten-free" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByLabelText("Sort products")).toHaveValue("name_asc");
  });

  it("handles pagination and allows retrying after a failed fetch", async () => {
    const page1: StorefrontProductListResponse = {
      items: [SAMPLE_PRODUCT_A],
      total: 30,
      limit: 24,
      offset: 0,
    };
    const page2: StorefrontProductListResponse = {
      items: [SAMPLE_PRODUCT_B],
      total: 30,
      limit: 24,
      offset: 24,
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({ error: { code: "BACKEND_DOWN", message: "Upstream offline" } }, 503),
      )
      .mockResolvedValueOnce(makeJsonResponse(page2));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <StorefrontCatalogueBrowser
        initialCategories={SAMPLE_CATEGORIES}
        initialProducts={page1}
        initialQuery={{
          q: "",
          categoryId: null,
          dietary: [],
          inStockOnly: false,
          sort: "relevance",
          offset: 0,
        }}
      />,
    );

    expect(screen.getByText("Showing 1–1 of 30 products")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Upstream offline");
    });

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Sparkling Ballygowan Water" })).toBeInTheDocument();
    });
    expect(fetchMock.mock.calls[1]?.[0]).toContain("offset=24");
  });
});

describe("Storefront SSR pages", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders CataloguePage from SSR backend responses and handles service failure gracefully", async () => {
    const okFetch = vi.fn((input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes("/api/v1/categories")) {
        return Promise.resolve(makeJsonResponse(SAMPLE_CATEGORIES));
      }
      return Promise.resolve(makeJsonResponse(SAMPLE_LIST));
    });
    vi.stubGlobal("fetch", okFetch);

    const element = await CataloguePage({
      searchParams: Promise.resolve({ q: "apples", in_stock_only: "true" }),
    });
    render(element);

    expect(screen.getByText("Browse Groceries")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Irish Honeycrisp Apples" })).toBeInTheDocument();

    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    const fallbackElement = await CataloguePage({
      searchParams: Promise.resolve({}),
    });
    render(fallbackElement);

    expect(
      screen.getByText("Catalogue service is temporarily unavailable. Please try again shortly."),
    ).toBeInTheDocument();
  });

  it("renders ProductDetailPage with breadcrumb, VAT, DRS deposit, allergens, SKU, and weight", async () => {
    const okFetch = vi.fn((input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes(`/api/v1/products/${PRODUCT_B_ID}`)) {
        return Promise.resolve(makeJsonResponse(SAMPLE_PRODUCT_B));
      }
      return Promise.resolve(makeJsonResponse(SAMPLE_CATEGORIES));
    });
    vi.stubGlobal("fetch", okFetch);

    const element = await ProductDetailPage({
      params: Promise.resolve({ productId: PRODUCT_B_ID }),
    });
    render(element);

    expect(screen.getByRole("heading", { name: "Sparkling Ballygowan Water" })).toBeInTheDocument();
    expect(screen.getByText("Standard VAT (23% VAT)")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Irish Re-turn DRS deposit: + €0.15 per unit (0% VAT, excluded from promotional discounts).",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Sulphites (trace)")).toBeInTheDocument();
    expect(screen.getByText("DRK-SPK-002")).toBeInTheDocument();
    expect(screen.getByText("5390001000099")).toBeInTheDocument();
    expect(screen.getByText(/Approx\. 520g/)).toBeInTheDocument();
    expect(
      screen.getByText("Age-restricted product flag recorded on catalogue item."),
    ).toBeInTheDocument();
  });

  it("invokes notFound() for invalid UUIDs or 404 products and shows unavailable state on 503", async () => {
    await expect(
      ProductDetailPage({ params: Promise.resolve({ productId: "invalid-id" }) }),
    ).rejects.toThrow("NEXT_NOT_FOUND");

    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          makeJsonResponse({ detail: { code: "PRODUCT_NOT_FOUND", message: "Not found" } }, 404),
        ),
    );

    await expect(
      ProductDetailPage({ params: Promise.resolve({ productId: PRODUCT_A_ID }) }),
    ).rejects.toThrow("NEXT_NOT_FOUND");

    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    const unavailableElement = await ProductDetailPage({
      params: Promise.resolve({ productId: PRODUCT_A_ID }),
    });
    render(unavailableElement);
    expect(screen.getByText("Unable to load product details")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Return to Catalogue" })).toHaveAttribute(
      "href",
      "/catalogue",
    );
  });
});

describe("Image URL allowlist sanitization and rendering", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllEnvs();
  });

  it("allows relative paths and approved CDN origins while rejecting unapproved or unsafe URLs", () => {
    expect(sanitizeSafeImageUrl("/images/apples.jpg")).toBe("/images/apples.jpg");
    expect(sanitizeSafeImageUrl("//evil.example.com/apples.jpg")).toBeNull();
    expect(sanitizeSafeImageUrl("javascript:alert(1)")).toBeNull();
    expect(sanitizeSafeImageUrl("https://cdn.example.com/water.jpg")).toBeNull();

    vi.stubEnv(
      "NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS",
      "https://cdn.example.com,https://storage.googleapis.com",
    );
    expect(sanitizeSafeImageUrl("https://cdn.example.com/water.jpg")).toBe(
      "https://cdn.example.com/water.jpg",
    );
    expect(sanitizeSafeImageUrl("https://storage.googleapis.com/bucket/item.webp")).toBe(
      "https://storage.googleapis.com/bucket/item.webp",
    );
    expect(sanitizeSafeImageUrl("https://untrusted.example.com/water.jpg")).toBeNull();
  });

  it("renders approved remote images and falls back to placeholder when unapproved", () => {
    const { rerender } = render(<ProductImageFrame product={SAMPLE_PRODUCT_B} />);
    expect(screen.queryByRole("img", { name: "Sparkling Ballygowan Water" })).not.toBeInTheDocument();

    vi.stubEnv("NEXT_PUBLIC_ALLOWED_IMAGE_ORIGINS", "https://cdn.example.com");
    rerender(<ProductImageFrame product={SAMPLE_PRODUCT_B} />);
    expect(screen.getByRole("img", { name: "Sparkling Ballygowan Water" })).toBeInTheDocument();
  });

  it("uses object-contain, renders local product imagery across card/detail, and falls back on load error", () => {
    const milkProduct: StorefrontProduct = {
      ...SAMPLE_PRODUCT_A,
      name: "Organic Irish Whole Milk 2L",
      image_url: "/images/products/organic-irish-whole-milk-2l.webp",
    };

    const { rerender } = render(<ProductImageFrame product={milkProduct} size="detail" />);
    const img = screen.getByRole("img", { name: "Organic Irish Whole Milk 2L" });
    expect(img).toHaveClass("object-contain");
    expect(img).toHaveAttribute("fetchpriority", "high");

    // Runtime image load failure triggers clean fallback placeholder instead of broken img
    fireEvent.error(img);
    expect(
      screen.queryByRole("img", { name: "Organic Irish Whole Milk 2L" }),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("product-image-fallback")).toBeInTheDocument();

    // Updating image_url resets error state so a new valid image renders
    rerender(
      <ProductImageFrame
        product={{
          ...milkProduct,
          image_url: "/images/products/free-range-large-eggs-6.webp",
        }}
        size="card"
      />,
    );
    const recoveredImg = screen.getByRole("img", { name: "Organic Irish Whole Milk 2L" });
    expect(recoveredImg).toHaveClass("object-contain");
    expect(recoveredImg).not.toHaveAttribute("fetchpriority", "high");
  });

  it("applies consistent studio image framing, balanced card layout, wide container, and responsive department nav", () => {
    const milkProduct: StorefrontProduct = {
      ...SAMPLE_PRODUCT_A,
      name: "Organic Irish Whole Milk 2L",
      image_url: "/images/products/organic-irish-whole-milk-2l.webp",
    };
    const { container } = render(
      <StorefrontCatalogueBrowser
        initialCategories={SAMPLE_CATEGORIES}
        initialProducts={{
          items: [milkProduct, SAMPLE_PRODUCT_B],
          total: 2,
          limit: 24,
          offset: 0,
        }}
        initialQuery={{
          q: "",
          categoryId: null,
          dietary: [],
          inStockOnly: false,
          sort: "relevance",
          offset: 0,
        }}
      />,
    );

    // Wide container uses max-w-7xl
    expect(container.firstElementChild).toHaveClass("max-w-7xl");

    // Card image frame maximizes visible image space with p-1 and aspect-[5/4]
    const img = container.querySelector('img[alt="Organic Irish Whole Milk 2L"]');
    expect(img).not.toBeNull();
    expect(img?.parentElement?.parentElement).toHaveClass("aspect-[5/4]", "p-1");

    // Department nav stays a single accessible list with responsive sticky desktop aside
    const aside = container.querySelector("aside");
    expect(aside).toHaveClass("lg:sticky");
    const categoryList = screen
      .getByRole("navigation", { name: "Product categories" })
      .querySelector("ul");
    expect(categoryList).toHaveClass("overflow-x-auto");

    // Cards preserve balanced heading rhythm (line-clamp-2 + fixed minimum height)
    const cardHeading = screen.getByRole("link", { name: "Organic Irish Whole Milk 2L" }).closest("h3");
    expect(cardHeading).toHaveClass("line-clamp-2", "min-h-[2.75rem]");
  });
});
