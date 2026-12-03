import { cn } from "@/lib/cn";
import type { CategoryTreeNode } from "@/lib/catalogue/types";

export interface CategorySidebarProps {
  categories: CategoryTreeNode[];
  selectedCategoryId: string | null;
  onSelectCategory: (categoryId: string | null) => void;
  disabled?: boolean;
}

export function CategorySidebar({
  categories,
  selectedCategoryId,
  onSelectCategory,
  disabled = false,
}: CategorySidebarProps) {
  return (
    <nav aria-label="Product categories" className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-bold uppercase tracking-wide text-stone-700">
          Departments
        </h2>
        {selectedCategoryId ? (
          <button
            type="button"
            disabled={disabled}
            onClick={() => onSelectCategory(null)}
            className="text-xs font-semibold text-brand-700 hover:underline disabled:opacity-50"
          >
            View all
          </button>
        ) : null}
      </div>

      <ul className="space-y-1.5">
        <li>
          <button
            type="button"
            disabled={disabled}
            aria-current={selectedCategoryId === null ? "page" : undefined}
            onClick={() => onSelectCategory(null)}
            className={cn(
              "flex min-h-10 w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600",
              selectedCategoryId === null
                ? "bg-brand-600 text-white"
                : "text-stone-800 hover:bg-stone-100",
            )}
          >
            <span>All Departments</span>
          </button>
        </li>

        {categories.map((department) => {
          const isDeptSelected = selectedCategoryId === department.id;
          const children = department.children ?? [];

          return (
            <li key={department.id} className="space-y-1">
              <button
                type="button"
                disabled={disabled}
                aria-current={isDeptSelected ? "page" : undefined}
                onClick={() => onSelectCategory(department.id)}
                className={cn(
                  "flex min-h-10 w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600",
                  isDeptSelected
                    ? "bg-brand-600 text-white"
                    : "text-stone-900 hover:bg-stone-100",
                )}
              >
                <span>{department.name}</span>
              </button>

              {children.length > 0 ? (
                <ul className="ml-3 space-y-1 border-l border-stone-200 pl-2.5">
                  {children.map((child) => {
                    const isChildSelected = selectedCategoryId === child.id;
                    return (
                      <li key={child.id}>
                        <button
                          type="button"
                          disabled={disabled}
                          aria-current={isChildSelected ? "page" : undefined}
                          onClick={() => onSelectCategory(child.id)}
                          className={cn(
                            "flex min-h-9 w-full items-center rounded-md px-2.5 py-1.5 text-left text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600",
                            isChildSelected
                              ? "bg-brand-100 font-semibold text-brand-900"
                              : "text-stone-700 hover:bg-stone-100 hover:text-stone-900",
                          )}
                        >
                          {child.name}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
