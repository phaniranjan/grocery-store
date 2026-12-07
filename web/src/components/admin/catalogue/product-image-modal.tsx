"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { parseBffError } from "@/components/admin/catalogue/admin-catalogue-helpers";
import { ProductImageFrame } from "@/components/storefront/product-image-frame";
import { Button } from "@/components/ui/button";
import type { ProductResponse } from "@/lib/admin-catalogue/types";

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const ALLOWED_TYPES = new Set(["image/png", "image/jpeg", "image/jpg", "image/webp"]);

export interface ProductImageModalProps {
  product: ProductResponse;
  onClose: () => void;
  onSessionExpired: () => void;
  onUpdated: (updated: ProductResponse, notice: string) => void;
}

export function ProductImageModal({
  product,
  onClose,
  onSessionExpired,
  onUpdated,
}: ProductImageModalProps) {
  const titleId = useId();
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isSubmitting, onClose]);

  async function handleUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    if (!selectedFile) {
      setErrorMessage("Please select a PNG, JPEG, or WebP image file.");
      return;
    }
    if (selectedFile.size === 0) {
      setErrorMessage("Uploaded image file must not be empty.");
      return;
    }
    if (selectedFile.size > MAX_UPLOAD_BYTES) {
      setErrorMessage("Uploaded image exceeds the 5 MiB limit.");
      return;
    }
    if (selectedFile.type && !ALLOWED_TYPES.has(selectedFile.type.toLowerCase())) {
      setErrorMessage("Only JPEG, PNG, and WebP images are supported.");
      return;
    }

    setIsSubmitting(true);
    try {
      const formData = new FormData();
      formData.append("file", selectedFile);

      const resp = await fetch(`/api/admin/catalogue/products/${product.id}/image`, {
        method: "POST",
        credentials: "same-origin",
        body: formData,
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to upload product image.");
        setErrorMessage(parsed.message);
        return;
      }
      const updated = (await resp.json()) as ProductResponse;
      onUpdated(updated, `Uploaded image for ${updated.name}.`);
    } catch {
      setErrorMessage("Network error while uploading image. Please retry.");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleDeleteImage() {
    setErrorMessage(null);
    setIsSubmitting(true);
    try {
      const resp = await fetch(`/api/admin/catalogue/products/${product.id}/image`, {
        method: "DELETE",
        credentials: "same-origin",
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to remove product image.");
        setErrorMessage(parsed.message);
        return;
      }
      const updated = (await resp.json()) as ProductResponse;
      onUpdated(updated, `Removed image for ${updated.name}.`);
    } catch {
      setErrorMessage("Network error while removing image. Please retry.");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/50 p-4 backdrop-blur-xs"
    >
      <div className="w-full max-w-lg rounded-2xl border border-stone-200 bg-white p-6 shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-stone-200 pb-4">
          <div>
            <h2 id={titleId} className="text-xl font-bold text-stone-900">
              Product Image
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              {product.name} ({product.sku})
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <div className="mt-5 space-y-5">
          <div className="mx-auto max-w-[220px]">
            <ProductImageFrame
              product={{ name: product.name, image_url: product.image_url }}
              size="card"
            />
          </div>

          <p className="break-all text-center text-xs text-stone-500">
            {product.image_url ? `Current path: ${product.image_url}` : "No image assigned yet."}
          </p>

          <form onSubmit={handleUpload} className="space-y-4">
            <div>
              <label htmlFor="product-image-file" className="block text-sm font-medium text-stone-800">
                Product image file (JPEG, PNG, or WebP, max 5 MiB)
              </label>
              <input
                id="product-image-file"
                type="file"
                accept="image/png,image/jpeg,image/webp"
                onChange={(e) => {
                  setErrorMessage(null);
                  setSelectedFile(e.target.files?.[0] ?? null);
                }}
                disabled={isSubmitting}
                className="mt-1.5 block w-full rounded-lg border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-800 file:mr-3 file:rounded-md file:border-0 file:bg-brand-600 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-white hover:file:bg-brand-700"
              />
            </div>

            {errorMessage ? (
              <div
                role="alert"
                className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
              >
                {errorMessage}
              </div>
            ) : null}

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-stone-200 pt-4">
              <div>
                {product.image_url ? (
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => void handleDeleteImage()}
                    disabled={isSubmitting}
                  >
                    Remove Image
                  </Button>
                ) : null}
              </div>
              <div className="flex gap-2">
                <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" disabled={isSubmitting}>
                  {isSubmitting
                    ? "Uploading..."
                    : product.image_url
                      ? "Upload Image"
                      : "Upload Image"}
                </Button>
              </div>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
