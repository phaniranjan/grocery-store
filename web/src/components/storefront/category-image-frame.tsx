"use client";

import Image from "next/image";
import { useState } from "react";
import { sanitizeSafeImageUrl } from "@/components/storefront/catalogue-helpers";

/**
 * Renders category photography with consistent 4:3 framing and runtime error fallback.
 */
export function CategoryImageFrame({
  src,
  alt,
  priority = false,
}: {
  src: string;
  alt: string;
  priority?: boolean;
}) {
  const safeSrc = sanitizeSafeImageUrl(src);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const showImage = Boolean(safeSrc) && failedSrc !== safeSrc;

  return (
    <div className="relative aspect-[4/3] w-full overflow-hidden rounded-lg border border-stone-200/80 bg-white">
      {showImage && safeSrc ? (
        <Image
          src={safeSrc}
          alt={alt}
          fill
          sizes="(min-width: 1024px) 22vw, (min-width: 640px) 44vw, 100vw"
          priority={priority}
          fetchPriority={priority ? "high" : undefined}
          className="object-cover transition-transform duration-300 group-hover:scale-[1.03]"
          onError={() => setFailedSrc(safeSrc)}
        />
      ) : (
        <div
          data-testid="category-image-fallback"
          aria-hidden="true"
          className="flex h-full w-full items-center justify-center bg-brand-50/70 text-brand-700"
        >
          <span className="rounded-full border border-brand-600/20 bg-white px-3 py-1 text-xs font-semibold text-brand-800">
            Fresh Grocery Aisle
          </span>
        </div>
      )}
    </div>
  );
}
