from typing import Any


class DomainException(Exception):
    """Framework-independent base exception for all domain and application errors."""

    default_code = "DOMAIN_ERROR"
    default_message = "A domain rule violation occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        self.code = code or self.default_code
        self.message = message or self.default_message
        self.details = details or []
        super().__init__(self.message)


class ValidationDomainError(DomainException):
    default_code = "VALIDATION_ERROR"
    default_message = "Input violates domain validation rules."


class AuthenticationError(DomainException):
    default_code = "AUTHENTICATION_FAILED"
    default_message = "Authentication failed."


class PermissionDeniedError(DomainException):
    default_code = "PERMISSION_DENIED"
    default_message = "You do not have permission to perform this action."


class NotFoundError(DomainException):
    default_code = "RESOURCE_NOT_FOUND"
    default_message = "The requested resource was not found."


class ConflictError(DomainException):
    default_code = "CONFLICT"
    default_message = "Operation conflicts with current resource state."


class InsufficientStockError(ConflictError):
    default_code = "INSUFFICIENT_STOCK"
    default_message = "Insufficient stock available for one or more items."


class SlotFullError(ConflictError):
    default_code = "SLOT_FULL"
    default_message = "The selected fulfilment slot has reached capacity."


class InvalidOrderStateTransitionError(ConflictError):
    default_code = "INVALID_ORDER_STATE_TRANSITION"
    default_message = "Order cannot transition to the requested status."


class IdempotencyInProgressError(ConflictError):
    default_code = "IDEMPOTENCY_IN_PROGRESS"
    default_message = "An identical request is currently being processed."


class IdempotencyConflictError(ValidationDomainError):
    default_code = "IDEMPOTENCY_KEY_CONFLICT"
    default_message = "Idempotency-Key was reused with a different request payload."


class TaxConfigurationUnconfirmedError(ValidationDomainError):
    default_code = "TAX_CONFIGURATION_UNCONFIRMED"
    default_message = "Store tax configuration must be confirmed before checkout."


class PaymentRejectedError(ValidationDomainError):
    default_code = "PAYMENT_REJECTED"
    default_message = "Payment was rejected by the payment provider."


class ExternalServiceUnavailableError(DomainException):
    default_code = "EXTERNAL_SERVICE_UNAVAILABLE"
    default_message = "An external service dependency is temporarily unavailable."


class RateLimitExceededError(DomainException):
    default_code = "RATE_LIMIT_EXCEEDED"
    default_message = "Too many requests. Please try again later."
