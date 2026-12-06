import { expect, test } from "../fixtures/auth.fixture";
import { prepareCollectionCheckout } from "../fixtures/checkout.fixture";
import {
  agePendingRefundsDbState,
  enqueueReconcileStripeJob,
  enqueueRecoverStalePaymentsJob,
  inspectCustomerDbState,
  inspectReconciliationDbState,
  onlyItem,
} from "../fixtures/db.fixture";
import {
  adminApiRequest,
  loginStoreManagerToken,
  runOutboxWorkerOnce,
  startMockSesServer,
} from "../fixtures/ops.fixture";
import {
  createFakeStripeExternalRefund,
  inspectFakeStripeServer,
  installMockStripeJs,
  queueFakeStripeRefundRule,
  resetFakeStripeServer,
  sendSignedStripeWebhook,
  setFakeStripeRefundStatus,
} from "../fixtures/stripe-mock.fixture";
import { SEED_PRODUCTS } from "../fixtures/test-data";

const STRIPE_BACKEND_ORIGIN =
  process.env.E2E_STRIPE_BACKEND_BASE_URL?.trim() || "http://127.0.0.1:8001";
const ALERT_EMAIL = "finance-alerts@local.grocerystore.ie";

const toEurCents = (value: string): number => Math.round(Number(value) * 100);

interface AdminManualRefundDto {
  refund_id: string;
  stripe_refund_id: string | null;
  status: string;
  payment_status: string;
  amount_captured: string;
  amount_refunded: string;
}

interface AdminReconciliationListDto {
  items: Array<{
    id: string;
    status: string;
    stripe_net_eur: string;
    ledger_net_eur: string;
    discrepancy_count: number;
    discrepancies: Array<Record<string, unknown>>;
  }>;
  total: number;
}

test.describe("3D.4: Financial Consistency — Stripe Refund Recovery, Quarantine & Reconciliation", () => {
  test.beforeEach(async () => {
    await resetFakeStripeServer();
  });

  test("converges timeout/pending/webhook refunds without duplicates, quarantines mismatch, and reconciles MATCHED then MISMATCH_FOUND", async ({
    page,
    request,
    authenticatedCustomer,
  }) => {
    // Isolate a clean timestamp boundary [windowStart, windowEnd) strictly after prior tests & reset
    const windowStartEpochSec = Math.floor(Date.now() / 1000) + 2;
    const waitMs = windowStartEpochSec * 1000 - Date.now() + 50;
    if (waitMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, waitMs));
    }
    const windowStartIso = new Date(windowStartEpochSec * 1000).toISOString();
    const windowEndIso = new Date((windowStartEpochSec + 3600) * 1000).toISOString();

    await installMockStripeJs(page, [{ type: "succeed_direct" }, { type: "succeed_direct" }]);

    // 1. Place & pay Order #1 via Stripe-mocked backend
    const { totalAmount: order1Total } = await prepareCollectionCheckout(page, {
      productName: SEED_PRODUCTS.gingerBeer.name,
      quantity: 3,
      slotIndex: 4,
    });
    await page.getByRole("button", { name: "Place Order & Pay" }).click();
    await expect(page.getByTestId("mock-stripe-payment-element")).toBeVisible();
    await page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ }).click();
    await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

    const dbOrder1 = inspectCustomerDbState(authenticatedCustomer.email);
    const order1 = onlyItem(dbOrder1.orders, "stripe order 1");
    const payment1 = onlyItem(dbOrder1.payments, "stripe payment 1");
    const managerToken = await loginStoreManagerToken(request, STRIPE_BACKEND_ORIGIN);

    // 2. Uncertain timeout during refund creation -> 503 REFUND_STATUS_UNCERTAIN -> idempotent retry succeeds once
    await queueFakeStripeRefundRule({
      action: "timeout",
      delay_seconds: 2.2,
      create_remotely: true,
    });
    const idemTimeout = `e2e-stripe-timeout-${order1.id}`;
    const timeoutResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order1.id}/refunds`,
      managerToken,
      { amount: "4.00", reason: "Timeout recovery refund 1" },
      STRIPE_BACKEND_ORIGIN,
      { "Idempotency-Key": idemTimeout },
    );
    expect(timeoutResp.status()).toBe(503);
    const timeoutErr = (await timeoutResp.json()) as { error: { code: string } };
    expect(timeoutErr.error.code).toBe("REFUND_STATUS_UNCERTAIN");

    const afterTimeoutDb = inspectCustomerDbState(authenticatedCustomer.email);
    expect(onlyItem(afterTimeoutDb.refunds, "pending timeout refund").status).toBe("PENDING");
    expect(toEurCents(onlyItem(afterTimeoutDb.payments, "payment 1").amount_refunded)).toBe(0);
    expect(Object.keys((await inspectFakeStripeServer()).refunds_by_id)).toHaveLength(1);

    // Retry with same Idempotency-Key -> Stripe deduplicates, Postgres converges cleanly
    const retryTimeoutResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order1.id}/refunds`,
      managerToken,
      { amount: "4.00", reason: "Timeout recovery refund 1" },
      STRIPE_BACKEND_ORIGIN,
      { "Idempotency-Key": idemTimeout },
    );
    expect(retryTimeoutResp.status(), await retryTimeoutResp.text()).toBe(201);
    const retryTimeoutJson = (await retryTimeoutResp.json()) as AdminManualRefundDto;
    expect(retryTimeoutJson.status).toBe("SUCCEEDED");
    expect(retryTimeoutJson.amount_refunded).toBe("4.00");
    expect(Object.keys((await inspectFakeStripeServer()).refunds_by_id)).toHaveLength(1);

    // 3. Pending refund -> Stripe settles asynchronously (lost webhook) -> worker --once recovers PENDING -> SUCCEEDED
    await queueFakeStripeRefundRule({ action: "pending" });
    const pendingWorkerResp = await adminApiRequest(
      request,
      "POST",
      `/api/v1/admin/orders/${order1.id}/refunds`,
      managerToken,
      { amount: "3.00", reason: "Pending worker recovery refund 2" },
      STRIPE_BACKEND_ORIGIN,
      { "Idempotency-Key": `e2e-stripe-pending-worker-${order1.id}` },
    );
    expect(pendingWorkerResp.status(), await pendingWorkerResp.text()).toBe(201);
    const pendingWorkerJson = (await pendingWorkerResp.json()) as AdminManualRefundDto;
    expect(pendingWorkerJson.status).toBe("PENDING");
    expect(pendingWorkerJson.stripe_refund_id).toBeTruthy();
    expect(pendingWorkerJson.amount_refunded).toBe("4.00");

    await setFakeStripeRefundStatus({
      refundId: pendingWorkerJson.stripe_refund_id!,
      status: "succeeded",
    });
    expect(agePendingRefundsDbState(order1.id, 180).updated_count).toBe(1);
    enqueueRecoverStalePaymentsJob(`e2e_recover_pending_${order1.id}`);

    const ses = await startMockSesServer();
    try {
      await runOutboxWorkerOnce(ses.endpointUrl, {
        stripeMode: true,
        reconciliationAlertEmail: ALERT_EMAIL,
      });

      const afterWorkerDb = inspectCustomerDbState(authenticatedCustomer.email);
      const recoveredPayment = onlyItem(afterWorkerDb.payments, "recovered payment 1");
      expect(recoveredPayment.amount_refunded).toBe("7.00");
      const recoveredRef = afterWorkerDb.refunds.find(
        (r) => r.id === pendingWorkerJson.refund_id,
      )!;
      expect(recoveredRef.status).toBe("SUCCEEDED");

      // 4. Pending refund converged via signed Stripe `charge.refunded` webhook
      await queueFakeStripeRefundRule({ action: "pending" });
      const pendingWhResp = await adminApiRequest(
        request,
        "POST",
        `/api/v1/admin/orders/${order1.id}/refunds`,
        managerToken,
        { amount: "2.00", reason: "Pending webhook recovery refund 3" },
        STRIPE_BACKEND_ORIGIN,
        { "Idempotency-Key": `e2e-stripe-pending-wh-${order1.id}` },
      );
      expect(pendingWhResp.status()).toBe(201);
      const pendingWhJson = (await pendingWhResp.json()) as AdminManualRefundDto;
      expect(pendingWhJson.status).toBe("PENDING");
      expect(pendingWhJson.amount_refunded).toBe("7.00");

      await setFakeStripeRefundStatus({
        refundId: pendingWhJson.stripe_refund_id!,
        status: "succeeded",
      });

      const webhookResp = await sendSignedStripeWebhook(
        request,
        {
          id: `evt_mock_charge_refunded_${order1.id}`,
          type: "charge.refunded",
          data: {
            object: {
              id: `ch_mock_${order1.id}`,
              object: "charge",
              payment_intent: payment1.stripe_payment_intent_id,
              currency: "eur",
              amount: toEurCents(order1Total),
              amount_captured: toEurCents(order1Total),
              amount_refunded: 900,
              metadata: { order_id: order1.id },
              refunds: {
                object: "list",
                data: [
                  {
                    id: pendingWhJson.stripe_refund_id,
                    object: "refund",
                    amount: 200,
                    currency: "eur",
                    payment_intent: payment1.stripe_payment_intent_id,
                    status: "succeeded",
                    metadata: {
                      idempotency_key: `refund_${pendingWhJson.refund_id}`,
                    },
                  },
                ],
              },
            },
          },
        },
        STRIPE_BACKEND_ORIGIN,
      );
      expect(webhookResp.status(), await webhookResp.text()).toBe(200);
      expect((await webhookResp.json()).outcome).toBe("refund_synced");

      const afterWhDb = inspectCustomerDbState(authenticatedCustomer.email);
      expect(onlyItem(afterWhDb.payments, "webhook synced payment").amount_refunded).toBe("9.00");
      expect(
        afterWhDb.refunds.find((r) => r.id === pendingWhJson.refund_id)?.status,
      ).toBe("SUCCEEDED");

      // 5. Daily Reconciliation Pass 1 (`MATCHED`): Stripe net == Ledger net == order1Total - €9.00
      const cleanReconcileKey = `e2e_reconcile_matched_${windowStartEpochSec}`;
      enqueueReconcileStripeJob({
        dedupeKey: cleanReconcileKey,
        periodStart: windowStartIso,
        periodEnd: windowEndIso,
        rerun: false,
      });
      await runOutboxWorkerOnce(ses.endpointUrl, {
        stripeMode: true,
        reconciliationAlertEmail: ALERT_EMAIL,
      });

      const matchedReportResp = await adminApiRequest(
        request,
        "GET",
        "/api/v1/admin/reports/reconciliation?status=MATCHED&limit=5",
        managerToken,
        undefined,
        STRIPE_BACKEND_ORIGIN,
      );
      expect(matchedReportResp.status()).toBe(200);
      const matchedReport = (await matchedReportResp.json()) as AdminReconciliationListDto;
      const matchedRun = matchedReport.items.find(
        (r) => toEurCents(r.ledger_net_eur) === toEurCents(order1Total) - 900,
      );
      expect(matchedRun).toBeDefined();
      expect(matchedRun!.status).toBe("MATCHED");
      expect(matchedRun!.discrepancy_count).toBe(0);
      expect(matchedRun!.stripe_net_eur).toBe(matchedRun!.ledger_net_eur);

      // 6. Quarantine amount mismatch on Order #2 + Out-of-band external Stripe refund -> MISMATCH_FOUND
      await prepareCollectionCheckout(page, {
        productName: SEED_PRODUCTS.sourdough.name,
        quantity: 4,
        slotIndex: 5,
      });
      await page.getByRole("button", { name: "Place Order & Pay" }).click();
      await expect(page.getByTestId("mock-stripe-payment-element")).toBeVisible();
      await page.getByRole("button", { name: /^Pay €\d+\.\d{2}$/ }).click();
      await expect(page.getByRole("heading", { name: "Order Confirmed" })).toBeVisible();

      const twoOrdersDb = inspectCustomerDbState(authenticatedCustomer.email);
      const order2 = twoOrdersDb.orders.find((o) => o.id !== order1.id)!;

      await queueFakeStripeRefundRule({
        action: "amount_mismatch",
        amount_delta_cents: -100,
      });
      const mismatchResp = await adminApiRequest(
        request,
        "POST",
        `/api/v1/admin/orders/${order2.id}/refunds`,
        managerToken,
        { amount: "2.50", reason: "Amount mismatch quarantine test" },
        STRIPE_BACKEND_ORIGIN,
        { "Idempotency-Key": `e2e-stripe-mismatch-${order2.id}` },
      );
      expect(mismatchResp.status()).toBe(409);
      const mismatchErr = (await mismatchResp.json()) as { error: { code: string } };
      expect(mismatchErr.error.code).toBe("REFUND_AMOUNT_MISMATCH");

      const quarantinedDb = inspectCustomerDbState(authenticatedCustomer.email);
      const quarantinedRef = quarantinedDb.refunds.find((r) => r.order_id === order2.id)!;
      expect(quarantinedRef.status).toBe("PENDING");
      expect(quarantinedRef.locked_by).toBe("quarantine:amount_mismatch");
      expect(
        toEurCents(quarantinedDb.payments.find((p) => p.order_id === order2.id)!.amount_refunded),
      ).toBe(0);

      // Create an unrecorded €1.25 refund directly in Stripe Dashboard for Order #1
      await createFakeStripeExternalRefund({
        paymentIntentId: payment1.stripe_payment_intent_id,
        amountCents: 125,
        status: "succeeded",
      });

      // Run worker to verify quarantine durability AND re-run reconciliation -> MISMATCH_FOUND
      agePendingRefundsDbState(order2.id, 180);
      enqueueRecoverStalePaymentsJob(`e2e_recover_quarantine_${order2.id}`);
      enqueueReconcileStripeJob({
        dedupeKey: `e2e_reconcile_mismatch_${windowStartEpochSec}`,
        periodStart: windowStartIso,
        periodEnd: windowEndIso,
        rerun: true,
      });
      await runOutboxWorkerOnce(ses.endpointUrl, {
        stripeMode: true,
        reconciliationAlertEmail: ALERT_EMAIL,
      });
      // Dispatch the newly enqueued RECONCILIATION_MISMATCH_ALERT outbox email via SES
      await runOutboxWorkerOnce(ses.endpointUrl, {
        stripeMode: true,
        reconciliationAlertEmail: ALERT_EMAIL,
      });

      // Quarantined refund must remain quarantined and untouched
      const postMismatchDb = inspectCustomerDbState(authenticatedCustomer.email);
      const stillQuarantined = postMismatchDb.refunds.find((r) => r.id === quarantinedRef.id)!;
      expect(stillQuarantined.status).toBe("PENDING");
      expect(stillQuarantined.locked_by).toBe("quarantine:amount_mismatch");

      const mismatchReportResp = await adminApiRequest(
        request,
        "GET",
        "/api/v1/admin/reports/reconciliation?status=MISMATCH_FOUND&limit=5",
        managerToken,
        undefined,
        STRIPE_BACKEND_ORIGIN,
      );
      expect(mismatchReportResp.status()).toBe(200);
      const mismatchReport = (await mismatchReportResp.json()) as AdminReconciliationListDto;
      expect(mismatchReport.items.length).toBeGreaterThanOrEqual(1);
      const mismatchRun = mismatchReport.items[0]!;
      expect(mismatchRun.status).toBe("MISMATCH_FOUND");
      const discrepancyTypes = mismatchRun.discrepancies.map((d) => String(d.type));
      expect(discrepancyTypes).toContain("MISSING_LOCAL_REFUND");
      expect(discrepancyTypes).toContain("REFUND_AMOUNT_MISMATCH");

      const recState = inspectReconciliationDbState();
      expect(recState.audit_logs.some((a) => a.action === "STRIPE_RECONCILIATION_MISMATCH")).toBe(
        true,
      );
      expect(recState.alert_jobs.some((j) => j.status === "SENT")).toBe(true);

      const alertEmail = ses.emails.find(
        (m) => m.to.includes(ALERT_EMAIL) && m.subject.includes("Stripe reconciliation mismatch alert"),
      );
      expect(alertEmail).toBeDefined();
    } finally {
      await ses.close();
    }
  });
});
