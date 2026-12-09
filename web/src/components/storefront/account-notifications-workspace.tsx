"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { useOptionalStorefrontCart } from "@/components/storefront/cart-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  CustomerNotificationHistoryResponse,
  CustomerNotificationItemResponse,
  NotificationCategory,
  NotificationPreferencesResponse,
  NotificationStatus,
} from "@/lib/notifications/types";

async function readBffError(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload.error?.message) {
      return payload.error.message;
    }
  } catch {
    // Keep fallback message
  }
  return fallback;
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString("en-IE", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function formatStatusLabel(status: NotificationStatus): {
  label: string;
  tone: "neutral" | "brand" | "amber" | "red";
} {
  switch (status) {
    case "SENT":
      return { label: "Sent", tone: "brand" };
    case "PENDING":
      return { label: "Queued", tone: "neutral" };
    case "FAILED":
    case "DEAD_LETTER":
      return { label: "Delivery Issue", tone: "red" };
    case "SKIPPED":
      return { label: "Not Sent (Preferences)", tone: "amber" };
  }
}

export function AccountNotificationsWorkspace() {
  const cartContext = useOptionalStorefrontCart();
  const authStatus = cartContext?.authStatus ?? "authenticated";
  const markSessionExpiredRef = useRef(cartContext?.markSessionExpired);
  markSessionExpiredRef.current = cartContext?.markSessionExpired;

  const [prefs, setPrefs] = useState<NotificationPreferencesResponse | null>(null);
  const [transactionalEnabled, setTransactionalEnabled] = useState(true);
  const [marketingConsent, setMarketingConsent] = useState(false);

  const [categoryFilter, setCategoryFilter] = useState<NotificationCategory | "ALL">("ALL");
  const [historyPage, setHistoryPage] = useState<CustomerNotificationHistoryResponse | null>(null);
  const [offset, setOffset] = useState(0);

  const [isLoading, setIsLoading] = useState(true);
  const [isSavingPrefs, setIsSavingPrefs] = useState(false);
  const [isUpdatingConsent, setIsUpdatingConsent] = useState(false);
  const [unauthorized, setUnauthorized] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadData = useCallback(
    async (targetOffset: number, targetCategory: NotificationCategory | "ALL") => {
      setIsLoading(true);
      setErrorMessage(null);
      setUnauthorized(false);

      const categoryQuery = targetCategory !== "ALL" ? `&category=${targetCategory}` : "";
      try {
        const [prefsResp, histResp] = await Promise.all([
          fetch("/api/notifications/preferences", { cache: "no-store" }),
          fetch(`/api/notifications/history?limit=15&offset=${targetOffset}${categoryQuery}`, {
            cache: "no-store",
          }),
        ]);

        if (prefsResp.status === 401 || histResp.status === 401) {
          setUnauthorized(true);
          void markSessionExpiredRef.current?.();
          return;
        }

        if (!prefsResp.ok) {
          setErrorMessage(
            await readBffError(prefsResp, "Unable to load notification preferences right now."),
          );
          return;
        }
        const loadedPrefs = (await prefsResp.json()) as NotificationPreferencesResponse;
        setPrefs(loadedPrefs);
        setTransactionalEnabled(loadedPrefs.transactional_email_enabled);
        setMarketingConsent(loadedPrefs.marketing_email_consent);

        if (!histResp.ok) {
          setErrorMessage(
            await readBffError(histResp, "Unable to load notification history right now."),
          );
          return;
        }
        setHistoryPage((await histResp.json()) as CustomerNotificationHistoryResponse);
      } catch {
        setErrorMessage("Network error while loading your notification settings.");
      } finally {
        setIsLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    if (authStatus === "guest") {
      setIsLoading(false);
      setUnauthorized(true);
      return;
    }
    if (authStatus === "loading") {
      return;
    }
    void loadData(offset, categoryFilter);
  }, [authStatus, categoryFilter, loadData, offset]);

  async function handleSaveTransactionalPreference(nextEnabled: boolean) {
    setNotice(null);
    setErrorMessage(null);
    setIsSavingPrefs(true);
    try {
      const resp = await fetch("/api/notifications/preferences", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          transactional_email_enabled: nextEnabled,
          consent_source: "NOTIFICATIONS_PAGE",
        }),
      });
      if (resp.status === 401) {
        setUnauthorized(true);
        void markSessionExpiredRef.current?.();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(
          await readBffError(resp, "Unable to update transactional email preference."),
        );
        return;
      }
      const updated = (await resp.json()) as NotificationPreferencesResponse;
      setPrefs(updated);
      setTransactionalEnabled(updated.transactional_email_enabled);
      setMarketingConsent(updated.marketing_email_consent);
      setNotice(
        updated.transactional_email_enabled
          ? "Transactional email notifications are enabled."
          : "Non-essential transactional order emails paused. Security notices remain active.",
      );
    } catch {
      setErrorMessage("Network error while saving your preference.");
    } finally {
      setIsSavingPrefs(false);
    }
  }

  async function handleMarketingConsentChange(consentGranted: boolean) {
    setNotice(null);
    setErrorMessage(null);
    setIsUpdatingConsent(true);
    try {
      const resp = await fetch("/api/notifications/consent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          consent_granted: consentGranted,
          source: "NOTIFICATIONS_PAGE",
        }),
      });
      if (resp.status === 401) {
        setUnauthorized(true);
        void markSessionExpiredRef.current?.();
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await readBffError(resp, "Unable to update marketing consent."));
        return;
      }
      const updated = (await resp.json()) as NotificationPreferencesResponse;
      setPrefs(updated);
      setTransactionalEnabled(updated.transactional_email_enabled);
      setMarketingConsent(updated.marketing_email_consent);
      setNotice(
        updated.marketing_email_consent
          ? "Marketing email consent granted. You can withdraw consent at any time."
          : "Marketing consent withdrawn. You will no longer receive promotional emails; transactional order updates remain unaffected.",
      );
    } catch {
      setErrorMessage("Network error while recording marketing consent.");
    } finally {
      setIsUpdatingConsent(false);
    }
  }

  if (authStatus === "guest" || unauthorized) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-12">
        <Card className="space-y-4 p-6 text-center">
          <h1 className="text-xl font-bold text-stone-900">Sign in to manage notifications</h1>
          <p className="text-sm text-stone-600">
            Access your transactional email settings, marketing consent record, and message history.
          </p>
          <div className="flex justify-center gap-3">
            <Link
              href="/account?next=%2Faccount%2Fnotifications"
              className="inline-flex min-h-10 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700"
            >
              Sign In
            </Link>
            <Link
              href="/catalogue"
              className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50"
            >
              Browse Catalogue
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  const items: CustomerNotificationItemResponse[] = historyPage?.items ?? [];
  const total = historyPage?.total ?? 0;

  return (
    <div className="mx-auto max-w-5xl space-y-6 px-4 py-8 sm:px-6 lg:px-8">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-stone-200 pb-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-brand-700">
            Customer Engagement &amp; Privacy
          </p>
          <h1 className="mt-1 font-display text-2xl font-bold text-stone-900">
            Notifications &amp; Marketing Consent
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Manage operational order emails separately from promotional marketing communications.
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Link
            href="/account"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50"
          >
            Back to Account
          </Link>
          <Link
            href="/orders"
            className="inline-flex min-h-10 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50"
          >
            My Orders
          </Link>
        </div>
      </div>

      {notice ? (
        <p
          role="status"
          aria-live="polite"
          className="rounded-lg border border-brand-600/20 bg-brand-50 px-4 py-3 text-sm font-medium text-brand-900"
        >
          {notice}
        </p>
      ) : null}

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-800"
        >
          {errorMessage}
        </p>
      ) : null}

      {isLoading ? (
        <Card className="p-6 text-sm text-stone-600">Loading notification preferences and history...</Card>
      ) : (
        <>
          <div className="grid gap-6 lg:grid-cols-2">
            <Card className="space-y-4 p-5 sm:p-6">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <Badge tone="brand">Transactional</Badge>
                  <h2 className="mt-2 text-lg font-bold text-stone-900">
                    Order &amp; Account Updates
                  </h2>
                </div>
                <Badge tone={transactionalEnabled ? "brand" : "amber"}>
                  {transactionalEnabled ? "Enabled" : "Paused"}
                </Badge>
              </div>
              <p className="text-xs leading-relaxed text-stone-600">
                Includes order confirmation, payment authentication notices, out-for-delivery and
                collection updates, delivery issues, and refund/return status changes. Withdrawing
                marketing consent never disables these essential order emails.
              </p>

              <div className="flex items-center justify-between rounded-xl border border-stone-200 bg-stone-50 p-3.5">
                <label
                  htmlFor="toggle-transactional-email"
                  className="text-sm font-semibold text-stone-900"
                >
                  Transactional email notifications
                </label>
                <input
                  id="toggle-transactional-email"
                  type="checkbox"
                  checked={transactionalEnabled}
                  disabled={isSavingPrefs}
                  onChange={(e) => {
                    const nextVal = e.target.checked;
                    setTransactionalEnabled(nextVal);
                    void handleSaveTransactionalPreference(nextVal);
                  }}
                  className="h-5 w-5 rounded border-stone-300 text-brand-600 focus-visible:ring-2 focus-visible:ring-brand-600"
                />
              </div>

              <div className="rounded-xl border border-dashed border-stone-200 bg-stone-50/70 p-3 text-xs text-stone-500">
                <span className="font-semibold text-stone-700">Browser push notifications:</span> Not
                enabled on web in this release (email delivery only).
              </div>
            </Card>

            <Card className="space-y-4 p-5 sm:p-6">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <Badge tone="neutral">Marketing &amp; Promotions</Badge>
                  <h2 className="mt-2 text-lg font-bold text-stone-900">
                    Promotional Email Consent
                  </h2>
                </div>
                <Badge tone={marketingConsent ? "brand" : "neutral"}>
                  {marketingConsent ? "Opted In" : "Not Consented"}
                </Badge>
              </div>

              <p className="text-xs leading-relaxed text-stone-600">
                Under Irish/EU ePrivacy and GDPR rules, promotional offers, seasonal campaigns, and
                loyalty announcements are strictly opt-in. Your account does not automatically grant
                marketing consent, and you may withdraw it at any time without affecting order
                updates.
              </p>

              <div className="flex flex-wrap gap-2.5">
                {marketingConsent ? (
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={isUpdatingConsent}
                    onClick={() => void handleMarketingConsentChange(false)}
                    className="min-h-10"
                  >
                    {isUpdatingConsent ? "Updating..." : "Withdraw Marketing Consent"}
                  </Button>
                ) : (
                  <Button
                    type="button"
                    variant="primary"
                    disabled={isUpdatingConsent}
                    onClick={() => void handleMarketingConsentChange(true)}
                    className="min-h-10"
                  >
                    {isUpdatingConsent ? "Updating..." : "Grant Marketing Consent"}
                  </Button>
                )}
              </div>

              {prefs ? (
                <dl className="grid grid-cols-2 gap-2 rounded-xl border border-stone-200 bg-stone-50 p-3 text-xs">
                  <div>
                    <dt className="text-stone-500">Last granted</dt>
                    <dd className="font-medium text-stone-800">
                      {prefs.marketing_consent_granted_at
                        ? formatDateTime(prefs.marketing_consent_granted_at)
                        : prefs.marketing_consent_source === "LEGACY_PROFILE"
                          ? "Unknown (legacy profile)"
                          : "—"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-stone-500">Last withdrawn</dt>
                    <dd className="font-medium text-stone-800">
                      {formatDateTime(prefs.marketing_consent_withdrawn_at)}
                    </dd>
                  </div>
                </dl>
              ) : null}

              {prefs && (prefs.consent_history ?? []).length > 0 ? (
                <div className="space-y-1.5">
                  <h3 className="text-xs font-bold uppercase tracking-wide text-stone-600">
                    Consent Audit History
                  </h3>
                  <ul className="max-h-36 space-y-1 overflow-y-auto text-xs text-stone-600">
                    {(prefs.consent_history ?? []).map((entry) => (
                      <li
                        key={entry.id}
                        className="flex items-center justify-between rounded-md bg-stone-50 px-2.5 py-1.5"
                      >
                        <span>
                          {entry.consent_granted ? "Opted in" : "Withdrawn"} ({entry.source})
                        </span>
                        <span className="text-[11px] text-stone-500">
                          {formatDateTime(entry.recorded_at)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </Card>
          </div>

          <Card className="space-y-4 p-5 sm:p-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-bold text-stone-900">Notification History</h2>
                <p className="text-xs text-stone-600">
                  Recent transactional and marketing communications recorded for your account.
                </p>
              </div>
              <div className="flex items-center gap-2">
                <label htmlFor="customer-notif-category" className="text-xs font-semibold text-stone-700">
                  Category
                </label>
                <select
                  id="customer-notif-category"
                  value={categoryFilter}
                  onChange={(e) => {
                    setOffset(0);
                    setCategoryFilter(e.target.value as NotificationCategory | "ALL");
                  }}
                  className="h-9 rounded-lg border border-stone-300 bg-white px-2.5 text-xs font-medium text-stone-900"
                >
                  <option value="ALL">All Categories</option>
                  <option value="TRANSACTIONAL">Transactional Only</option>
                  <option value="MARKETING">Marketing Only</option>
                </select>
              </div>
            </div>

            {items.length === 0 ? (
              <p className="rounded-lg border border-stone-200 bg-stone-50 px-4 py-6 text-center text-sm text-stone-600">
                No notifications recorded yet for the selected filter.
              </p>
            ) : (
              <ul className="space-y-3">
                {items.map((item) => {
                  const badge = formatStatusLabel(item.status);
                  return (
                    <li
                      key={item.id}
                      className="rounded-xl border border-stone-200 bg-white p-4 text-sm"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge tone={item.category === "TRANSACTIONAL" ? "brand" : "neutral"}>
                              {item.category === "TRANSACTIONAL" ? "Transactional" : "Marketing"}
                            </Badge>
                            <Badge tone={badge.tone}>{badge.label}</Badge>
                            <span className="text-xs text-stone-500">
                              {formatDateTime(item.sent_at ?? item.created_at)}
                            </span>
                          </div>
                          <h3 className="font-bold text-stone-900">{item.subject}</h3>
                          <p className="text-xs text-stone-700">{item.summary}</p>
                        </div>

                        {item.order_id && item.order_number ? (
                          <Link
                            href={`/orders/${item.order_id}`}
                            className="inline-flex min-h-8 items-center rounded-md border border-stone-300 px-2.5 py-1 text-xs font-semibold text-stone-800 hover:bg-stone-50"
                          >
                            Order {item.order_number}
                          </Link>
                        ) : null}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}

            {total > 15 ? (
              <div className="flex items-center justify-between pt-2 text-xs text-stone-600">
                <span>
                  Showing {offset + 1}–{Math.min(offset + 15, total)} of {total}
                </span>
                <div className="flex gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={offset === 0}
                    onClick={() => setOffset(Math.max(0, offset - 15))}
                    className="min-h-8 px-3 text-xs"
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={offset + 15 >= total}
                    onClick={() => setOffset(offset + 15)}
                    className="min-h-8 px-3 text-xs"
                  >
                    Next
                  </Button>
                </div>
              </div>
            ) : null}
          </Card>
        </>
      )}
    </div>
  );
}
