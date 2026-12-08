import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CheckoutSummarySidebar } from "@/components/storefront/checkout-summary-sidebar";
import { CustomerLoyaltyWallet } from "@/components/storefront/customer-loyalty-wallet";
import type { CartResponse } from "@/lib/cart/types";
import type { CheckoutPreviewResponse } from "@/lib/checkout/types";

describe("Storefront Loyalty Wallet & Checkout Redemption", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders CustomerLoyaltyWallet balance and ledger entries", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            customer_id: "c1",
            points_balance: 450,
            redeemable_points: 450,
            estimated_redeemable_eur: "4.50",
            lifetime_points_earned: 600,
            lifetime_points_redeemed: 150,
            config: {
              is_enabled: true,
              earn_points_per_eur: "1.00",
              redeem_points_per_eur: 100,
              min_redeem_points: 100,
              max_redeem_pct_of_merchandise: 50,
              updated_at: "2026-12-08T10:00:00Z",
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              {
                id: "t1",
                transaction_type: "EARN",
                points_delta: 90,
                balance_after: 450,
                qualifying_amount_eur: "90.00",
                reason: "Earned 90 points on completed order ORD-1",
                created_at: "2026-12-08T10:00:00Z",
              },
            ],
            total: 1,
            limit: 10,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<CustomerLoyaltyWallet />);

    await waitFor(() =>
      expect(screen.getByText(/earned 90 points on completed order ord-1/i)).toBeInTheDocument(),
    );
    expect(screen.getAllByText(/450\s*pts/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/€4\.50/)).toBeInTheDocument();
  });

  it("displays separate promo and loyalty discounts and lets shoppers apply/clear points", async () => {
    const user = userEvent.setup();
    const onApplyPoints = vi.fn();
    const onClearPoints = vi.fn();

    const cart: CartResponse = {
      id: "cart-1",
      customer_id: "cust-1",
      promo_code: "SAVE10",
      promo_warning: null,
      promo_warning_code: null,
      items: [],
      item_count: 0,
      availability_advisory: true,
      has_warnings: false,
      has_price_changes: false,
      has_stock_issues: false,
      subtotal_incl_vat: "100.00",
      discount_amount: "10.00",
      deposit_total: "2.00",
      vat_total: "14.00",
      estimated_total_incl_vat: "92.00",
      vat_buckets: [],
      tax_config_confirmed: true,
      updated_at: "2026-12-08T10:00:00Z",
    };

    const preview: CheckoutPreviewResponse = {
      fulfilment_type: "DELIVERY",
      slot_id: "slot-1",
      address_id: "addr-1",
      normalized_eircode: "D02 X285",
      promo_code: "SAVE10",
      items: [],
      vat_buckets: [],
      subtotal_incl_vat: "100.00",
      discount_amount: "10.00",
      loyalty_points_to_redeem: 500,
      loyalty_discount_amount: "5.00",
      loyalty_available_points: 600,
      loyalty_max_redeemable_points: 600,
      estimated_points_earned: 85,
      loyalty_program_enabled: true,
      delivery_fee_incl_vat: "4.00",
      delivery_fee_vat: "0.75",
      deposit_total: "2.00",
      vat_total: "13.00",
      total_amount: "91.00",
      tax_config_confirmed: true,
      min_order_eur: "10.00",
      meets_min_order: true,
      free_delivery_applied: false,
    };

    render(
      <CheckoutSummarySidebar
        cart={cart}
        fulfilmentType="DELIVERY"
        preview={preview}
        previewLoading={false}
        previewError={null}
        paymentConfig={{ payment_mode: "LOCAL_SIMULATED", local_simulation_enabled: true }}
        isMutatingCart={false}
        isSubmittingConfirm={false}
        confirmError={null}
        canConfirm
        onApplyPromo={async () => ({ ok: true })}
        onRemovePromo={async () => ({ ok: true })}
        onConfirmOrder={vi.fn()}
        loyaltyPointsToRedeem={500}
        onApplyLoyaltyPoints={onApplyPoints}
        onClearLoyaltyPoints={onClearPoints}
      />,
    );

    expect(screen.getByText(/promo discount \(SAVE10\)/i)).toBeInTheDocument();
    expect(screen.getByText("-€10.00")).toBeInTheDocument();
    expect(screen.getByText(/loyalty points discount \(500 pts\)/i)).toBeInTheDocument();
    expect(screen.getByText("-€5.00")).toBeInTheDocument();
    expect(screen.getByText(/\+85 pts/i)).toBeInTheDocument();

    const ptsInput = screen.getByLabelText(/redeem loyalty points/i);
    await user.clear(ptsInput);
    await user.type(ptsInput, "400");
    await user.click(screen.getByRole("button", { name: /apply points/i }));
    expect(onApplyPoints).toHaveBeenCalledWith(400);

    await user.click(screen.getByRole("button", { name: /clear points/i }));
    expect(onClearPoints).toHaveBeenCalledOnce();
  });
});
