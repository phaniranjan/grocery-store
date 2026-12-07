import type { components } from "@/lib/api/generated/schema";

export type OrderStatus = components["schemas"]["OrderStatus"];
export type PickStatus = components["schemas"]["PickStatus"];
export type OrderItemPickAction = components["schemas"]["OrderItemPickAction"];
export type FulfilmentType = components["schemas"]["FulfilmentType"];
export type PaymentStatus = components["schemas"]["PaymentStatus"];
export type RefundStatus = components["schemas"]["RefundStatus"];
export type DeliveryFulfilmentStatus = components["schemas"]["DeliveryFulfilmentStatus"];
export type DeliveryCompletionOutcome = components["schemas"]["DeliveryCompletionOutcome"];
export type CollectionFulfilmentStatus = components["schemas"]["CollectionFulfilmentStatus"];
export type SubstitutionPreference = components["schemas"]["SubstitutionPreference"];

export type OrderSummaryResponse = components["schemas"]["OrderSummaryResponse"];
export type AdminCollectionFulfilmentSnapshot = Omit<
  components["schemas"]["CollectionFulfilmentSnapshotResponse"],
  "pickup_code"
>;
export type OrderDetailResponse = Omit<
  components["schemas"]["OrderDetailResponse"],
  "collection_fulfilment"
> & {
  collection_fulfilment?: AdminCollectionFulfilmentSnapshot | null;
};
export type OrderListResponse = components["schemas"]["OrderListResponse"];
export type OrderItemResponse = components["schemas"]["OrderItemResponse"];
export type OrderSlotSummaryResponse = components["schemas"]["OrderSlotSummaryResponse"];
export type OrderSubstitutionResponse = components["schemas"]["OrderSubstitutionResponse"];
export type OrderStatusHistoryResponse = components["schemas"]["OrderStatusHistoryResponse"];
export type OrderPaymentSummaryResponse = components["schemas"]["OrderPaymentSummaryResponse"];
export type AdminOrderStatusTransitionRequest =
  components["schemas"]["AdminOrderStatusTransitionRequest"];
export type OrderItemPickRequest = components["schemas"]["OrderItemPickRequest"];
export type OrderItemSubstituteRequest = components["schemas"]["OrderItemSubstituteRequest"];

export type DeliveryManifestItemResponse = components["schemas"]["DeliveryManifestItemResponse"];
export type DeliveryManifestListResponse = components["schemas"]["DeliveryManifestListResponse"];
export type DeliveryDispatchRequest = components["schemas"]["DeliveryDispatchRequest"];
export type DeliveryCompleteRequest = components["schemas"]["DeliveryCompleteRequest"];

export type CollectionQueueItemResponse = components["schemas"]["CollectionQueueItemResponse"];
export type CollectionQueueListResponse = components["schemas"]["CollectionQueueListResponse"];
export type CollectionReadyRequest = components["schemas"]["CollectionReadyRequest"];
export type CollectionHandoverRequest = components["schemas"]["CollectionHandoverRequest"];

export type SlotResponse = components["schemas"]["SlotResponse"];
export type AdminSlotListResponse = components["schemas"]["AdminSlotListResponse"];
export type SlotGenerateRequest = components["schemas"]["SlotGenerateRequest"];
export type SlotGenerateResponse = components["schemas"]["SlotGenerateResponse"];
export type SlotCreateRequest = components["schemas"]["SlotCreateRequest"];
export type SlotUpdateRequest = components["schemas"]["SlotUpdateRequest"];

export interface OpsErrorDetail {
  sku?: string;
  requested_qty?: string;
  available_qty?: string;
  loc?: unknown;
  msg?: string;
  [key: string]: unknown;
}

export interface OpsApiErrorPayload {
  error: {
    code: string;
    message: string;
    details?: OpsErrorDetail[];
    request_id?: string;
  };
}
