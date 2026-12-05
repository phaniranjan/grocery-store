"use client";

export interface StripePaymentElementOptions {
  layout?: "tabs" | "accordion";
}

export interface StripePaymentElementInstance {
  mount: (domElement: string | HTMLElement) => void;
  unmount?: () => void;
  destroy?: () => void;
}

export interface StripeElementsInstance {
  create: (type: "payment", options?: StripePaymentElementOptions) => StripePaymentElementInstance;
}

export interface StripeConfirmPaymentResult {
  error?: {
    message?: string;
    type?: string;
    code?: string;
  };
  paymentIntent?: {
    id: string;
    status: string;
  };
}

export interface StripeJsInstance {
  elements: (options: {
    clientSecret: string;
    appearance?: { theme?: "stripe" | "night" | "flat" };
  }) => StripeElementsInstance;
  confirmPayment: (options: {
    elements: StripeElementsInstance;
    confirmParams: { return_url: string };
    redirect: "if_required" | "always";
  }) => Promise<StripeConfirmPaymentResult>;
}

type StripeConstructor = (publishableKey: string) => StripeJsInstance;

const STRIPE_JS_URL = "https://js.stripe.com/v3";
let stripeScriptPromise: Promise<StripeConstructor> | null = null;

function readWindowStripe(): StripeConstructor | null {
  if (typeof window === "undefined") {
    return null;
  }
  const candidate = (window as unknown as { Stripe?: unknown }).Stripe;
  return typeof candidate === "function" ? (candidate as StripeConstructor) : null;
}

function loadStripeScript(): Promise<StripeConstructor> {
  const existingGlobal = readWindowStripe();
  if (existingGlobal) {
    return Promise.resolve(existingGlobal);
  }

  if (stripeScriptPromise) {
    return stripeScriptPromise;
  }

  stripeScriptPromise = new Promise<StripeConstructor>((resolve, reject) => {
    const existingTag = document.querySelector<HTMLScriptElement>(
      `script[src="${STRIPE_JS_URL}"]`,
    );

    const handleLoaded = () => {
      const ctor = readWindowStripe();
      if (ctor) {
        resolve(ctor);
      } else {
        stripeScriptPromise = null;
        reject(new Error("Stripe.js loaded without exposing window.Stripe."));
      }
    };

    const handleError = () => {
      stripeScriptPromise = null;
      reject(new Error("Unable to load Stripe.js from https://js.stripe.com/v3."));
    };

    if (existingTag) {
      existingTag.addEventListener("load", handleLoaded, { once: true });
      existingTag.addEventListener("error", handleError, { once: true });
      return;
    }

    const script = document.createElement("script");
    script.src = STRIPE_JS_URL;
    script.async = true;
    script.addEventListener("load", handleLoaded, { once: true });
    script.addEventListener("error", handleError, { once: true });
    document.head.appendChild(script);
  });

  return stripeScriptPromise;
}

export async function loadStripeClient(publishableKey: string): Promise<StripeJsInstance> {
  const ctor = await loadStripeScript();
  return ctor(publishableKey);
}
