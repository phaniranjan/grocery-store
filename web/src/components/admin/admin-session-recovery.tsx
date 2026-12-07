"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { resolveSafeAdminNextPath } from "@/lib/auth/roles";

export function AdminSessionRecovery({ nextPath }: { nextPath?: string }) {
  const router = useRouter();
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const safeNextPath = resolveSafeAdminNextPath(nextPath);

  const attemptRefresh = useCallback(async () => {
    setErrorMessage(null);
    try {
      const response = await fetch("/api/auth/refresh", {
        method: "POST",
        credentials: "same-origin",
      });

      if (response.ok) {
        router.refresh();
        return;
      }

      if (response.status === 401 || response.status === 403) {
        const target =
          safeNextPath !== "/admin"
            ? `/admin/login?reason=session_expired&next=${encodeURIComponent(safeNextPath)}`
            : "/admin/login?reason=session_expired";
        router.replace(target);
        return;
      }

      setErrorMessage(
        "Unable to refresh your admin session right now. Please try again.",
      );
    } catch {
      setErrorMessage(
        "Network error while refreshing your admin session. Please retry.",
      );
    }
  }, [router, safeNextPath]);

  useEffect(() => {
    void attemptRefresh();
  }, [attemptRefresh]);

  if (errorMessage) {
    return (
      <div className="mx-auto max-w-md px-4 py-12 sm:px-6">
        <Card className="p-6 sm:p-8">
          <h1 className="text-xl font-bold text-stone-900">
            Session check interrupted
          </h1>
          <p role="alert" className="mt-2 text-sm text-red-700">
            {errorMessage}
          </p>
          <div className="mt-6 flex flex-wrap gap-3">
            <Button type="button" onClick={() => void attemptRefresh()}>
              Retry session check
            </Button>
            <Link
              href="/admin/login"
              className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2.5 text-sm font-semibold text-stone-900 hover:bg-stone-50"
            >
              Sign in again
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-md px-4 py-12 sm:px-6">
      <Card className="p-6 sm:p-8">
        <p role="status" aria-live="polite" className="text-sm font-medium text-stone-700">
          Refreshing your admin session...
        </p>
      </Card>
    </div>
  );
}
