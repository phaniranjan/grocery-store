"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { CustomerAccountHub } from "@/components/storefront/customer-account-hub";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { SubstitutionPreference } from "@/lib/cart/types";
import { normalizeAndValidatePhone } from "@/lib/customers/phone";

function hasUnsafeNextChars(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f || code === 0x5c) {
      return true;
    }
  }
  return false;
}

export function resolveSafeNextPath(rawNext: string | null): string {
  if (!rawNext || hasUnsafeNextChars(rawNext)) {
    return "/cart";
  }
  const trimmed = rawNext.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) {
    return "/cart";
  }
  try {
    const parsed = new URL(trimmed, "https://storefront.local");
    if (parsed.origin !== "https://storefront.local" || !parsed.pathname.startsWith("/")) {
      return "/cart";
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/cart";
  }
}

export function CustomerAuthCard() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const cartCtx = useOptionalStorefrontCart();
  const nextPath = resolveSafeNextPath(searchParams.get("next"));

  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [phone, setPhone] = useState("");
  const [defaultSubPref, setDefaultSubPref] = useState<SubstitutionPreference>("ALLOW_SIMILAR");
  const [marketingOptIn, setMarketingOptIn] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const isAuthenticated = cartCtx?.authStatus === "authenticated" && cartCtx.customer?.user;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!cartCtx) {
      return;
    }

    setErrorMessage(null);

    let normalizedPhone = "";
    const trimmedEmail = email.trim();
    if (mode === "register" && (!firstName.trim() || !lastName.trim())) {
      setErrorMessage("First name and last name are required.");
      return;
    }
    if (!trimmedEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      setErrorMessage("Enter a valid email address.");
      return;
    }
    if (mode === "login" && !password) {
      setErrorMessage("Password is required.");
      return;
    }
    if (mode === "register") {
      if (password.length < 10) {
        setErrorMessage("Password must be at least 10 characters long.");
        return;
      }
      const phoneCheck = normalizeAndValidatePhone(phone);
      if (!phoneCheck.ok) {
        setErrorMessage(phoneCheck.message);
        return;
      }
      normalizedPhone = phoneCheck.normalized;
    }

    setIsSubmitting(true);

    try {
      const result =
        mode === "login"
          ? await cartCtx.loginCustomer(email.trim(), password)
          : await cartCtx.registerCustomer({
              email: email.trim(),
              password,
              first_name: firstName.trim(),
              last_name: lastName.trim(),
              phone: normalizedPhone,
              default_substitution_pref: defaultSubPref,
              marketing_opt_in: marketingOptIn,
            });

      if (!result.ok) {
        setErrorMessage(result.error ?? "Authentication failed.");
        return;
      }

      if (result.mergeOk === false) {
        return;
      }

      router.push(nextPath);
    } finally {
      setIsSubmitting(false);
    }
  }

  if (isAuthenticated && cartCtx?.customer) {
    return <CustomerAccountHub cartCtx={cartCtx} nextPath={nextPath} />;
  }

  return (
    <div className="mx-auto max-w-lg px-4 py-10 sm:px-6">
      <Card className="space-y-6 p-6 sm:p-8">
        <div>
          <Badge tone="brand">Customer Shopping Account</Badge>
          <h1 className="mt-2.5 text-2xl font-bold tracking-tight text-stone-900">
            {mode === "login" ? "Sign in to sync your cart" : "Create your shopper account"}
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Any items currently in your browser cart will automatically merge into your saved
            account cart.
          </p>
        </div>

        <div className="grid grid-cols-2 gap-2 rounded-lg bg-stone-100 p-1">
          <button
            type="button"
            onClick={() => {
              setMode("login");
              setErrorMessage(null);
            }}
            className={
              mode === "login"
                ? "rounded-md bg-white px-3 py-2 text-sm font-semibold text-stone-900 shadow-sm"
                : "rounded-md px-3 py-2 text-sm font-medium text-stone-600 hover:text-stone-900"
            }
          >
            Sign In
          </button>
          <button
            type="button"
            onClick={() => {
              setMode("register");
              setErrorMessage(null);
            }}
            className={
              mode === "register"
                ? "rounded-md bg-white px-3 py-2 text-sm font-semibold text-stone-900 shadow-sm"
                : "rounded-md px-3 py-2 text-sm font-medium text-stone-600 hover:text-stone-900"
            }
          >
            Create Account
          </button>
        </div>

        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          {mode === "register" ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="cust-first-name" className="block text-xs font-semibold text-stone-700">
                  First name
                </label>
                <input
                  id="cust-first-name"
                  type="text"
                  required
                  maxLength={100}
                  value={firstName}
                  onChange={(event) => setFirstName(event.target.value)}
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                />
              </div>
              <div>
                <label htmlFor="cust-last-name" className="block text-xs font-semibold text-stone-700">
                  Last name
                </label>
                <input
                  id="cust-last-name"
                  type="text"
                  required
                  maxLength={100}
                  value={lastName}
                  onChange={(event) => setLastName(event.target.value)}
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                />
              </div>
            </div>
          ) : null}

          <div>
            <label htmlFor="cust-email" className="block text-xs font-semibold text-stone-700">
              Email address
            </label>
            <input
              id="cust-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
            />
          </div>

          <div>
            <label htmlFor="cust-password" className="block text-xs font-semibold text-stone-700">
              Password
            </label>
            <input
              id="cust-password"
              type="password"
              required
              minLength={mode === "register" ? 10 : 1}
              maxLength={128}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
            />
            {mode === "register" ? (
              <p className="mt-1 text-[11px] text-stone-500">
                Minimum 10 characters.
              </p>
            ) : null}
          </div>

          {mode === "register" ? (
            <>
              <div>
                <label htmlFor="cust-phone" className="block text-xs font-semibold text-stone-700">
                  Mobile phone (Ireland)
                </label>
                <input
                  id="cust-phone"
                  type="tel"
                  required
                  maxLength={32}
                  placeholder="+353 87 123 4567"
                  value={phone}
                  onChange={(event) => setPhone(event.target.value)}
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                />
                <p className="mt-1 text-[11px] text-stone-500">
                  Irish (e.g. 087 123 4567 or +353871234567) or international E.164 number.
                </p>
              </div>

              <div>
                <label htmlFor="cust-sub-pref" className="block text-xs font-semibold text-stone-700">
                  Default substitution preference
                </label>
                <select
                  id="cust-sub-pref"
                  value={defaultSubPref}
                  onChange={(event) =>
                    setDefaultSubPref(event.target.value as SubstitutionPreference)
                  }
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                >
                  <option value="ALLOW_SIMILAR">Allow similar replacement</option>
                  <option value="REFUND">Refund unavailable items</option>
                </select>
              </div>

              <label className="flex items-center gap-2 text-xs text-stone-700">
                <input
                  type="checkbox"
                  checked={marketingOptIn}
                  onChange={(event) => setMarketingOptIn(event.target.checked)}
                  className="h-4 w-4 rounded border-stone-300 text-brand-600"
                />
                <span>Receive seasonal offers and store updates</span>
              </label>
            </>
          ) : null}

          {errorMessage ? (
            <p
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
            >
              {errorMessage}
            </p>
          ) : null}

          <Button type="submit" variant="primary" disabled={isSubmitting} className="min-h-11 w-full">
            {isSubmitting
              ? "Please wait..."
              : mode === "login"
                ? "Sign In & Sync Cart"
                : "Create Account & Sync Cart"}
          </Button>
        </form>
      </Card>
    </div>
  );
}
