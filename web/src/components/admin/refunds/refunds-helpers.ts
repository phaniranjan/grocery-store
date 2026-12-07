import type { BadgeTone } from "@/components/ui/badge";
import type {
  RefundReasonCode,
  RefundRequestStatus,
  RefundStatus,
  ReturnMethod,
  ReturnStatus,
} from "@/lib/returns-refunds/types";

export async function parseRefundsBffError(
  response: Response,
  fallbackMessage: string,
): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: { message?: string } };
    if (payload?.error?.message) {
      return payload.error.message;
    }
  } catch {
    // ignore malformed error payloads
  }
  return fallbackMessage;
}

export function formatRefundRequestStatusLabel(status: RefundRequestStatus): string {
  switch (status) {
    case "REQUESTED":
      return "Requested";
    case "UNDER_REVIEW":
      return "Under Review";
    case "APPROVED":
      return "Approved (Payout Pending)";
    case "REFUNDED":
      return "Refunded";
    case "REJECTED":
      return "Rejected";
    case "CANCELLED":
      return "Cancelled";
  }
}

export function refundRequestStatusTone(status: RefundRequestStatus): BadgeTone {
  switch (status) {
    case "REFUNDED":
      return "brand";
    case "REQUESTED":
    case "UNDER_REVIEW":
    case "APPROVED":
      return "amber";
    case "REJECTED":
      return "red";
    case "CANCELLED":
      return "neutral";
  }
}

export function formatReturnStatusLabel(status: ReturnStatus): string {
  switch (status) {
    case "REQUESTED":
      return "Requested";
    case "AUTHORIZED":
      return "Authorized";
    case "RECEIVED":
      return "Received (Awaiting Inspection)";
    case "INSPECTED":
      return "Inspected";
    case "REJECTED":
      return "Rejected";
    case "CANCELLED":
      return "Cancelled";
  }
}

export function returnStatusTone(status: ReturnStatus): BadgeTone {
  switch (status) {
    case "INSPECTED":
      return "brand";
    case "REQUESTED":
    case "AUTHORIZED":
    case "RECEIVED":
      return "amber";
    case "REJECTED":
      return "red";
    case "CANCELLED":
      return "neutral";
  }
}

export function formatRefundStatusLabel(status: RefundStatus): string {
  switch (status) {
    case "SUCCEEDED":
      return "Succeeded";
    case "PENDING":
      return "Pending";
    case "FAILED":
      return "Failed";
  }
}

export function refundStatusTone(status: RefundStatus): BadgeTone {
  switch (status) {
    case "SUCCEEDED":
      return "brand";
    case "PENDING":
      return "amber";
    case "FAILED":
      return "red";
  }
}

export function formatReasonCodeLabel(code: RefundReasonCode): string {
  switch (code) {
    case "MISSING_ITEM":
      return "Missing Item";
    case "DAMAGED_OR_SPOILED":
      return "Damaged / Spoiled";
    case "WRONG_ITEM":
      return "Wrong Item";
    case "QUALITY_ISSUE":
      return "Quality Issue";
    case "LATE_DELIVERY":
      return "Late Delivery";
    case "CHANGED_MIND":
      return "Changed Mind";
    case "OTHER":
      return "Other";
  }
}

export function formatReturnMethodLabel(method: ReturnMethod): string {
  return method === "DRIVER_PICKUP" ? "Driver Pickup" : "In-Store Drop-Off";
}
