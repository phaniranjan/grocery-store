"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  GUEST_CART_STORAGE_KEY,
  clearGuestCartEntries,
  formatMilliQty,
  hydrateGuestCartFromProducts,
  parseMilliQty,
  readGuestCartEntries,
  validateCartQuantityInput,
  writeGuestCartEntries,
} from "@/lib/cart/guest-cart";
import type {
  CartMergeNoticeResponse,
  CartMergeResponse,
  CartResponse,
  CustomerRegisterRequest,
  CustomerSessionMeResponse,
  GuestCartEntry,
  SubstitutionPreference,
} from "@/lib/cart/types";
import type { PricingUnit, StorefrontProduct } from "@/lib/catalogue/types";

export interface CartActionResult {
  ok: boolean;
  error?: string;
  mergeOk?: boolean;
  mergeError?: string;
}

export interface StorefrontCartContextValue {
  isLoading: boolean;
  isMutating: boolean;
  authStatus: "loading" | "authenticated" | "guest";
  customer: CustomerSessionMeResponse | null;
  cart: CartResponse | null;
  itemCount: number;
  mergeNotices: CartMergeNoticeResponse[];
  pendingMergeError: string | null;
  pendingGuestCount: number;
  errorMessage: string | null;
  refreshCart: () => Promise<void>;
  markSessionExpired: () => Promise<void>;
  addItem: (
    product: StorefrontProduct,
    quantity: string,
    substitutionPref?: SubstitutionPreference,
  ) => Promise<CartActionResult>;
  updateItem: (
    productId: string,
    updates: { quantity?: string; substitution_pref?: SubstitutionPreference },
    options?: { pricingUnit?: PricingUnit; product?: StorefrontProduct },
  ) => Promise<CartActionResult>;
  removeItem: (productId: string) => Promise<CartActionResult>;
  applyPromo: (code: string) => Promise<CartActionResult>;
  removePromo: () => Promise<CartActionResult>;
  clearCart: () => Promise<CartActionResult>;
  loginCustomer: (email: string, password: string) => Promise<CartActionResult>;
  registerCustomer: (payload: CustomerRegisterRequest) => Promise<CartActionResult>;
  logoutCustomer: () => Promise<CartActionResult>;
  retryGuestMerge: () => Promise<CartActionResult>;
  dismissPendingMergeError: () => void;
  dismissMergeNotices: () => void;
}

const StorefrontCartContext = createContext<StorefrontCartContextValue | null>(null);

async function parseErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload.error?.message) {
      return payload.error.message;
    }
  } catch {
    // Keep fallback error message
  }
  return fallback;
}

async function hydrateGuestCartFromApi(entries: GuestCartEntry[]): Promise<CartResponse> {
  if (entries.length === 0) {
    return hydrateGuestCartFromProducts([], new Map());
  }

  const productMap = new Map<string, StorefrontProduct>();
  await Promise.all(
    entries.map(async (entry) => {
      try {
        const resp = await fetch(`/api/catalogue/products/${entry.product_id}`, {
          method: "GET",
          cache: "no-store",
        });
        if (resp.ok) {
          const product = (await resp.json()) as StorefrontProduct;
          productMap.set(product.id, product);
        }
      } catch {
        // Skip unreachable product cleanly
      }
    }),
  );

  return hydrateGuestCartFromProducts(entries, productMap);
}

export function StorefrontCartProvider({ children }: { children: ReactNode }) {
  const [isLoading, setIsLoading] = useState(true);
  const [isMutating, setIsMutating] = useState(false);
  const [authStatus, setAuthStatus] = useState<"loading" | "authenticated" | "guest">("loading");
  const [customer, setCustomer] = useState<CustomerSessionMeResponse | null>(null);
  const [cart, setCart] = useState<CartResponse | null>(null);
  const [mergeNotices, setMergeNotices] = useState<CartMergeNoticeResponse[]>([]);
  const [pendingMergeError, setPendingMergeError] = useState<string | null>(null);
  const [pendingGuestCount, setPendingGuestCount] = useState(0);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const authStatusRef = useRef(authStatus);
  authStatusRef.current = authStatus;

  const markSessionExpired = useCallback(async () => {
    authStatusRef.current = "guest";
    setAuthStatus("guest");
    setCustomer(null);
    setMergeNotices([]);
    setPendingMergeError(null);
    setErrorMessage("Your session has expired. Please sign in again.");
    const localGuestEntries = readGuestCartEntries();
    setPendingGuestCount(localGuestEntries.length);
    const hydrated = await hydrateGuestCartFromApi(localGuestEntries);
    setCart(hydrated);
  }, []);

  const refreshCart = useCallback(async () => {
    setIsLoading(true);
    setErrorMessage(null);
    const localGuestEntries = readGuestCartEntries();
    setPendingGuestCount(localGuestEntries.length);

    try {
      const meResp = await fetch("/api/customer/auth/me", {
        method: "GET",
        cache: "no-store",
      });
      if (meResp.ok) {
        const meData = (await meResp.json()) as CustomerSessionMeResponse;
        if (meData.authenticated && meData.user) {
          setAuthStatus("authenticated");
          setCustomer(meData);
          const cartResp = await fetch("/api/cart", {
            method: "GET",
            cache: "no-store",
          });
          if (cartResp.status === 401) {
            await markSessionExpired();
            setErrorMessage("Your session has expired. Please sign in again.");
            return;
          }
          if (!cartResp.ok) {
            setErrorMessage(
              await parseErrorMessage(cartResp, "Unable to load your saved cart right now."),
            );
            return;
          }
          const cartData = (await cartResp.json()) as CartResponse;
          setCart(cartData);
          return;
        }
      } else {
        setErrorMessage(
          await parseErrorMessage(meResp, "Unable to verify your account session right now."),
        );
      }

      setAuthStatus("guest");
      setCustomer(null);
      const hydrated = await hydrateGuestCartFromApi(localGuestEntries);
      setCart(hydrated);
    } catch {
      setAuthStatus("guest");
      setCustomer(null);
      setErrorMessage("Network error while loading shopping cart.");
    } finally {
      setIsLoading(false);
    }
  }, [markSessionExpired]);

  useEffect(() => {
    void refreshCart();
  }, [refreshCart]);

  useEffect(() => {
    const handleStorage = (event: StorageEvent) => {
      if (event.key === GUEST_CART_STORAGE_KEY && authStatusRef.current === "guest") {
        void refreshCart();
      }
    };
    window.addEventListener("storage", handleStorage);
    return () => window.removeEventListener("storage", handleStorage);
  }, [refreshCart]);

  const addItem = useCallback(
    async (
      product: StorefrontProduct,
      quantity: string,
      substitutionPref?: SubstitutionPreference,
    ): Promise<CartActionResult> => {
      const validated = validateCartQuantityInput(quantity, product.pricing_unit);
      if (!validated.ok) {
        return { ok: false, error: validated.message };
      }

      setIsMutating(true);
      setErrorMessage(null);

      try {
        if (authStatusRef.current === "authenticated") {
          const resp = await fetch("/api/cart/items", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              product_id: product.id,
              quantity: validated.normalized,
              ...(substitutionPref ? { substitution_pref: substitutionPref } : {}),
            }),
          });
          if (resp.status === 401) {
            await markSessionExpired();
            return { ok: false, error: "Your session has expired. Please sign in again." };
          }
          if (!resp.ok) {
            const msg = await parseErrorMessage(resp, "Unable to add item to cart.");
            return { ok: false, error: msg };
          }
          const nextCart = (await resp.json()) as CartResponse;
          setCart(nextCart);
          return { ok: true };
        }

        const availableMilli = parseMilliQty(product.available_qty) ?? 0n;
        if (!product.is_active) {
          return { ok: false, error: "This product is currently unavailable." };
        }
        if (!product.in_stock || availableMilli <= 0n) {
          return { ok: false, error: `${product.name} is currently out of stock.` };
        }

        const entries = readGuestCartEntries();
        const existingIdx = entries.findIndex((item) => item.product_id === product.id);
        const existingEntry = existingIdx >= 0 ? entries[existingIdx] : undefined;
        const existingMilli = existingEntry
          ? (parseMilliQty(existingEntry.quantity) ?? 0n)
          : 0n;
        const nextMilli = existingMilli + validated.milli;
        if (nextMilli > availableMilli) {
          return {
            ok: false,
            error: `Only ${product.available_qty} of ${product.name} available in stock.`,
          };
        }

        const nextEntry: GuestCartEntry = {
          product_id: product.id,
          quantity: formatMilliQty(nextMilli),
          substitution_pref: substitutionPref ?? existingEntry?.substitution_pref ?? null,
          unit_price_snapshot_eur: product.unit_price_incl_vat,
          deposit_snapshot_eur: product.deposit_amount_eur,
          tax_rate_snapshot: product.tax_category.rate,
        };

        const nextEntries = [...entries];
        if (existingIdx >= 0) {
          nextEntries[existingIdx] = nextEntry;
        } else {
          nextEntries.push(nextEntry);
        }
        writeGuestCartEntries(nextEntries);
        setPendingGuestCount(nextEntries.length);
        const hydrated = await hydrateGuestCartFromApi(nextEntries);
        setCart(hydrated);
        return { ok: true };
      } catch {
        return { ok: false, error: "Network error while updating cart." };
      } finally {
        setIsMutating(false);
      }
    },
    [markSessionExpired],
  );

  const updateItem = useCallback(
    async (
      productId: string,
      updates: { quantity?: string; substitution_pref?: SubstitutionPreference },
      options?: { pricingUnit?: PricingUnit; product?: StorefrontProduct },
    ): Promise<CartActionResult> => {
      let normalizedQty: string | undefined;
      let nextMilli: bigint | undefined;

      if (updates.quantity !== undefined) {
        const unit = options?.pricingUnit ?? "KG";
        const validated = validateCartQuantityInput(updates.quantity, unit);
        if (!validated.ok) {
          return { ok: false, error: validated.message };
        }
        normalizedQty = validated.normalized;
        nextMilli = validated.milli;
      }

      setIsMutating(true);
      setErrorMessage(null);
      try {
        if (authStatusRef.current === "authenticated") {
          const resp = await fetch(`/api/cart/items/${productId}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              ...(normalizedQty !== undefined ? { quantity: normalizedQty } : {}),
              ...(updates.substitution_pref !== undefined
                ? { substitution_pref: updates.substitution_pref }
                : {}),
            }),
          });
          if (resp.status === 401) {
            await markSessionExpired();
            return { ok: false, error: "Your session has expired. Please sign in again." };
          }
          if (!resp.ok) {
            const msg = await parseErrorMessage(resp, "Unable to update cart item.");
            return { ok: false, error: msg };
          }
          const nextCart = (await resp.json()) as CartResponse;
          setCart(nextCart);
          return { ok: true };
        }

        const entries = readGuestCartEntries();
        const idx = entries.findIndex((item) => item.product_id === productId);
        const existing = idx >= 0 ? entries[idx] : undefined;
        if (!existing) {
          return { ok: false, error: "Cart item not found." };
        }

        let liveProduct = options?.product;
        if (normalizedQty !== undefined && !liveProduct) {
          const prodResp = await fetch(`/api/catalogue/products/${productId}`, {
            method: "GET",
            cache: "no-store",
          });
          if (prodResp.ok) {
            liveProduct = (await prodResp.json()) as StorefrontProduct;
          }
        }

        if (normalizedQty !== undefined && liveProduct && nextMilli !== undefined) {
          const availableMilli = parseMilliQty(liveProduct.available_qty) ?? 0n;
          if (!liveProduct.is_active) {
            return { ok: false, error: "This product is currently unavailable." };
          }
          if (availableMilli <= 0n) {
            return { ok: false, error: `${liveProduct.name} is currently out of stock.` };
          }
          if (nextMilli > availableMilli) {
            return {
              ok: false,
              error: `Only ${liveProduct.available_qty} of ${liveProduct.name} available in stock.`,
            };
          }
        }

        const nextEntry: GuestCartEntry = {
          ...existing,
          ...(normalizedQty !== undefined ? { quantity: normalizedQty } : {}),
          ...(updates.substitution_pref !== undefined
            ? { substitution_pref: updates.substitution_pref }
            : {}),
          // Changing quantity refreshes snapshots to acknowledge live pricing; substitution-only keeps prior snapshot.
          ...(normalizedQty !== undefined && liveProduct
            ? {
                unit_price_snapshot_eur: liveProduct.unit_price_incl_vat,
                deposit_snapshot_eur: liveProduct.deposit_amount_eur,
                tax_rate_snapshot: liveProduct.tax_category.rate,
              }
            : {}),
        };

        const nextEntries = [...entries];
        nextEntries[idx] = nextEntry;
        writeGuestCartEntries(nextEntries);
        setPendingGuestCount(nextEntries.length);
        const hydrated = await hydrateGuestCartFromApi(nextEntries);
        setCart(hydrated);
        return { ok: true };
      } catch {
        return { ok: false, error: "Network error while updating cart item." };
      } finally {
        setIsMutating(false);
      }
    },
    [markSessionExpired],
  );

  const removeItem = useCallback(async (productId: string): Promise<CartActionResult> => {
    setIsMutating(true);
    setErrorMessage(null);
    try {
      if (authStatusRef.current === "authenticated") {
        const resp = await fetch(`/api/cart/items/${productId}`, {
          method: "DELETE",
        });
        if (resp.status === 401) {
          await markSessionExpired();
          return { ok: false, error: "Your session has expired. Please sign in again." };
        }
        if (!resp.ok) {
          return { ok: false, error: await parseErrorMessage(resp, "Unable to remove item.") };
        }
        setCart((await resp.json()) as CartResponse);
        return { ok: true };
      }

      const nextEntries = readGuestCartEntries().filter((item) => item.product_id !== productId);
      writeGuestCartEntries(nextEntries);
      setPendingGuestCount(nextEntries.length);
      setCart(await hydrateGuestCartFromApi(nextEntries));
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while removing item." };
    } finally {
      setIsMutating(false);
    }
  }, [markSessionExpired]);

  const applyPromo = useCallback(async (code: string): Promise<CartActionResult> => {
    if (authStatusRef.current !== "authenticated") {
      return { ok: false, error: "Sign in to apply a promo code." };
    }
    const trimmed = code.trim();
    if (!trimmed) {
      return { ok: false, error: "Enter a promo code to apply." };
    }
    setIsMutating(true);
    setErrorMessage(null);
    try {
      const resp = await fetch("/api/cart/promo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: trimmed }),
      });
      if (resp.status === 401) {
        await markSessionExpired();
        return { ok: false, error: "Your session has expired. Please sign in again." };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error: await parseErrorMessage(resp, "Unable to apply that promo code."),
        };
      }
      setCart((await resp.json()) as CartResponse);
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while applying promo code." };
    } finally {
      setIsMutating(false);
    }
  }, [markSessionExpired]);

  const removePromo = useCallback(async (): Promise<CartActionResult> => {
    if (authStatusRef.current !== "authenticated") {
      return { ok: false, error: "Sign in to manage promo codes." };
    }
    setIsMutating(true);
    setErrorMessage(null);
    try {
      const resp = await fetch("/api/cart/promo", { method: "DELETE" });
      if (resp.status === 401) {
        await markSessionExpired();
        return { ok: false, error: "Your session has expired. Please sign in again." };
      }
      if (!resp.ok) {
        return {
          ok: false,
          error: await parseErrorMessage(resp, "Unable to remove promo code."),
        };
      }
      setCart((await resp.json()) as CartResponse);
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while removing promo code." };
    } finally {
      setIsMutating(false);
    }
  }, [markSessionExpired]);

  const clearCart = useCallback(async (): Promise<CartActionResult> => {
    setIsMutating(true);
    setErrorMessage(null);
    try {
      if (authStatusRef.current === "authenticated") {
        const resp = await fetch("/api/cart", { method: "DELETE" });
        if (resp.status === 401) {
          await markSessionExpired();
          return { ok: false, error: "Your session has expired. Please sign in again." };
        }
        if (!resp.ok) {
          return { ok: false, error: await parseErrorMessage(resp, "Unable to clear cart.") };
        }
        setCart((await resp.json()) as CartResponse);
        return { ok: true };
      }

      clearGuestCartEntries();
      setPendingGuestCount(0);
      setCart(hydrateGuestCartFromProducts([], new Map()));
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while clearing cart." };
    } finally {
      setIsMutating(false);
    }
  }, [markSessionExpired]);

  const mergeGuestAfterAuth = useCallback(async (): Promise<CartActionResult> => {
    const guestEntries = readGuestCartEntries();
    setPendingGuestCount(guestEntries.length);

    if (guestEntries.length > 0) {
      let mergeErrorMsg: string | null = null;
      try {
        const mergeResp = await fetch("/api/cart/merge", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            items: guestEntries.map((entry) => ({
              product_id: entry.product_id,
              quantity: entry.quantity,
              substitution_pref: entry.substitution_pref,
            })),
          }),
        });
        if (mergeResp.ok) {
          const merged = (await mergeResp.json()) as CartMergeResponse;
          clearGuestCartEntries();
          setPendingGuestCount(0);
          setPendingMergeError(null);
          setMergeNotices(merged.notices);
          setCart(merged.cart);
          return { ok: true };
        }
        if (mergeResp.status === 401) {
          await markSessionExpired();
          return { ok: false, error: "Your session has expired. Please sign in again." };
        }
        mergeErrorMsg = await parseErrorMessage(
          mergeResp,
          "Unable to merge your browser cart items right now.",
        );
      } catch {
        mergeErrorMsg = "Network error while merging your browser cart items.";
      }

      // Retain local guest entries until backend confirms merge; still try loading saved cart.
      setPendingMergeError(mergeErrorMsg);
      try {
        const cartResp = await fetch("/api/cart", { method: "GET", cache: "no-store" });
        if (cartResp.ok) {
          setCart((await cartResp.json()) as CartResponse);
        }
      } catch {
        // Ignore secondary fetch error; merge error remains surfaced for retry
      }
      return { ok: false, error: mergeErrorMsg };
    }

    setPendingMergeError(null);
    const cartResp = await fetch("/api/cart", { method: "GET", cache: "no-store" });
    if (cartResp.status === 401) {
      await markSessionExpired();
      return { ok: false, error: "Your session has expired. Please sign in again." };
    }
    if (!cartResp.ok) {
      const msg = await parseErrorMessage(cartResp, "Unable to load your saved cart right now.");
      setErrorMessage(msg);
      return { ok: false, error: msg };
    }
    setCart((await cartResp.json()) as CartResponse);
    return { ok: true };
  }, [markSessionExpired]);

  const retryGuestMerge = useCallback(async (): Promise<CartActionResult> => {
    if (authStatusRef.current !== "authenticated") {
      return { ok: false, error: "Sign in to merge your browser cart." };
    }
    setIsMutating(true);
    try {
      return await mergeGuestAfterAuth();
    } finally {
      setIsMutating(false);
    }
  }, [mergeGuestAfterAuth]);

  const dismissPendingMergeError = useCallback(() => {
    setPendingMergeError(null);
  }, []);

  const loginCustomer = useCallback(
    async (email: string, password: string): Promise<CartActionResult> => {
      setIsMutating(true);
      setErrorMessage(null);
      try {
        const resp = await fetch("/api/customer/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email, password }),
        });
        if (!resp.ok) {
          return {
            ok: false,
            error: await parseErrorMessage(resp, "Unable to sign in right now."),
          };
        }
        const me = (await resp.json()) as CustomerSessionMeResponse;
        setAuthStatus("authenticated");
        authStatusRef.current = "authenticated";
        setCustomer(me);
        const mergeResult = await mergeGuestAfterAuth();
        return {
          ok: true,
          mergeOk: mergeResult.ok,
          mergeError: mergeResult.error,
        };
      } catch {
        return { ok: false, error: "Network error while signing in." };
      } finally {
        setIsMutating(false);
      }
    },
    [mergeGuestAfterAuth],
  );

  const registerCustomer = useCallback(
    async (payload: CustomerRegisterRequest): Promise<CartActionResult> => {
      setIsMutating(true);
      setErrorMessage(null);
      try {
        const resp = await fetch("/api/customer/auth/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!resp.ok) {
          return {
            ok: false,
            error: await parseErrorMessage(resp, "Unable to create account right now."),
          };
        }
        const me = (await resp.json()) as CustomerSessionMeResponse;
        setAuthStatus("authenticated");
        authStatusRef.current = "authenticated";
        setCustomer(me);
        const mergeResult = await mergeGuestAfterAuth();
        return {
          ok: true,
          mergeOk: mergeResult.ok,
          mergeError: mergeResult.error,
        };
      } catch {
        return { ok: false, error: "Network error while creating account." };
      } finally {
        setIsMutating(false);
      }
    },
    [mergeGuestAfterAuth],
  );

  const logoutCustomer = useCallback(async (): Promise<CartActionResult> => {
    setIsMutating(true);
    setErrorMessage(null);
    try {
      const resp = await fetch("/api/customer/auth/logout", { method: "POST" });
      if (!resp.ok) {
        return {
          ok: false,
          error: await parseErrorMessage(resp, "Unable to sign out right now."),
        };
      }
      setAuthStatus("guest");
      authStatusRef.current = "guest";
      setCustomer(null);
      setMergeNotices([]);
      setPendingMergeError(null);
      const guestEntries = readGuestCartEntries();
      setPendingGuestCount(guestEntries.length);
      const hydrated = await hydrateGuestCartFromApi(guestEntries);
      setCart(hydrated);
      return { ok: true };
    } catch {
      return { ok: false, error: "Network error while signing out." };
    } finally {
      setIsMutating(false);
    }
  }, []);

  const dismissMergeNotices = useCallback(() => {
    setMergeNotices([]);
  }, []);

  const itemCount = cart?.item_count ?? 0;

  const value = useMemo<StorefrontCartContextValue>(
    () => ({
      isLoading,
      isMutating,
      authStatus,
      customer,
      cart,
      itemCount,
      mergeNotices,
      pendingMergeError,
      pendingGuestCount,
      errorMessage,
      refreshCart,
      markSessionExpired,
      addItem,
      updateItem,
      removeItem,
      clearCart,
      applyPromo,
      removePromo,
      loginCustomer,
      registerCustomer,
      logoutCustomer,
      retryGuestMerge,
      dismissPendingMergeError,
      dismissMergeNotices,
    }),
    [
      addItem,
      applyPromo,
      authStatus,
      cart,
      clearCart,
      customer,
      dismissMergeNotices,
      dismissPendingMergeError,
      errorMessage,
      isLoading,
      isMutating,
      itemCount,
      loginCustomer,
      logoutCustomer,
      markSessionExpired,
      mergeNotices,
      pendingGuestCount,
      pendingMergeError,
      refreshCart,
      registerCustomer,
      removeItem,
      removePromo,
      retryGuestMerge,
      updateItem,
    ],
  );

  return <StorefrontCartContext.Provider value={value}>{children}</StorefrontCartContext.Provider>;
}

export function useOptionalStorefrontCart(): StorefrontCartContextValue | null {
  return useContext(StorefrontCartContext);
}
