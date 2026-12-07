import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";

export interface AdminPlaceholderWorkspaceProps {
  title: string;
  subtitle: string;
  requiredRolesLabel: string;
  plannedCapabilities: readonly string[];
  currentIncrementNote?: string;
}

export function AdminPlaceholderWorkspace({
  title,
  subtitle,
  requiredRolesLabel,
  plannedCapabilities,
  currentIncrementNote = "Operational controls and API backing for this module will be delivered in an upcoming admin increment. Access control and route protection are already active.",
}: AdminPlaceholderWorkspaceProps) {
  return (
    <Card className="p-6 sm:p-8">
      <div className="flex flex-wrap items-center gap-2.5">
        <Badge tone="amber">Protected Workspace</Badge>
        <Badge tone="neutral">Permitted: {requiredRolesLabel}</Badge>
      </div>

      <h1 className="mt-3 text-2xl font-bold tracking-tight text-stone-900">{title}</h1>
      <p className="mt-1.5 text-sm text-stone-600">{subtitle}</p>

      <div className="mt-6 rounded-xl border border-stone-200 bg-stone-50/80 p-5">
        <h2 className="text-sm font-semibold text-stone-900">Module status</h2>
        <p className="mt-1.5 text-sm text-stone-700">{currentIncrementNote}</p>

        <h3 className="mt-4 text-xs font-semibold uppercase tracking-wide text-stone-500">
          Planned module scope
        </h3>
        <ul className="mt-2 list-disc space-y-1.5 pl-5 text-sm text-stone-700">
          {plannedCapabilities.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </div>

      <div className="mt-6 flex flex-wrap gap-3">
        <Link
          href="/admin"
          className="inline-flex min-h-11 items-center justify-center rounded-lg border border-stone-300 bg-white px-4 py-2 text-sm font-semibold text-stone-900 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
        >
          Back to Dashboard
        </Link>
        <Link
          href="/admin/inventory"
          className="inline-flex min-h-11 items-center justify-center rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-brand-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2"
        >
          Open Inventory Workspace
        </Link>
      </div>
    </Card>
  );
}
