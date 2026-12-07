import type { components } from "@/lib/api/generated/schema";

export type CartResponse = components["schemas"]["CartResponse"];
export type CartItemResponse = components["schemas"]["CartItemResponse"];
export type CartMergeResponse = components["schemas"]["CartMergeResponse"];
export type CartMergeNoticeResponse = components["schemas"]["CartMergeNoticeResponse"];
export type CartMergeNoticeCode = components["schemas"]["CartMergeNoticeCode"];
export type CartItemWarningResponse = components["schemas"]["CartItemWarningResponse"];
export type CartItemWarningCode = components["schemas"]["CartItemWarningCode"];
export type CartVatBucketResponse = components["schemas"]["CartVatBucketResponse"];
export type CartItemAddRequest = components["schemas"]["CartItemAddRequest"];
export type CartItemUpdateRequest = components["schemas"]["CartItemUpdateRequest"];
export type CartMergeRequest = components["schemas"]["CartMergeRequest"];
export type CartMergeItemRequest = components["schemas"]["CartMergeItemRequest"];
export type CartPromoApplyRequest = components["schemas"]["CartPromoApplyRequest"];
export type SubstitutionPreference = components["schemas"]["SubstitutionPreference"];
export type CustomerProfileResponse = components["schemas"]["CustomerProfileResponse"];
export type CustomerRegisterRequest = components["schemas"]["RegisterRequest"];

export interface GuestCartEntry {
  product_id: string;
  quantity: string;
  substitution_pref?: SubstitutionPreference | null;
  unit_price_snapshot_eur: string;
  deposit_snapshot_eur: string;
  tax_rate_snapshot: string;
}

export interface CustomerSessionMeResponse {
  authenticated: boolean;
  user: components["schemas"]["AuthenticatedUserResponse"] | null;
  profile: CustomerProfileResponse | null;
}
