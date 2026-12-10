import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CatalogueEnrichmentPanel } from "@/components/admin/catalogue/catalogue-enrichment-panel";
import { ProductDetailView } from "@/components/storefront/product-detail-view";
import type { ProductResponse } from "@/lib/admin-catalogue/types";
import type { CategoryTreeNode, StorefrontProduct } from "@/lib/catalogue/types";

const PRODUCT_ID = "dddddddd-dddd-dddd-dddd-dddddddddddd";
const ENRICHMENT_ID = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee";

const SAMPLE_PRODUCT: ProductResponse = {
  id: PRODUCT_ID,
  category_id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  tax_category_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
  tax_category: {
    id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    code: "ZERO_0",
    name: "Zero VAT",
    rate: "0.0000",
  },
  sku: "IE-BUTTER-250",
  barcode: "5391516590013",
  name: "Butter 250g",
  slug: "butter-250g",
  brand: "Internal Creamery",
  description: null,
  ingredients_text: null,
  nutrition_info: null,
  pricing_unit: "UNIT",
  unit_display_label: "250g",
  estimated_weight_grams: null,
  unit_price_incl_vat: "3.49",
  compare_at_price: null,
  deposit_amount_eur: "0.00",
  allergens: ["Milk"],
  dietary_tags: [],
  image_url: null,
  is_age_restricted: false,
  is_active: true,
  available_qty: "20.000",
  in_stock: true,
  low_stock: false,
  created_at: "2026-12-03T10:00:00Z",
  updated_at: "2026-12-03T10:00:00Z",
};

const SAMPLE_ENRICHMENT = {
  id: ENRICHMENT_ID,
  product_id: PRODUCT_ID,
  product: {
    id: PRODUCT_ID,
    sku: "IE-BUTTER-250",
    name: "Butter 250g",
    barcode: "5391516590013",
  },
  provider: "openfoodfacts",
  provider_product_id: "5391516590013",
  barcode: "5391516590013",
  market_relevance: "IRISH_MARKET",
  sales_markets_tags: ["en:ireland"],
  source_countries_raw: "Ireland",
  product_origin_tags: ["en:ireland"],
  manufacturing_places_raw: "Cork, Ireland",
  database_license: "ODbL-1.0",
  database_attribution: "© Open Food Facts contributors (Open Database License v1.0)",
  status: "PENDING",
  last_error_code: null,
  last_error_message: null,
  retry_count: 0,
  fetched_at: "2026-12-10T10:00:00Z",
  reviewed_at: null,
  reviewed_by_user_id: null,
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:00:00Z",
  pending_field_count: 2,
  approved_field_count: 0,
  rejected_field_count: 0,
  fields: [
    {
      id: "f1",
      field_name: "brand",
      existing_value: "Internal Creamery",
      proposed_value: "Kerrygold",
      validation_status: "VALID",
      validation_errors: [],
      review_status: "PENDING",
      field_metadata: null,
      reviewed_by_user_id: null,
      reviewed_at: null,
      applied_at: null,
    },
    {
      id: "f2",
      field_name: "ingredients_text",
      existing_value: null,
      proposed_value: "Pasteurised Cream (Milk), Salt.",
      validation_status: "VALID",
      validation_errors: [],
      review_status: "PENDING",
      field_metadata: null,
      reviewed_by_user_id: null,
      reviewed_at: null,
      applied_at: null,
    },
    {
      id: "f3",
      field_name: "image",
      existing_value: { image_media_id: null, image_url: null },
      proposed_value: null,
      validation_status: "UNAVAILABLE",
      validation_errors: ["External image ingestion is disabled by store configuration."],
      review_status: "INVALID",
      field_metadata: null,
      reviewed_by_user_id: null,
      reviewed_at: null,
      applied_at: null,
    },
  ],
};

describe("CatalogueEnrichmentPanel & Storefront nutrition/ingredients display", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("loads queue, renders diff screen, submits partial approval/rejection, and prevents double-submit", async () => {
    const user = userEvent.setup();
    const onCatalogUpdated = vi.fn();
    let resolveReview!: (val: Response) => void;
    const reviewPendingPromise = new Promise<Response>((resolve) => {
      resolveReview = resolve;
    });

    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes(`/api/admin/catalogue/enrichments/${ENRICHMENT_ID}/review`)) {
        expect(init?.method).toBe("POST");
        return reviewPendingPromise;
      }
      if (url.endsWith(`/api/admin/catalogue/enrichments/${ENRICHMENT_ID}`)) {
        return Response.json(SAMPLE_ENRICHMENT);
      }
      return Response.json({ items: [SAMPLE_ENRICHMENT], total: 1, page: 1, page_size: 20 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <CatalogueEnrichmentPanel
        products={[SAMPLE_PRODUCT]}
        onSessionExpired={vi.fn()}
        onCatalogUpdated={onCatalogUpdated}
        onStatusNotice={vi.fn()}
      />,
    );

    const queueRegion = screen.getByRole("region", { name: "Staged catalogue enrichments" });
    expect(await within(queueRegion).findByText(/5391516590013/)).toBeInTheDocument();
    expect(within(queueRegion).getByText("Irish Market")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Review Fields/i }));

    // Contrast Current Internal vs Proposed External vs Unavailable
    expect(screen.getByText("Internal Creamery")).toBeInTheDocument();
    expect(screen.getByText("Kerrygold")).toBeInTheDocument();
    expect(screen.getByText("Pasteurised Cream (Milk), Salt.")).toBeInTheDocument();
    expect(
      screen.getByText("External image ingestion is disabled by store configuration."),
    ).toBeInTheDocument();

    // Approve ingredients_text and reject brand
    const ingredientsRow = screen.getByTestId("enrichment-field-ingredients_text");
    await user.click(within(ingredientsRow).getByRole("button", { name: /Approve/i }));

    const brandRow = screen.getByTestId("enrichment-field-brand");
    await user.click(within(brandRow).getByRole("button", { name: /Reject/i }));

    const applyBtn = screen.getByRole("button", { name: /Apply Selected Decisions/i });
    await user.click(applyBtn);

    // Button disables immediately to block duplicate submission while request is inflight
    expect(applyBtn).toBeDisabled();

    resolveReview(
      Response.json({
        ...SAMPLE_ENRICHMENT,
        status: "PARTIALLY_APPROVED",
        pending_field_count: 0,
        approved_field_count: 1,
        rejected_field_count: 1,
        fields: [
          { ...SAMPLE_ENRICHMENT.fields[0], review_status: "REJECTED" },
          { ...SAMPLE_ENRICHMENT.fields[1], review_status: "APPROVED" },
          SAMPLE_ENRICHMENT.fields[2],
        ],
      }),
    );

    await waitFor(() => {
      expect(onCatalogUpdated).toHaveBeenCalledTimes(1);
    });
  });

  it("triggers lookup from barcode form and surfaces backend validation or conflict errors", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (init?.method === "POST" && url.endsWith("/api/admin/catalogue/enrichments")) {
        return Response.json(
          { error: { code: "STALE_ENRICHMENT_DATA", message: "Refresh required before review." } },
          { status: 409 },
        );
      }
      return Response.json({ items: [], total: 0, page: 1, page_size: 20 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <CatalogueEnrichmentPanel
        products={[SAMPLE_PRODUCT]}
        onSessionExpired={vi.fn()}
        onCatalogUpdated={vi.fn()}
        onStatusNotice={vi.fn()}
      />,
    );

    await user.type(screen.getByLabelText(/EAN-8 \/ UPC-A \/ EAN-13 Barcode/i), "5391516590013");
    await user.click(screen.getByRole("button", { name: /Fetch & Stage/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Refresh required before review.");
  });

  it("displays approved ingredients and nutrition on storefront product detail when present", () => {
    const categories: CategoryTreeNode[] = [
      {
        id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
        parent_id: null,
        name: "Dairy & Eggs",
        slug: "dairy-eggs",
        image_url: null,
        sort_order: 1,
        is_active: true,
        created_at: "2026-12-03T10:00:00Z",
        children: [],
      },
    ];
    const enrichedProduct: StorefrontProduct = {
      ...SAMPLE_PRODUCT,
      ingredients_text: "Pasteurised Cream (Milk), Salt.",
      nutrition_info: {
        source_basis: "100g",
        serving_size: "10 g",
        per_100: {
          energy_kj: "3000",
          energy_kcal: "717",
          fat_g: "82",
        },
      },
    };

    render(<ProductDetailView product={enrichedProduct} categories={categories} />);
    expect(screen.getByRole("heading", { name: "Ingredients" })).toBeInTheDocument();
    expect(screen.getByText("Pasteurised Cream (Milk), Salt.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Nutrition" })).toBeInTheDocument();
    expect(screen.getByText("717 kcal")).toBeInTheDocument();
  });
});
