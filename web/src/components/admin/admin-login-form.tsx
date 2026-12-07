"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { resolveSafeAdminNextPath } from "@/lib/auth/roles";

interface BffErrorPayload {
  error?: {
    code?: string;
    message?: string;
  };
}

export interface AdminLoginFormProps {
  initialNotice?: {
    tone: "info" | "warning";
    message: string;
  };
  nextPath?: string;
}

export function AdminLoginForm({ initialNotice, nextPath }: AdminLoginFormProps) {
  const router = useRouter();
  const safeNextPath = resolveSafeAdminNextPath(nextPath);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    const trimmedEmail = email.trim();
    if (!trimmedEmail || !password) {
      setFormError("Please enter both your work email and password.");
      return;
    }

    setIsSubmitting(true);
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          email: trimmedEmail,
          password,
        }),
      });

      if (!response.ok) {
        let message = "Sign-in failed. Please verify your credentials and try again.";
        try {
          const payload = (await response.json()) as BffErrorPayload;
          if (payload.error?.message) {
            message = payload.error.message;
          }
        } catch {
          // Keep default error message for non-JSON error responses
        }
        setFormError(message);
        return;
      }

      router.push(safeNextPath);
      router.refresh();
    } catch {
      setFormError("Unable to sign in right now. Please check your connection and try again.");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-4">
      {initialNotice ? (
        <div
          role="status"
          className={
            initialNotice.tone === "warning"
              ? "rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-sm text-amber-900"
              : "rounded-lg border border-brand-600/20 bg-brand-50 px-3.5 py-2.5 text-sm text-brand-900"
          }
        >
          {initialNotice.message}
        </div>
      ) : null}

      <Input
        id="admin-email"
        name="email"
        type="email"
        label="Work email"
        autoComplete="email"
        placeholder="manager@grocerystore.ie"
        value={email}
        onChange={(event) => setEmail(event.target.value)}
        disabled={isSubmitting}
        required
      />

      <Input
        id="admin-password"
        name="password"
        type="password"
        label="Password"
        autoComplete="current-password"
        placeholder="Enter your password"
        value={password}
        onChange={(event) => setPassword(event.target.value)}
        disabled={isSubmitting}
        required
      />

      {formError ? (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
        >
          {formError}
        </div>
      ) : null}

      <Button type="submit" className="w-full" disabled={isSubmitting}>
        {isSubmitting ? "Signing in..." : "Sign in to Admin Portal"}
      </Button>
    </form>
  );
}
