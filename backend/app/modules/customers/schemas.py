from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.customers.eircode import normalize_and_validate_eircode
from app.modules.customers.models import SubstitutionPreference
from app.modules.customers.phone import normalize_and_validate_phone


def _strip_required_text(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value must not be blank")
    return stripped


def _strip_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class CustomerProfileResponse(BaseModel):
    """Customer profile payload returned for the authenticated customer."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    email: str
    first_name: str
    last_name: str
    phone: str
    default_substitution_pref: SubstitutionPreference
    marketing_opt_in: bool
    anonymized_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class UpdateCustomerProfileRequest(BaseModel):
    """Partial update payload for the authenticated customer's profile."""

    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = Field(default=None, min_length=5, max_length=32)
    default_substitution_pref: SubstitutionPreference | None = None
    marketing_opt_in: bool | None = None

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _validate_non_blank_strings(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Value must be a string.")
        return _strip_required_text(value)

    @field_validator("phone", mode="before")
    @classmethod
    def _validate_phone(cls, value: object) -> str | None:
        if value is None:
            return None
        return normalize_and_validate_phone(value)

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> "UpdateCustomerProfileRequest":
        if (
            self.first_name is None
            and self.last_name is None
            and self.phone is None
            and self.default_substitution_pref is None
            and self.marketing_opt_in is None
        ):
            raise ValueError("At least one profile field must be provided")
        return self


class CreateCustomerAddressRequest(BaseModel):
    """Payload to add a new saved delivery address for the authenticated customer."""

    label: str = Field(min_length=1, max_length=64)
    line_1: str = Field(min_length=1, max_length=200)
    line_2: str | None = Field(default=None, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    county: str = Field(min_length=1, max_length=64)
    eircode: str
    delivery_notes: str | None = Field(default=None, max_length=500)
    is_default: bool = False

    @field_validator("label", "line_1", "city", "county")
    @classmethod
    def _validate_required_strings(cls, value: str) -> str:
        return _strip_required_text(value)

    @field_validator("line_2", "delivery_notes")
    @classmethod
    def _normalize_optional_strings(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)

    @field_validator("eircode")
    @classmethod
    def _validate_eircode(cls, value: str) -> str:
        return normalize_and_validate_eircode(value)


class UpdateCustomerAddressRequest(BaseModel):
    """Partial update payload for an existing customer delivery address."""

    label: str | None = Field(default=None, min_length=1, max_length=64)
    line_1: str | None = Field(default=None, min_length=1, max_length=200)
    line_2: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, min_length=1, max_length=100)
    county: str | None = Field(default=None, min_length=1, max_length=64)
    eircode: str | None = None
    delivery_notes: str | None = Field(default=None, max_length=500)
    is_default: bool | None = None

    @field_validator("label", "line_1", "city", "county")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required_text(value)

    @field_validator("line_2", "delivery_notes")
    @classmethod
    def _normalize_optional_strings(cls, value: str | None) -> str | None:
        return _strip_optional_text(value)

    @field_validator("eircode")
    @classmethod
    def _validate_optional_eircode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_and_validate_eircode(value)

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> "UpdateCustomerAddressRequest":
        if not self.model_fields_set:
            raise ValueError("At least one address field must be provided")
        return self


class CustomerAddressResponse(BaseModel):
    """Serialized saved customer delivery address."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    label: str
    line_1: str
    line_2: str | None
    city: str
    county: str
    eircode: str
    delivery_notes: str | None
    is_default: bool
    created_at: datetime
