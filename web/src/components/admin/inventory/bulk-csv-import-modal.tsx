"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import {
  downloadInventoryCsvExport,
  parseBffError,
} from "@/components/admin/inventory/inventory-helpers";
import type { BulkInventoryImportResponse } from "@/lib/inventory/types";

const MAX_CSV_BYTES = 2 * 1024 * 1024;

export interface BulkCsvImportModalProps {
  exportHref?: string;
  onClose: () => void;
  onSessionExpired: () => void;
  onSuccess: (result: BulkInventoryImportResponse) => void;
}

export function BulkCsvImportModal({
  exportHref,
  onClose,
  onSessionExpired,
  onSuccess,
}: BulkCsvImportModalProps) {
  const titleId = useId();
  const fileInputId = useId();

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isExporting, setIsExporting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorDetails, setErrorDetails] = useState<string[]>([]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isSubmitting, onClose]);

  function handleDownloadTemplate() {
    const csvSample =
      "sku,counted_qty,low_stock_threshold,reason,note\nMILK-1L,24,6,STOCK_TAKE,Morning count\n";
    const blob = new Blob([csvSample], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "stock-take-template.csv";
    link.click();
    URL.revokeObjectURL(url);
  }

  async function handleDownloadCurrentStockCsv() {
    if (!exportHref) {
      return;
    }
    setErrorMessage(null);
    setErrorDetails([]);
    setIsExporting(true);
    try {
      const outcome = await downloadInventoryCsvExport(exportHref);
      if (!outcome.ok) {
        if (outcome.sessionExpired) {
          onSessionExpired();
          return;
        }
        setErrorMessage(outcome.message);
        setErrorDetails(outcome.details);
      }
    } finally {
      setIsExporting(false);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    setErrorDetails([]);

    if (!selectedFile) {
      setErrorMessage("Please select a UTF-8 CSV file to import.");
      return;
    }
    if (selectedFile.size === 0) {
      setErrorMessage("Selected CSV file is empty.");
      return;
    }
    if (selectedFile.size > MAX_CSV_BYTES) {
      setErrorMessage("CSV file exceeds the 2 MiB maximum upload limit.");
      return;
    }
    const lowerName = selectedFile.name.toLowerCase();
    const isCsvMime =
      selectedFile.type === "text/csv" ||
      selectedFile.type === "application/vnd.ms-excel" ||
      selectedFile.type === "text/plain" ||
      selectedFile.type === "";
    if (!lowerName.endsWith(".csv") && !isCsvMime) {
      setErrorMessage("Please upload a .csv file.");
      return;
    }

    const formData = new FormData();
    formData.append("file", selectedFile);

    setIsSubmitting(true);
    try {
      const response = await fetch("/api/admin/inventory/bulk-import", {
        method: "POST",
        credentials: "same-origin",
        body: formData,
      });

      if (response.status === 401) {
        onSessionExpired();
        return;
      }

      if (!response.ok) {
        const parsed = await parseBffError(
          response,
          "Bulk CSV import failed validation. No stock levels were modified.",
        );
        setErrorMessage(parsed.message);
        setErrorDetails(parsed.details);
        return;
      }

      const data = (await response.json()) as BulkInventoryImportResponse;
      onSuccess(data);
    } catch {
      setErrorMessage("Network error while uploading CSV stock-take. Please try again.");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-stone-950/45 p-4"
      onClick={() => {
        if (!isSubmitting) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-2xl border border-stone-200 bg-white p-6 shadow-xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id={titleId} className="text-lg font-bold text-stone-900">
              Bulk CSV Stock-Take Import
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              All-or-nothing atomic update across SKUs (max 2 MiB, 5,000 rows).
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <div className="mt-4 rounded-xl border border-stone-200 bg-stone-50 p-3.5 text-xs text-stone-700">
          <p className="font-semibold text-stone-900">Required CSV headers:</p>
          <p className="mt-1 font-mono text-stone-800">
            sku,counted_qty[,low_stock_threshold,reason,note]
          </p>
          <p className="mt-1.5 text-stone-600">
            <code>counted_qty</code> is the final physical quantity counted (not a delta).
            Omitted <code>reason</code> defaults to <code>STOCK_TAKE</code>;{" "}
            <code>RESTOCK</code> requires positive change and <code>DAMAGE</code>/
            <code>EXPIRY</code> require negative change. Unchanged rows (delta 0 with unchanged
            threshold) are skipped with no movement recorded, while any invalid row rolls back the
            entire batch.
          </p>
          <div className="mt-2.5 flex flex-wrap gap-2">
            <Button type="button" variant="secondary" onClick={handleDownloadTemplate}>
              Download CSV Template
            </Button>
            {exportHref ? (
              <Button
                type="button"
                variant="secondary"
                disabled={isSubmitting || isExporting}
                onClick={() => void handleDownloadCurrentStockCsv()}
              >
                {isExporting ? "Exporting..." : "Download Current Stock CSV"}
              </Button>
            ) : null}
          </div>
        </div>

        <form onSubmit={handleSubmit} noValidate className="mt-5 space-y-4">
          <div className="space-y-1.5">
            <label htmlFor={fileInputId} className="block text-sm font-medium text-stone-900">
              CSV stock-take file
            </label>
            <input
              id={fileInputId}
              name="file"
              type="file"
              accept=".csv,text/csv"
              disabled={isSubmitting}
              onChange={(event) => {
                setSelectedFile(event.target.files?.[0] ?? null);
                setErrorMessage(null);
                setErrorDetails([]);
              }}
              className="block w-full rounded-lg border border-stone-300 bg-white p-2 text-sm text-stone-900 file:mr-3 file:rounded-md file:border-0 file:bg-stone-100 file:px-3 file:py-1.5 file:text-sm file:font-semibold file:text-stone-900 hover:file:bg-stone-200"
            />
          </div>

          {errorMessage ? (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
            >
              <p className="font-medium">{errorMessage}</p>
              {errorDetails.length > 0 ? (
                <ul className="mt-1 list-disc pl-5 text-xs">
                  {errorDetails.map((detail, idx) => (
                    <li key={`${idx}-${detail}`}>{detail}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}

          <div className="flex flex-wrap justify-end gap-3 pt-2">
            <Button type="button" variant="secondary" onClick={onClose} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting ? "Importing..." : "Import CSV"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
