import type { Metadata } from "next";
import { AccountNotificationsWorkspace } from "@/components/storefront/account-notifications-workspace";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Notifications & Marketing Consent",
};

export default function AccountNotificationsPage() {
  return <AccountNotificationsWorkspace />;
}
