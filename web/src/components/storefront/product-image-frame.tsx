"use client";

import Image from "next/image";
import { useState } from "react";
import { sanitizeSafeImageUrl } from "@/components/storefront/catalogue-helpers";
import type { StorefrontProduct } from "@/lib/catalogue/types";

export type ProductImageSize = "card" | "detail" | "cart";

const FRAME_CLASSES: Record<ProductImageSize, string> = {
  detail:
    "relative aspect-square w-full overflow-hidden rounded-2xl border border-stone-200 bg-white p-2",
  card:
    "relative aspect-[5/4] w-full overflow-hidden rounded-xl border border-stone-200/80 bg-white p-1",
  cart:
    "relative aspect-square w-full overflow-hidden rounded-xl border border-stone-200/80 bg-white p-0.5",
};

const IMAGE_SIZES: Record<ProductImageSize, string> = {
  detail: "(min-width: 768px) 45vw, 100vw",
  card: "(min-width: 1280px) 25vw, (min-width: 640px) 50vw, 100vw",
  cart: "(min-width: 640px) 112px, 100vw",
};

export function ProductImageFrame({
  product,
  size = "card",
}: {
  product: Pick<StorefrontProduct, "name" | "image_url">;
  size?: ProductImageSize;
}) {
  const safeSrc = sanitizeSafeImageUrl(product.image_url);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const showImage = Boolean(safeSrc) && failedSrc !== safeSrc;

  return (
    <div className={FRAME_CLASSES[size]}>
      {showImage && safeSrc ? (
        <div className="relative h-full w-full">
          <Image
            src={safeSrc}
            alt={product.name}
            fill
            sizes={IMAGE_SIZES[size]}
            priority={size === "detail"}
            fetchPriority={size === "detail" ? "high" : undefined}
            unoptimized={safeSrc.startsWith("/api/media/")}
            className="object-contain"
            onError={() => setFailedSrc(safeSrc)}
          />
        </div>
      ) : (
        <div
          data-testid="product-image-fallback"
          className="flex h-full w-full items-center justify-center rounded-lg bg-brand-50/50"
        >
          <svg
            aria-hidden="true"
            viewBox="0 0 80 64"
            className={
              size === "detail"
                ? "h-24 w-28 text-brand-600/70"
                : "h-14 w-16 text-brand-600/70"
            }
            fill="none"
          >
            <rect
              x="18"
              y="18"
              width="44"
              height="34"
              rx="6"
              fill="currentColor"
              fillOpacity="0.12"
              stroke="currentColor"
              strokeWidth="2.2"
            />
            <path
              d="M28 18v-3a12 12 0 0 1 24 0v3M28 33h24"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          </svg>
        </div>
      )}
    </div>
  );
}
