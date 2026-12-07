import type { components } from "@/lib/api/generated/schema";

export type RefundRequestStatus = components["schemas"]["RefundRequestStatus"];
export type RefundReasonCode = components["schemas"]["RefundReasonCode"];
export type ReturnMethod = components["schemas"]["ReturnMethod"];
export type ReturnStatus = components["schemas"]["ReturnStatus"];
export type RefundStatus = components["schemas"]["RefundStatus"];
export type PaymentStatus = components["schemas"]["PaymentStatus"];
export type PricingUnit = components["schemas"]["PricingUnit"];

export type RefundRequestItemInput = components["schemas"]["RefundRequestItemInput"];
export type RefundRequestCreateRequest = components["schemas"]["RefundRequestCreateRequest"];
export type RefundRequestReviewRequest = components["schemas"]["RefundRequestReviewRequest"];
export type RefundRequestApproveRequest = components["schemas"]["RefundRequestApproveRequest"];
export type RefundRequestDecisionRequest = components["schemas"]["RefundRequestDecisionRequest"];
export type RefundRequestItemResponse = components["schemas"]["RefundRequestItemResponse"];
export type LinkedStripeRefundSummary = components["schemas"]["LinkedStripeRefundSummary"];
export type LinkedReturnSummary = components["schemas"]["LinkedReturnSummary"];
export type RefundRequestResponse = components["schemas"]["RefundRequestResponse"];
export type RefundRequestListResponse = components["schemas"]["RefundRequestListResponse"];

export type AdminRefundLedgerItemResponse = components["schemas"]["AdminRefundLedgerItemResponse"];
export type AdminRefundLedgerListResponse = components["schemas"]["AdminRefundLedgerListResponse"];
export type AdminManualRefundRequest = components["schemas"]["AdminManualRefundRequest"];
export type AdminManualRefundResponse = components["schemas"]["AdminManualRefundResponse"];

export type ReturnItemCreateInput = components["schemas"]["ReturnItemCreateInput"];
export type ReturnCreateRequest = components["schemas"]["ReturnCreateRequest"];
export type AdminReturnCreateRequest = components["schemas"]["AdminReturnCreateRequest"];
export type ReturnDecisionRequest = components["schemas"]["ReturnDecisionRequest"];
export type ReturnReceiveItemInput = components["schemas"]["ReturnReceiveItemInput"];
export type ReturnReceiveRequest = components["schemas"]["ReturnReceiveRequest"];
export type ReturnInspectItemInput = components["schemas"]["ReturnInspectItemInput"];
export type ReturnInspectRequest = components["schemas"]["ReturnInspectRequest"];
export type ReturnItemResponse = components["schemas"]["ReturnItemResponse"];
export type ReturnResponse = components["schemas"]["ReturnResponse"];
export type ReturnListResponse = components["schemas"]["ReturnListResponse"];
