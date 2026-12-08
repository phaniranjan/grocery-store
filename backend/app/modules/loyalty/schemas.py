from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.money import to_decimal
from app.modules.loyalty.models import LoyaltyTransactionType


class LoyaltyConfigResponse(BaseModel):
    """Store-wide configurable loyalty earn and redemption parameters."""

    is_enabled: bool
    earn_points_per_eur: Decimal
    redeem_points_per_eur: int
    min_redeem_points: int
    max_redeem_pct_of_merchandise: int
    updated_by_user_id: UUID | None = None
    updated_at: datetime


class LoyaltyConfigUpdateRequest(BaseModel):
    """Store Manager / Admin request to update loyalty rules."""

    is_enabled: bool | None = None
    earn_points_per_eur: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    redeem_points_per_eur: int | None = Field(default=None, ge=1, le=10000)
    min_redeem_points: int | None = Field(default=None, ge=0, le=100000)
    max_redeem_pct_of_merchandise: int | None = Field(default=None, ge=1, le=100)

    @field_validator("earn_points_per_eur", mode="before")
    @classmethod
    def _reject_float_earn_rate(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, (float, bool)):
            raise ValueError("earn_points_per_eur must not be a binary float or boolean.")
        if not isinstance(value, (Decimal, int, str)):
            raise ValueError("earn_points_per_eur must be a decimal string, integer, or Decimal.")
        dec = to_decimal(value)
        if dec != dec.quantize(Decimal("0.01")):
            raise ValueError("earn_points_per_eur must have at most 2 decimal places.")
        return dec

    @model_validator(mode="after")
    def _require_any_field(self) -> "LoyaltyConfigUpdateRequest":
        if (
            self.is_enabled is None
            and self.earn_points_per_eur is None
            and self.redeem_points_per_eur is None
            and self.min_redeem_points is None
            and self.max_redeem_pct_of_merchandise is None
        ):
            raise ValueError("Provide at least one loyalty configuration field to update.")
        return self


class LoyaltyAccountSummaryResponse(BaseModel):
    """Authenticated customer's loyalty balance, redeemable estimate, and store rules."""

    customer_id: UUID
    points_balance: int
    redeemable_points: int
    estimated_redeemable_eur: Decimal
    lifetime_points_earned: int
    lifetime_points_redeemed: int
    config: LoyaltyConfigResponse


class LoyaltyTransactionResponse(BaseModel):
    """Immutable loyalty ledger entry representation."""

    id: UUID
    transaction_type: LoyaltyTransactionType
    points_delta: int
    balance_after: int
    qualifying_amount_eur: Decimal | None = None
    order_id: UUID | None = None
    refund_id: UUID | None = None
    actor_user_id: UUID | None = None
    reason: str
    created_at: datetime


class LoyaltyTransactionListResponse(BaseModel):
    """Paginated listing of loyalty transactions."""

    items: list[LoyaltyTransactionResponse]
    total: int
    limit: int
    offset: int


class AdminLoyaltyCustomerSummaryResponse(BaseModel):
    """Customer wallet summary displayed in admin loyalty management."""

    customer_id: UUID
    email: str
    first_name: str
    last_name: str
    points_balance: int
    redeemable_points: int
    lifetime_points_earned: int
    lifetime_points_redeemed: int
    updated_at: datetime | None = None


class AdminLoyaltyCustomerListResponse(BaseModel):
    """Paginated search results of customer loyalty wallets."""

    items: list[AdminLoyaltyCustomerSummaryResponse]
    total: int
    limit: int
    offset: int


class AdminLoyaltyCustomerDetailResponse(BaseModel):
    """Customer loyalty profile, current balance, and recent transaction history."""

    customer: AdminLoyaltyCustomerSummaryResponse
    transactions: list[LoyaltyTransactionResponse]
    total_transactions: int
    limit: int
    offset: int


class AdminLoyaltyAdjustmentRequest(BaseModel):
    """Manager-only manual credit or debit to a customer's loyalty balance."""

    points_delta: int = Field(ge=-100000, le=100000)
    reason: str = Field(min_length=3, max_length=300)

    @field_validator("points_delta")
    @classmethod
    def _reject_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("points_delta cannot be zero.")
        return value

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 3:
            raise ValueError("reason must be at least 3 non-whitespace characters.")
        return stripped
