"use client";

import Image from "next/image";
import { useState } from "react";
import { sanitizeSafeImageUrl } from "@/components/storefront/catalogue-helpers";

/**
 * Full-bleed hero background image with LCP priority and runtime gradient fallback.
 */
export function HeroImageFrame({
  src,
  alt,
}: {
  src: string;
  alt: string;
}) {
  const safeSrc = sanitizeSafeImageUrl(src);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const showImage = Boolean(safeSrc) && failedSrc !== safeSrc;

  if (!showImage || !safeSrc) {
    return (
      <div
        data-testid="hero-image-fallback"
        aria-hidden="true"
        className="absolute inset-0 bg-gradient-to-br from-brand-900 via-brand-700 to-brand-900"
      />
    );
  }

  return (
    <Image
      src={safeSrc}
      alt={alt}
      fill
      priority
      fetchPriority="high"
      sizes="(min-width: 1280px) 1280px, 100vw"
      className="object-cover object-center"
      onError={() => setFailedSrc(safeSrc)}
    />
  );
}
