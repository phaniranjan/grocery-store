import type { components } from "@/lib/api/generated/schema";

export type SupplierSummaryResponse = components["schemas"]["SupplierSummaryResponse"];
export type SupplierDetailResponse = components["schemas"]["SupplierDetailResponse"];
export type SupplierListResponse = components["schemas"]["SupplierListResponse"];
export type SupplierProductResponse = components["schemas"]["SupplierProductResponse"];
export type SupplierCreateRequest = components["schemas"]["SupplierCreateRequest"];
export type SupplierUpdateRequest = components["schemas"]["SupplierUpdateRequest"];
export type SupplierProductUpsertRequest = components["schemas"]["SupplierProductUpsertRequest"];

export type PurchaseOrderStatus = components["schemas"]["PurchaseOrderStatus"];
export type PurchaseOrderSummaryResponse = components["schemas"]["PurchaseOrderSummaryResponse"];
export type PurchaseOrderDetailResponse = components["schemas"]["PurchaseOrderDetailResponse"];
export type PurchaseOrderListResponse = components["schemas"]["PurchaseOrderListResponse"];
export type PurchaseOrderItemResponse = components["schemas"]["PurchaseOrderItemResponse"];
export type GoodsReceiptResponse = components["schemas"]["GoodsReceiptResponse"];
export type GoodsReceiptItemResponse = components["schemas"]["GoodsReceiptItemResponse"];
export type GoodsReceiptResultResponse = components["schemas"]["GoodsReceiptResultResponse"];

export type PurchaseOrderLineInput = components["schemas"]["PurchaseOrderLineInput"];
export type PurchaseOrderCreateRequest = components["schemas"]["PurchaseOrderCreateRequest"];
export type PurchaseOrderUpdateRequest = components["schemas"]["PurchaseOrderUpdateRequest"];
export type DraftPurchaseOrderFromLowStockRequest =
  components["schemas"]["DraftPurchaseOrderFromLowStockRequest"];
export type PurchaseOrderCancelRequest = components["schemas"]["PurchaseOrderCancelRequest"];
export type PurchaseOrderCloseShortRequest = components["schemas"]["PurchaseOrderCloseShortRequest"];
export type GoodsReceiptCreateRequest = components["schemas"]["GoodsReceiptCreateRequest"];

export interface PurchasingErrorDetail {
  sku?: string;
  accepted_qty?: string;
  outstanding_qty?: string;
  missing_product_ids?: string[];
  loc?: unknown;
  msg?: string;
  [key: string]: unknown;
}

export interface PurchasingApiErrorPayload {
  error: {
    code: string;
    message: string;
    details?: PurchasingErrorDetail[];
    request_id?: string;
  };
}
