"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { parseBffError } from "@/components/admin/catalogue/admin-catalogue-helpers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { CategoryResponse, CategoryTreeNode } from "@/lib/admin-catalogue/types";

export interface CategoryFormModalProps {
  category: CategoryResponse | null;
  rootCategories: CategoryTreeNode[];
  onClose: () => void;
  onSessionExpired: () => void;
  onSaved: (notice: string) => void;
}

export function CategoryFormModal({
  category,
  rootCategories,
  onClose,
  onSessionExpired,
  onSaved,
}: CategoryFormModalProps) {
  const titleId = useId();
  const isEditing = category !== null;

  const [name, setName] = useState(category?.name ?? "");
  const [slug, setSlug] = useState(category?.slug ?? "");
  const [parentId, setParentId] = useState(category?.parent_id ?? "");
  const [sortOrder, setSortOrder] = useState(String(category?.sort_order ?? 0));
  const [isActive, setIsActive] = useState(category?.is_active ?? true);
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

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setErrorMessage(null);
    if (!name.trim()) {
      setErrorMessage("Category name is required.");
      return;
    }

    const parsedSort = Number.parseInt(sortOrder.trim() || "0", 10);
    if (!Number.isFinite(parsedSort)) {
      setErrorMessage("Sort order must be a valid integer.");
      return;
    }

    setIsSubmitting(true);
    try {
      const endpoint = isEditing
        ? `/api/admin/catalogue/categories/${category.id}`
        : "/api/admin/catalogue/categories";
      const method = isEditing ? "PATCH" : "POST";

      const resp = await fetch(endpoint, {
        method,
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name.trim(),
          slug: slug.trim() || null,
          parent_id: parentId || null,
          sort_order: parsedSort,
          is_active: isActive,
        }),
      });
      if (resp.status === 401) {
        onSessionExpired();
        return;
      }
      if (!resp.ok) {
        const parsed = await parseBffError(resp, "Unable to save category.");
        setErrorMessage(parsed.message);
        return;
      }
      const saved = (await resp.json()) as CategoryResponse;
      onSaved(
        isEditing ? `Updated category ${saved.name}.` : `Created category ${saved.name}.`,
      );
    } catch {
      setErrorMessage("Network error while saving category. Please retry.");
    } finally {
      setIsSubmitting(false);
    }
  }

  const eligibleParents = rootCategories.filter((root) => root.id !== category?.id);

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
              {isEditing ? `Edit Category — ${category.name}` : "Create Category"}
            </h2>
            <p className="mt-1 text-sm text-stone-600">
              Manage root departments and child subcategories (max 2 levels).
            </p>
          </div>
          <Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
            Close
          </Button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          <Input
            id="cat-name"
            label="Category name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Fresh Produce"
            disabled={isSubmitting}
            required
          />
          <Input
            id="cat-slug"
            label="Slug"
            value={slug}
            onChange={(e) => setSlug(e.target.value)}
            placeholder="Optional (auto-generated if blank)"
            disabled={isSubmitting}
          />
          <div>
            <label htmlFor="cat-parent" className="block text-sm font-medium text-stone-800">
              Parent department
            </label>
            <select
              id="cat-parent"
              value={parentId}
              onChange={(e) => setParentId(e.target.value)}
              disabled={isSubmitting}
              className="mt-1.5 block min-h-11 w-full rounded-lg border border-stone-300 bg-white px-3.5 py-2 text-sm text-stone-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
            >
              <option value="">None (Root department)</option>
              {eligibleParents.map((root) => (
                <option key={root.id} value={root.id}>
                  {root.name}
                </option>
              ))}
            </select>
          </div>
          <Input
            id="cat-sort"
            label="Sort order"
            type="number"
            value={sortOrder}
            onChange={(e) => setSortOrder(e.target.value)}
            disabled={isSubmitting}
          />
          <label className="flex cursor-pointer items-center gap-2 text-sm text-stone-800">
            <input
              type="checkbox"
              checked={isActive}
              onChange={(e) => setIsActive(e.target.checked)}
              disabled={isSubmitting}
              className="h-4 w-4 rounded border-stone-300 text-brand-600 focus:ring-brand-600"
            />
            <span>Visible on storefront</span>
          </label>

          {errorMessage ? (
            <div
              role="alert"
              className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-800"
            >
              {errorMessage}
            </div>
          ) : null}

          <div className="flex justify-end gap-3 border-t border-stone-200 pt-4">
            <Button type="button" variant="secondary" onClick={onClose} disabled={isSubmitting}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" disabled={isSubmitting}>
              {isSubmitting ? "Saving..." : "Save Category"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
