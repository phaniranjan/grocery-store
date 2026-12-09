"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type {
  AdminNotificationDetailResponse,
  AdminNotificationListResponse,
  NotificationCategory,
  NotificationStatus,
} from "@/lib/notifications/types";

async function readAdminError(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload.error?.message) {
      return payload.error.message;
    }
  } catch {
    // Keep fallback
  }
  return fallback;
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString("en-IE");
}

function statusTone(status: NotificationStatus): "neutral" | "brand" | "amber" | "red" {
  switch (status) {
    case "SENT":
      return "brand";
    case "PENDING":
      return "neutral";
    case "SKIPPED":
      return "amber";
    case "FAILED":
    case "DEAD_LETTER":
      return "red";
  }
}

export function AdminNotificationsWorkspace() {
  const router = useRouter();
  const routerRef = useRef(router);
  routerRef.current = router;

  const [statusFilter, setStatusFilter] = useState<NotificationStatus | "">("");
  const [categoryFilter, setCategoryFilter] = useState<NotificationCategory | "">("");
  const [listData, setListData] = useState<AdminNotificationListResponse | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<AdminNotificationDetailResponse | null>(
    null,
  );
  const [isLoading, setIsLoading] = useState(true);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadNotifications = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    const params = new URLSearchParams({ limit: "25", offset: "0" });
    if (statusFilter) {
      params.set("status", statusFilter);
    }
    if (categoryFilter) {
      params.set("category", categoryFilter);
    }
    try {
      const resp = await fetch(`/api/admin/notifications?${params.toString()}`, {
        cache: "no-store",
      });
      if (resp.status === 401) {
        routerRef.current.push("/admin/login?next=%2Fadmin%2Fnotifications");
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await readAdminError(resp, "Unable to load notification operations."));
        return;
      }
      setListData((await resp.json()) as AdminNotificationListResponse);
    } catch {
      setErrorMessage("Network error while loading notification operations.");
    } finally {
      setIsLoading(false);
    }
  }, [categoryFilter, statusFilter]);

  useEffect(() => {
    void loadNotifications();
  }, [loadNotifications]);

  async function handleInspect(notificationId: string) {
    setIsLoadingDetail(true);
    setErrorMessage(null);
    try {
      const resp = await fetch(`/api/admin/notifications/${notificationId}`, {
        cache: "no-store",
      });
      if (resp.status === 401) {
        routerRef.current.push("/admin/login?next=%2Fadmin%2Fnotifications");
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await readAdminError(resp, "Unable to load notification details."));
        return;
      }
      setSelectedDetail((await resp.json()) as AdminNotificationDetailResponse);
    } catch {
      setErrorMessage("Network error while inspecting notification.");
    } finally {
      setIsLoadingDetail(false);
    }
  }

  async function handleRetry(notificationId: string) {
    setRetryingId(notificationId);
    setNotice(null);
    setErrorMessage(null);
    try {
      const resp = await fetch(`/api/admin/notifications/${notificationId}/retry`, {
        method: "POST",
      });
      if (resp.status === 401) {
        routerRef.current.push("/admin/login?next=%2Fadmin%2Fnotifications");
        return;
      }
      if (!resp.ok) {
        setErrorMessage(await readAdminError(resp, "Unable to retry notification."));
        return;
      }
      const payload = (await resp.json()) as { notification: AdminNotificationDetailResponse };
      setSelectedDetail(payload.notification);
      setNotice("Notification requeued for delivery by the outbox worker.");
      await loadNotifications();
    } catch {
      setErrorMessage("Network error while retrying notification.");
    } finally {
      setRetryingId(null);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-display text-2xl font-bold text-stone-900">
            Notification Operations
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Monitor customer email delivery attempts, inspect failures, and safely requeue failed
            outbox notifications.
          </p>
        </div>
        <Button
          type="button"
          variant="secondary"
          disabled={isLoading}
          onClick={() => void loadNotifications()}
          className="min-h-10"
        >
          Refresh
        </Button>
      </div>

      {notice ? (
        <p
          role="status"
          className="rounded-lg border border-brand-600/20 bg-brand-50 px-4 py-2.5 text-sm font-medium text-brand-900"
        >
          {notice}
        </p>
      ) : null}

      {errorMessage ? (
        <p
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-sm font-medium text-red-800"
        >
          {errorMessage}
        </p>
      ) : null}

      {listData ? (
        <div className="grid gap-3 sm:grid-cols-5">
          <Card className="p-3.5">
            <p className="text-xs font-medium text-stone-500">Sent</p>
            <p className="mt-1 text-xl font-bold text-brand-700">{listData.sent_count}</p>
          </Card>
          <Card className="p-3.5">
            <p className="text-xs font-medium text-stone-500">Pending</p>
            <p className="mt-1 text-xl font-bold text-stone-900">{listData.pending_count}</p>
          </Card>
          <Card className="p-3.5">
            <p className="text-xs font-medium text-stone-500">Failed</p>
            <p className="mt-1 text-xl font-bold text-amber-700">{listData.failed_count}</p>
          </Card>
          <Card className="p-3.5">
            <p className="text-xs font-medium text-stone-500">Dead Letter</p>
            <p className="mt-1 text-xl font-bold text-red-700">{listData.dead_letter_count}</p>
          </Card>
          <Card className="p-3.5">
            <p className="text-xs font-medium text-stone-500">Skipped (Consent/Pref)</p>
            <p className="mt-1 text-xl font-bold text-stone-700">{listData.skipped_count}</p>
          </Card>
        </div>
      ) : null}

      <Card className="space-y-4 p-5">
        <div className="flex flex-wrap gap-3">
          <div>
            <label htmlFor="admin-notif-status" className="block text-xs font-semibold text-stone-700">
              Delivery Status
            </label>
            <select
              id="admin-notif-status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as NotificationStatus | "")}
              className="mt-1 h-9 rounded-lg border border-stone-300 bg-white px-3 text-xs text-stone-900"
            >
              <option value="">All Statuses</option>
              <option value="PENDING">PENDING</option>
              <option value="SENT">SENT</option>
              <option value="FAILED">FAILED</option>
              <option value="DEAD_LETTER">DEAD_LETTER</option>
              <option value="SKIPPED">SKIPPED</option>
            </select>
          </div>
          <div>
            <label htmlFor="admin-notif-category" className="block text-xs font-semibold text-stone-700">
              Category
            </label>
            <select
              id="admin-notif-category"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value as NotificationCategory | "")}
              className="mt-1 h-9 rounded-lg border border-stone-300 bg-white px-3 text-xs text-stone-900"
            >
              <option value="">All Categories</option>
              <option value="TRANSACTIONAL">TRANSACTIONAL</option>
              <option value="MARKETING">MARKETING</option>
            </select>
          </div>
        </div>

        {isLoading ? (
          <p className="text-sm text-stone-600">Loading notification log...</p>
        ) : !listData || listData.items.length === 0 ? (
          <p className="rounded-lg bg-stone-50 p-4 text-center text-sm text-stone-600">
            No notifications match the selected filters.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-stone-200 text-stone-500">
                  <th className="py-2 pr-3 font-semibold">Event</th>
                  <th className="py-2 pr-3 font-semibold">Category</th>
                  <th className="py-2 pr-3 font-semibold">Order</th>
                  <th className="py-2 pr-3 font-semibold">Domain</th>
                  <th className="py-2 pr-3 font-semibold">Status</th>
                  <th className="py-2 pr-3 font-semibold">Attempts</th>
                  <th className="py-2 text-right font-semibold">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-100">
                {listData.items.map((row) => (
                  <tr key={row.id} className="align-top">
                    <td className="py-2.5 pr-3">
                      <p className="font-semibold text-stone-900">{row.event_type}</p>
                      <p className="text-[11px] text-stone-500">{row.subject}</p>
                    </td>
                    <td className="py-2.5 pr-3">
                      <Badge tone={row.category === "TRANSACTIONAL" ? "brand" : "neutral"}>
                        {row.category}
                      </Badge>
                    </td>
                    <td className="py-2.5 pr-3 text-stone-700">{row.order_number ?? "—"}</td>
                    <td className="py-2.5 pr-3 text-stone-600">{row.recipient_domain ?? "—"}</td>
                    <td className="py-2.5 pr-3">
                      <Badge tone={statusTone(row.status)}>{row.status}</Badge>
                      {row.last_error ? (
                        <p className="mt-1 max-w-xs truncate text-[11px] text-red-700">
                          {row.last_error}
                        </p>
                      ) : null}
                    </td>
                    <td className="py-2.5 pr-3 text-stone-700">{row.attempts}</td>
                    <td className="py-2.5 text-right">
                      <div className="flex justify-end gap-1.5">
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={isLoadingDetail}
                          onClick={() => void handleInspect(row.id)}
                          className="min-h-8 px-2.5 text-xs"
                        >
                          Inspect
                        </Button>
                        {row.can_retry ? (
                          <Button
                            type="button"
                            variant="primary"
                            disabled={retryingId === row.id}
                            onClick={() => void handleRetry(row.id)}
                            className="min-h-8 px-2.5 text-xs"
                          >
                            {retryingId === row.id ? "Retrying..." : "Retry"}
                          </Button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {selectedDetail ? (
        <Card className="space-y-4 p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-bold text-stone-900">
                Notification Detail: {selectedDetail.event_type}
              </h2>
              <p className="text-xs text-stone-600">{selectedDetail.summary}</p>
            </div>
            {selectedDetail.can_retry ? (
              <Button
                type="button"
                variant="primary"
                disabled={retryingId === selectedDetail.id}
                onClick={() => void handleRetry(selectedDetail.id)}
                className="min-h-9 px-3 text-xs"
              >
                {retryingId === selectedDetail.id ? "Retrying..." : "Requeue Failed Notification"}
              </Button>
            ) : null}
          </div>

          <div className="grid gap-2 rounded-lg bg-stone-50 p-3 text-xs sm:grid-cols-4">
            <div>
              <span className="text-stone-500">Outbox status:</span>{" "}
              <span className="font-semibold text-stone-900">
                {selectedDetail.outbox_status ?? "—"}
              </span>
            </div>
            <div>
              <span className="text-stone-500">Outbox attempts:</span>{" "}
              <span className="font-semibold text-stone-900">
                {selectedDetail.outbox_attempts ?? 0} / {selectedDetail.outbox_max_attempts ?? 0}
              </span>
            </div>
            <div>
              <span className="text-stone-500">Sent at:</span>{" "}
              <span className="font-semibold text-stone-900">
                {formatDateTime(selectedDetail.sent_at)}
              </span>
            </div>
            <div>
              <span className="text-stone-500">Skip reason:</span>{" "}
              <span className="font-semibold text-stone-900">
                {selectedDetail.skip_reason ?? "—"}
              </span>
            </div>
          </div>

          <div>
            <h3 className="text-xs font-bold uppercase tracking-wide text-stone-600">
              Delivery Attempts ({(selectedDetail.delivery_attempts ?? []).length})
            </h3>
            {(selectedDetail.delivery_attempts ?? []).length === 0 ? (
              <p className="mt-2 text-xs text-stone-500">No provider attempts logged yet.</p>
            ) : (
              <ul className="mt-2 space-y-1.5 text-xs">
                {(selectedDetail.delivery_attempts ?? []).map((att) => (
                  <li
                    key={att.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-stone-200 px-3 py-2"
                  >
                    <span>
                      Attempt #{att.attempt_number} · <strong>{att.provider_name}</strong> ·{" "}
                      {att.status}
                    </span>
                    <span className="text-stone-500">{formatDateTime(att.attempted_at)}</span>
                    {att.error_message ? (
                      <p className="w-full text-red-700">{att.error_message}</p>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </Card>
      ) : null}
    </div>
  );
}
