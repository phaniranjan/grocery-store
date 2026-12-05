import { expect, type Page } from "@playwright/test";

export const FAKE_STRIPE_ORIGIN =
  process.env.E2E_FAKE_STRIPE_ORIGIN?.trim() || "http://127.0.0.1:8002";

export type MockConfirmStep =
  | { type: "card_declined"; message?: string }
  | { type: "3ds_redirect_fail" }
  | { type: "3ds_redirect_succeed" }
  | { type: "succeed_direct" }
  | { type: "succeed_with_sync_503" };

export async function resetFakeStripeServer(): Promise<void> {
  const resp = await fetch(`${FAKE_STRIPE_ORIGIN}/__control/reset`, { method: "POST" });
  expect(resp.ok).toBe(true);
}

export async function queueFakeStripeCreateRule(rule: Record<string, unknown>): Promise<void> {
  const resp = await fetch(`${FAKE_STRIPE_ORIGIN}/__control/queue-create-rule`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(rule),
  });
  expect(resp.ok).toBe(true);
}

export async function queueFakeStripeRetrieveRule(rule: Record<string, unknown>): Promise<void> {
  const resp = await fetch(`${FAKE_STRIPE_ORIGIN}/__control/queue-retrieve-rule`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(rule),
  });
  expect(resp.ok).toBe(true);
}

export async function setFakeStripeIntentStatus(params: {
  orderId?: string;
  paymentIntentId?: string;
  status: "requires_payment_method" | "requires_action" | "succeeded" | "canceled";
}): Promise<void> {
  const resp = await fetch(`${FAKE_STRIPE_ORIGIN}/__control/set-intent-status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      order_id: params.orderId,
      payment_intent_id: params.paymentIntentId,
      status: params.status,
    }),
  });
  expect(resp.ok).toBe(true);
}

export async function inspectFakeStripeServer(): Promise<{
  create_calls: number;
  retrieve_calls: number;
  intents_by_id: Record<
    string,
    {
      id: string;
      status: string;
      amount: number;
      amount_received: number;
      currency: string;
      metadata: Record<string, string>;
    }
  >;
}> {
  const resp = await fetch(`${FAKE_STRIPE_ORIGIN}/__control/inspect`, { method: "GET" });
  expect(resp.ok).toBe(true);
  return (await resp.json()) as {
    create_calls: number;
    retrieve_calls: number;
    intents_by_id: Record<
      string,
      {
        id: string;
        status: string;
        amount: number;
        amount_received: number;
        currency: string;
        metadata: Record<string, string>;
      }
    >;
  };
}

export async function installMockStripeJs(
  page: Page,
  confirmQueue: MockConfirmStep[],
): Promise<void> {
  await page.route("https://hooks.stripe.com/mock-3ds*", async (route) => {
    const reqUrl = new URL(route.request().url());
    const returnTo = reqUrl.searchParams.get("return_to");
    if (!returnTo) {
      await route.abort();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "text/html",
      body: `<!doctype html><html><body><p>Mock 3DS Challenge</p><script>window.location.replace(${JSON.stringify(returnTo)});</script></body></html>`,
    });
  });

  await page.exposeFunction(
    "__e2eStripeConfirmStep",
    async (clientSecret: string, returnUrl: string) => {
      const piId = clientSecret.split("_secret_")[0] ?? clientSecret;
      const step = confirmQueue.shift();
      if (!step) {
        throw new Error("No mock Stripe confirm step queued in test.");
      }

      if (step.type === "card_declined") {
        await setFakeStripeIntentStatus({
          paymentIntentId: piId,
          status: "requires_payment_method",
        });
        return {
          result: {
            error: {
              type: "card_error",
              code: "card_declined",
              message:
                step.message ?? "Your card was declined. Please check your details and retry.",
            },
          },
        };
      }

      if (step.type === "3ds_redirect_fail") {
        await setFakeStripeIntentStatus({
          paymentIntentId: piId,
          status: "requires_payment_method",
        });
        const separator = returnUrl.includes("?") ? "&" : "?";
        const destination = `${returnUrl}${separator}redirect_status=requires_payment_method`;
        return {
          redirectTo: `https://hooks.stripe.com/mock-3ds?return_to=${encodeURIComponent(destination)}`,
        };
      }

      if (step.type === "3ds_redirect_succeed") {
        await setFakeStripeIntentStatus({
          paymentIntentId: piId,
          status: "succeeded",
        });
        const separator = returnUrl.includes("?") ? "&" : "?";
        const destination = `${returnUrl}${separator}redirect_status=succeeded`;
        return {
          redirectTo: `https://hooks.stripe.com/mock-3ds?return_to=${encodeURIComponent(destination)}`,
        };
      }

      if (step.type === "succeed_with_sync_503") {
        await setFakeStripeIntentStatus({
          paymentIntentId: piId,
          status: "succeeded",
        });
        await queueFakeStripeRetrieveRule({ action: "http_503" });
        return {
          result: {
            paymentIntent: { id: piId, status: "succeeded" },
          },
        };
      }

      await setFakeStripeIntentStatus({
        paymentIntentId: piId,
        status: "succeeded",
      });
      return {
        result: {
          paymentIntent: { id: piId, status: "succeeded" },
        },
      };
    },
  );

  await page.route("https://js.stripe.com/v3", async (route) => {
    const mockStripeJs = `
      window.Stripe = function MockStripe(publishableKey) {
        return {
          publishableKey: publishableKey,
          elements: function(options) {
            const clientSecret = options && options.clientSecret ? options.clientSecret : "";
            return {
              clientSecret: clientSecret,
              create: function(type) {
                return {
                  mount: function(container) {
                    const el = typeof container === "string"
                      ? document.querySelector(container)
                      : container;
                    if (!el) return;
                    el.innerHTML = "";
                    const badge = document.createElement("div");
                    badge.setAttribute("data-testid", "mock-stripe-payment-element");
                    badge.setAttribute("data-client-secret", clientSecret);
                    badge.textContent = "Mock Stripe Payment Element Ready (" + type + ")";
                    el.appendChild(badge);
                  },
                  unmount: function() {},
                  destroy: function() {}
                };
              }
            };
          },
          confirmPayment: async function(opts) {
            const secret = opts && opts.elements ? opts.elements.clientSecret : "";
            const returnUrl = opts && opts.confirmParams ? opts.confirmParams.return_url : "";
            const outcome = await window.__e2eStripeConfirmStep(secret, returnUrl);
            if (outcome && outcome.redirectTo) {
              window.location.assign(outcome.redirectTo);
              return await new Promise(function() {});
            }
            return outcome.result;
          }
        };
      };
    `;
    await route.fulfill({
      status: 200,
      contentType: "application/javascript",
      body: mockStripeJs,
    });
  });
}
