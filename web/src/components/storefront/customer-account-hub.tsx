"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AddressForm } from "@/components/storefront/address-form";
import { CustomerLoyaltyWallet } from "@/components/storefront/customer-loyalty-wallet";
import type { StorefrontCartContextValue } from "@/components/storefront/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { normalizeAndValidatePhone } from "@/lib/customers/phone";
import type {
  CreateCustomerAddressRequest,
  CustomerAddressResponse,
  CustomerProfileResponse,
  SubstitutionPreference,
} from "@/lib/customers/types";

async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload.error?.message) {
      return payload.error.message;
    }
  } catch {
    // Keep fallback error
  }
  return fallback;
}

export function CustomerAccountHub({
  cartCtx,
  nextPath,
}: {
  cartCtx: StorefrontCartContextValue;
  nextPath: string;
}) {
  const router = useRouter();
  const user = cartCtx.customer?.user;
  const initialProfile = cartCtx.customer?.profile;

  const [firstName, setFirstName] = useState(initialProfile?.first_name ?? "");
  const [lastName, setLastName] = useState(initialProfile?.last_name ?? "");
  const [phone, setPhone] = useState(initialProfile?.phone ?? "");
  const [defaultSubPref, setDefaultSubPref] = useState<SubstitutionPreference>(
    initialProfile?.default_substitution_pref ?? "ALLOW_SIMILAR",
  );
  const [marketingOptIn, setMarketingOptIn] = useState(initialProfile?.marketing_opt_in ?? false);
  const [isSavingProfile, setIsSavingProfile] = useState(false);
  const [profileNotice, setProfileNotice] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  const [addresses, setAddresses] = useState<CustomerAddressResponse[]>([]);
  const [addressesLoading, setAddressesLoading] = useState(true);
  const [addressError, setAddressError] = useState<string | null>(null);
  const [isMutatingAddress, setIsMutatingAddress] = useState(false);

  const applyProfileFields = useCallback((profile: CustomerProfileResponse) => {
    setFirstName(profile.first_name);
    setLastName(profile.last_name);
    setPhone(profile.phone);
    setDefaultSubPref(profile.default_substitution_pref);
    setMarketingOptIn(profile.marketing_opt_in);
  }, []);

  const markSessionExpiredRef = useRef(cartCtx.markSessionExpired);
  markSessionExpiredRef.current = cartCtx.markSessionExpired;

  const loadAccountData = useCallback(async () => {
    setAddressesLoading(true);
    setAddressError(null);
    try {
      const [profileResp, addressesResp] = await Promise.all([
        fetch("/api/customer/profile", { method: "GET", cache: "no-store" }),
        fetch("/api/customer/addresses", { method: "GET", cache: "no-store" }),
      ]);

      if (profileResp.status === 401 || addressesResp.status === 401) {
        await markSessionExpiredRef.current();
        return;
      }

      if (profileResp.ok) {
        const loadedProfile = (await profileResp.json()) as CustomerProfileResponse;
        applyProfileFields(loadedProfile);
      }

      if (addressesResp.ok) {
        setAddresses((await addressesResp.json()) as CustomerAddressResponse[]);
      } else if (addressesResp.status !== 404) {
        setAddressError(
          await readErrorMessage(addressesResp, "Unable to load saved delivery addresses."),
        );
      }
    } catch {
      setAddressError("Network error while loading your saved addresses.");
    } finally {
      setAddressesLoading(false);
    }
  }, [applyProfileFields]);

  useEffect(() => {
    void loadAccountData();
  }, [loadAccountData]);

  async function handleSaveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setProfileNotice(null);
    setProfileError(null);

    const phoneCheck = normalizeAndValidatePhone(phone);
    if (!phoneCheck.ok) {
      setProfileError(phoneCheck.message);
      return;
    }

    setIsSavingProfile(true);
    try {
      const resp = await fetch("/api/customer/profile", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          first_name: firstName.trim(),
          last_name: lastName.trim(),
          phone: phoneCheck.normalized,
          default_substitution_pref: defaultSubPref,
          marketing_opt_in: marketingOptIn,
        }),
      });
      if (resp.status === 401) {
        await cartCtx.markSessionExpired();
        return;
      }
      if (!resp.ok) {
        setProfileError(await readErrorMessage(resp, "Unable to save profile updates."));
        return;
      }
      const updated = (await resp.json()) as CustomerProfileResponse;
      applyProfileFields(updated);
      setProfileNotice("Profile preferences saved.");
      await cartCtx.refreshCart();
    } catch {
      setProfileError("Network error while saving profile preferences.");
    } finally {
      setIsSavingProfile(false);
    }
  }

  async function handleAddAddress(
    payload: CreateCustomerAddressRequest,
  ): Promise<{ ok: boolean; error?: string }> {
    setIsMutatingAddress(true);
    setAddressError(null);
    try {
      const resp = await fetch("/api/customer/addresses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.status === 401) {
        await cartCtx.markSessionExpired();
        return { ok: false, error: "Your session has expired. Please sign in again." };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error: await readErrorMessage(resp, "Unable to save delivery address."),
        };
      }
      const created = (await resp.json()) as CustomerAddressResponse;
      setAddresses((prev) => {
        const nextBase = created.is_default
          ? prev.map((entry) => ({ ...entry, is_default: false }))
          : prev;
        return [...nextBase, created];
      });
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while saving delivery address." };
    } finally {
      setIsMutatingAddress(false);
    }
  }

  async function handleSetDefaultAddress(addressId: string) {
    setIsMutatingAddress(true);
    setAddressError(null);
    try {
      const resp = await fetch(`/api/customer/addresses/${addressId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_default: true }),
      });
      if (resp.status === 401) {
        await cartCtx.markSessionExpired();
        return;
      }
      if (!resp.ok) {
        setAddressError(await readErrorMessage(resp, "Unable to update default address."));
        return;
      }
      const updated = (await resp.json()) as CustomerAddressResponse;
      setAddresses((prev) =>
        prev.map((entry) =>
          entry.id === updated.id ? updated : { ...entry, is_default: false },
        ),
      );
    } catch {
      setAddressError("Network error while updating default address.");
    } finally {
      setIsMutatingAddress(false);
    }
  }

  async function handleDeleteAddress(addressId: string) {
    setIsMutatingAddress(true);
    setAddressError(null);
    try {
      const resp = await fetch(`/api/customer/addresses/${addressId}`, {
        method: "DELETE",
      });
      if (resp.status === 401) {
        await cartCtx.markSessionExpired();
        return;
      }
      if (!resp.ok && resp.status !== 204) {
        setAddressError(await readErrorMessage(resp, "Unable to remove address."));
        return;
      }
      setAddresses((prev) => prev.filter((entry) => entry.id !== addressId));
    } catch {
      setAddressError("Network error while removing address.");
    } finally {
      setIsMutatingAddress(false);
    }
  }

  const displayName =
    firstName.trim() || lastName.trim()
      ? `${firstName.trim()} ${lastName.trim()}`.trim()
      : user?.email ?? "Customer Account";

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8 sm:px-6 sm:py-10">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-stone-200 pb-6">
        <div>
          <Badge tone="brand">Customer Account</Badge>
          <h1 className="mt-2.5 text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl">
            {displayName}
          </h1>
          {user?.email ? <p className="mt-1 text-sm text-stone-600">{user.email}</p> : null}
        </div>

        <div className="flex flex-wrap gap-2.5">
          <Link
            href="/cart"
            className="inline-flex min-h-10 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700"
          >
            View Shopping Cart ({cartCtx.itemCount})
          </Link>
          {cartCtx.itemCount > 0 ? (
            <Link
              href="/checkout"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-brand-600 bg-brand-50 px-4 py-2 text-sm font-semibold text-brand-900 hover:bg-brand-100"
            >
              Checkout
            </Link>
          ) : null}
          <Link
            href="/orders"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50"
          >
            My Orders
          </Link>
          <Link
            href="/account/notifications"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50"
          >
            Notification Preferences
          </Link>
          <Button
            type="button"
            variant="secondary"
            disabled={cartCtx.isMutating}
            onClick={() => void cartCtx.logoutCustomer()}
            className="min-h-10 px-4 py-2 text-sm"
          >
            Sign Out
          </Button>
        </div>
      </div>

      {cartCtx.pendingMergeError || cartCtx.pendingGuestCount > 0 ? (
        <div
          role="alert"
          className="space-y-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-950"
        >
          <p className="font-bold">Signed in, but your browser cart could not be merged yet.</p>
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

      <div className="grid gap-6 lg:grid-cols-2 lg:items-start">
        <Card className="space-y-5 p-5 sm:p-6">
          <div>
            <h2 className="text-lg font-bold text-stone-900">Profile &amp; Preferences</h2>
            <p className="mt-1 text-xs text-stone-600">
              Contact number and substitution defaults used during picking and delivery.
            </p>
          </div>

          <form onSubmit={handleSaveProfile} className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="account-first-name"
                  className="block text-xs font-semibold text-stone-700"
                >
                  First name
                </label>
                <input
                  id="account-first-name"
                  type="text"
                  required
                  value={firstName}
                  onChange={(event) => {
                    setFirstName(event.target.value);
                    setProfileNotice(null);
                  }}
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                />
              </div>
              <div>
                <label
                  htmlFor="account-last-name"
                  className="block text-xs font-semibold text-stone-700"
                >
                  Last name
                </label>
                <input
                  id="account-last-name"
                  type="text"
                  required
                  value={lastName}
                  onChange={(event) => {
                    setLastName(event.target.value);
                    setProfileNotice(null);
                  }}
                  className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
                />
              </div>
            </div>

            <div>
              <label htmlFor="account-phone" className="block text-xs font-semibold text-stone-700">
                Mobile phone (Ireland)
              </label>
              <input
                id="account-phone"
                type="tel"
                required
                maxLength={32}
                value={phone}
                onChange={(event) => {
                  setPhone(event.target.value);
                  setProfileNotice(null);
                }}
                className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              />
              <p className="mt-1 text-[11px] text-stone-500">
                Irish (e.g. 087 123 4567 or +353871234567) or international E.164 number.
              </p>
            </div>

            <div>
              <label
                htmlFor="account-sub-pref"
                className="block text-xs font-semibold text-stone-700"
              >
                Default substitution preference
              </label>
              <select
                id="account-sub-pref"
                value={defaultSubPref}
                onChange={(event) => {
                  setDefaultSubPref(event.target.value as SubstitutionPreference);
                  setProfileNotice(null);
                }}
                className="mt-1 h-10 w-full rounded-lg border border-stone-300 bg-white px-3 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
              >
                <option value="ALLOW_SIMILAR">Allow similar replacement</option>
                <option value="REFUND">Refund unavailable items</option>
              </select>
            </div>

            <label className="flex items-center gap-2 text-xs text-stone-700">
              <input
                type="checkbox"
                checked={marketingOptIn}
                onChange={(event) => {
                  setMarketingOptIn(event.target.checked);
                  setProfileNotice(null);
                }}
                className="h-4 w-4 rounded border-stone-300 text-brand-600"
              />
              <span>Receive seasonal offers and store updates</span>
            </label>

            {profileNotice ? (
              <p
                role="status"
                className="rounded-lg border border-brand-600/20 bg-brand-50 px-3 py-2 text-xs font-medium text-brand-900"
              >
                {profileNotice}
              </p>
            ) : null}

            {profileError ? (
              <p
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
              >
                {profileError}
              </p>
            ) : null}

            <Button type="submit" variant="primary" disabled={isSavingProfile} className="min-h-10">
              {isSavingProfile ? "Saving..." : "Save Profile"}
            </Button>
          </form>
        </Card>

        <div className="space-y-5">
          <Card className="space-y-4 p-5 sm:p-6">
            <div>
              <h2 className="text-lg font-bold text-stone-900">Saved Delivery Addresses</h2>
              <p className="mt-1 text-xs text-stone-600">
                Irish Eircodes are checked for local delivery serviceability at checkout.
              </p>
            </div>

            {addressError ? (
              <p
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
              >
                {addressError}
              </p>
            ) : null}

            {addressesLoading ? (
              <p className="text-xs text-stone-500">Loading saved addresses...</p>
            ) : addresses.length === 0 ? (
              <p className="rounded-lg border border-stone-200 bg-stone-50 px-3.5 py-3 text-xs text-stone-600">
                No delivery addresses saved yet. Add one below for home delivery checkout.
              </p>
            ) : (
              <ul className="space-y-3">
                {addresses.map((address) => (
                  <li
                    key={address.id}
                    className="rounded-xl border border-stone-200 bg-stone-50/70 p-3.5 text-sm"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-bold text-stone-900">{address.label}</span>
                          {address.is_default ? <Badge tone="brand">Default</Badge> : null}
                        </div>
                        <p className="mt-1 text-xs text-stone-700">{address.line_1}</p>
                        {address.line_2 ? (
                          <p className="text-xs text-stone-600">{address.line_2}</p>
                        ) : null}
                        <p className="text-xs text-stone-600">
                          {address.city}, Co. {address.county} · {address.eircode}
                        </p>
                        {address.delivery_notes ? (
                          <p className="mt-1 text-[11px] text-stone-500">
                            Note: {address.delivery_notes}
                          </p>
                        ) : null}
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {!address.is_default ? (
                          <Button
                            type="button"
                            variant="secondary"
                            disabled={isMutatingAddress}
                            onClick={() => void handleSetDefaultAddress(address.id)}
                            className="min-h-8 px-2.5 py-1 text-xs"
                          >
                            Set Default
                          </Button>
                        ) : null}
                        <Button
                          type="button"
                          variant="ghost"
                          disabled={isMutatingAddress}
                          onClick={() => void handleDeleteAddress(address.id)}
                          className="min-h-8 px-2.5 py-1 text-xs text-red-700 hover:bg-red-50 hover:text-red-900"
                        >
                          Remove
                        </Button>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card className="space-y-4 p-5 sm:p-6">
            <h3 className="text-base font-bold text-stone-900">Add Delivery Address</h3>
            {addressesLoading ? (
              <p className="text-xs text-stone-500">Loading delivery address form...</p>
            ) : (
              <AddressForm
                idPrefix="account-addr"
                isSubmitting={isMutatingAddress}
                defaultIsDefault={addresses.length === 0}
                onSubmitAddress={handleAddAddress}
              />
            )}
          </Card>
        </div>
      </div>

      <CustomerLoyaltyWallet />
    </div>
  );
}
