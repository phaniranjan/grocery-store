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

      <ul className="flex gap-2 overflow-x-auto pb-1 lg:block lg:space-y-1.5 lg:overflow-visible lg:pb-0">
        <li className="shrink-0 lg:shrink">
          <button
            type="button"
            disabled={disabled}
            aria-current={selectedCategoryId === null ? "page" : undefined}
            onClick={() => onSelectCategory(null)}
            className={cn(
              "inline-flex min-h-10 shrink-0 items-center justify-between whitespace-nowrap rounded-full border px-3.5 py-2 text-left text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 lg:flex lg:w-full lg:whitespace-normal lg:rounded-lg lg:border-0 lg:px-3",
              selectedCategoryId === null
                ? "border-brand-600 bg-brand-600 text-white"
                : "border-stone-200 bg-white text-stone-800 hover:bg-stone-100 lg:bg-transparent",
            )}
          >
            <span>All Departments</span>
          </button>
        </li>

        {categories.map((department) => {
          const isDeptSelected = selectedCategoryId === department.id;
          const children = department.children ?? [];

          return (
            <li
              key={department.id}
              className="flex shrink-0 items-center gap-1.5 lg:block lg:space-y-1"
            >
              <button
                type="button"
                disabled={disabled}
                aria-current={isDeptSelected ? "page" : undefined}
                onClick={() => onSelectCategory(department.id)}
                className={cn(
                  "inline-flex min-h-10 shrink-0 items-center justify-between whitespace-nowrap rounded-full border px-3.5 py-2 text-left text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 lg:flex lg:w-full lg:whitespace-normal lg:rounded-lg lg:border-0 lg:px-3",
                  isDeptSelected
                    ? "border-brand-600 bg-brand-600 text-white"
                    : "border-stone-200 bg-white text-stone-900 hover:bg-stone-100 lg:bg-transparent",
                )}
              >
                <span>{department.name}</span>
              </button>

              {children.length > 0 ? (
                <ul className="flex items-center gap-1.5 lg:ml-3 lg:block lg:space-y-1 lg:border-l lg:border-stone-200 lg:pl-2.5">
                  {children.map((child) => {
                    const isChildSelected = selectedCategoryId === child.id;
                    return (
                      <li key={child.id} className="shrink-0">
                        <button
                          type="button"
                          disabled={disabled}
                          aria-current={isChildSelected ? "page" : undefined}
                          onClick={() => onSelectCategory(child.id)}
                          className={cn(
                            "inline-flex min-h-9 shrink-0 items-center whitespace-nowrap rounded-full border px-3 py-1.5 text-left text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600 lg:flex lg:w-full lg:whitespace-normal lg:rounded-md lg:border-0 lg:px-2.5",
                            isChildSelected
                              ? "border-brand-600/30 bg-brand-100 font-semibold text-brand-900"
                              : "border-stone-200 bg-stone-50 text-stone-700 hover:bg-stone-100 hover:text-stone-900 lg:bg-transparent",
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
