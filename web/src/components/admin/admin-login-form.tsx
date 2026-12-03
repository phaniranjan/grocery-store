"use client";

import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export interface AdminLoginFormProps {
  apiBaseUrl: string;
}

export function AdminLoginForm({ apiBaseUrl }: AdminLoginFormProps) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setStatusMessage(null);

    if (!email.trim() || !password.trim()) {
      setFormError("Please enter both your work email and password.");
      return;
    }

    setStatusMessage(
      `Placeholder form ready for ${apiBaseUrl}/api/v1/auth/login. Live backend auth integration is scheduled for Cycle 1.5.2.`,
    );
  }

  return (
    <form onSubmit={handleSubmit} noValidate className="space-y-4">
      <Input
        id="admin-email"
        name="email"
        type="email"
        label="Work email"
        autoComplete="email"
        placeholder="manager@grocerystore.ie"
        value={email}
        onChange={(event) => setEmail(event.target.value)}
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

      {statusMessage ? (
        <div
          role="status"
          aria-live="polite"
          className="rounded-lg border border-brand-600/20 bg-brand-50 px-3.5 py-2.5 text-sm text-brand-900"
        >
          {statusMessage}
        </div>
      ) : null}

      <Button type="submit" className="w-full">
        Sign in to Admin Portal
      </Button>
    </form>
  );
}
