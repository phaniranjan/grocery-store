import type { components } from "@/lib/api/generated/schema";

export type OrderStatus = components["schemas"]["OrderStatus"];
export type PaymentStatus = components["schemas"]["PaymentStatus"];
export type OrderSummaryResponse = components["schemas"]["OrderSummaryResponse"];
export type OrderDetailResponse = components["schemas"]["OrderDetailResponse"];
export type OrderListResponse = components["schemas"]["OrderListResponse"];
export type OrderPaymentSessionResponse = components["schemas"]["OrderPaymentSessionResponse"];
export type CustomerOrderCancelRequest = components["schemas"]["CustomerOrderCancelRequest"];
export type LocalPaymentSimulationRequest = components["schemas"]["LocalPaymentSimulationRequest"];
