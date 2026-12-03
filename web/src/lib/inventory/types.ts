import type { components } from "@/lib/api/generated/schema";

export type InventoryItem = components["schemas"]["InventoryItemResponse"];
export type InventoryListResponse = components["schemas"]["InventoryListResponse"];
export type InventoryMovement = components["schemas"]["InventoryMovementResponse"];
export type InventoryMovementListResponse = components["schemas"]["InventoryMovementListResponse"];
export type InventoryAdjustmentRequest = components["schemas"]["InventoryAdjustmentRequest"];
export type InventoryAdjustmentResponse = components["schemas"]["InventoryAdjustmentResponse"];
export type BulkInventoryImportResponse = components["schemas"]["BulkInventoryImportResponse"];
export type InventoryMovementReason = components["schemas"]["InventoryMovementReason"];
export type PricingUnit = components["schemas"]["PricingUnit"];

export type ManualAdjustmentReason = "RESTOCK" | "STOCK_TAKE" | "DAMAGE" | "EXPIRY";

export interface BffErrorDetail {
  row?: number;
  first_row?: number;
  sku?: string;
  field?: string;
  product_id?: string;
  reserved_qty?: string;
  requested_on_hand_qty?: string;
  counted_qty?: string;
  [key: string]: unknown;
}

export interface BffApiErrorPayload {
  error: {
    code: string;
    message: string;
    details?: BffErrorDetail[];
    request_id?: string;
  };
}
