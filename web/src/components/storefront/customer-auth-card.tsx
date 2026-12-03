"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { SubstitutionPreference } from "@/lib/cart/types";

function resolveSafeNextPath(rawNext: string | null): string {
  if (!rawNext) {
    return "/cart";
  }
  const trimmed = rawNext.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || trimmed.startsWith("/\\")) {
    return "/cart";
  }
  return trimmed;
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
              phone: phone.trim(),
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
    const { user, profile } = cartCtx.customer;
    return (
      <div className="mx-auto max-w-lg px-4 py-10 sm:px-6">
        <Card className="space-y-5 p-6 sm:p-8">
          <Badge tone="brand">Customer Account</Badge>
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-stone-900">
              {profile ? `${profile.first_name} ${profile.last_name}` : user?.email}
            </h1>
            <p className="mt-1 text-sm text-stone-600">{user?.email}</p>
          </div>

          {cartCtx.pendingMergeError || cartCtx.pendingGuestCount > 0 ? (
            <div
              role="alert"
              className="space-y-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-950"
            >
              <p className="font-bold">
                Signed in, but your browser cart could not be merged yet.
              </p>
              <p>
                {cartCtx.pendingMergeError ??
                  `You have ${cartCtx.pendingGuestCount} unsynced item(s) saved locally in this browser.`}
              </p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="primary"
                  disabled={cartCtx.isMutating}
                  onClick={async () => {
                    const retry = await cartCtx.retryGuestMerge();
                    if (retry.ok) {
                      router.push(nextPath);
                    }
                  }}
                  className="min-h-9 px-3 py-1.5 text-xs"
                >
                  Retry Cart Merge
                </Button>
                <Link
                  href="/cart"
                  className="inline-flex min-h-9 items-center justify-center rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-semibold text-stone-900 hover:bg-stone-50"
                >
                  View Saved Cart
                </Link>
              </div>
            </div>
          ) : null}

          <div className="flex flex-wrap gap-3">
            <Link
              href="/cart"
              className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-brand-700"
            >
              View Shopping Cart ({cartCtx.itemCount})
            </Link>
            <Button
              type="button"
              variant="secondary"
              disabled={cartCtx.isMutating}
              onClick={() => void cartCtx.logoutCustomer()}
            >
              Sign Out
            </Button>
          </div>
        </Card>
      </div>
    );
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

        <form onSubmit={handleSubmit} className="space-y-4">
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
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
            />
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
                  placeholder="+353871234567"
                  value={phone}
                  onChange={(event) => setPhone(event.target.value)}
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900"
                />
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
