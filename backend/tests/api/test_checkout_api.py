from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import ExternalServiceUnavailableError
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.checkout.dependencies import get_checkout_service
from app.modules.checkout.gateway import PaymentInitiationResult
from app.modules.checkout.service import CheckoutService
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.inventory.models import InventoryItemModel
from app.modules.payments.models import PaymentStatus
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.unit.test_checkout_service import (
    _MemoryCheckoutRepo,
    _MemoryState,
    _SnapshotUoW,
)


class _FakeAuthService:
    def __init__(self, users: dict[UUID, UserModel]) -> None:
        self._users = users

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=user.created_at,
        )


class _ToggleGateway:
    def __init__(self) -> None:
        self.fail_uncertain = False

    async def initiate_payment(
        self,
        *,
        order_id: UUID,
        order_number: str,
        amount_eur: Decimal,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
    ) -> PaymentInitiationResult:
        _ = (order_number, amount_eur, amount_cents, currency, idempotency_key)
        if self.fail_uncertain:
            raise ExternalServiceUnavailableError(
                "Payment gateway status is uncertain.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        return PaymentInitiationResult(
            payment_intent_id=f"pi_api_{order_id}",
            client_secret=f"pi_api_{order_id}_secret",
            payment_status=PaymentStatus.REQUIRES_PAYMENT,
        )


def _create_checkout_test_app(
    state: _MemoryState,
    users: dict[UUID, UserModel],
    gateway: _ToggleGateway,
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    service = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_checkout_service] = lambda: service
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_checkout_preview_confirm_idempotency_and_uncertainty_http_contract() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user = UserModel(
        id=uuid4(),
        email="buyer@grocerystore.ie",
        password_hash="h",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
    )
    users = {user.id: user}
    customer_id = uuid4()
    state.profiles[user.id] = CustomerProfileModel(
        id=customer_id,
        user_id=user.id,
        first_name="Liam",
        last_name="Byrne",
        phone="+353871230000",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
    )
    address_id = uuid4()
    state.addresses[address_id] = CustomerAddressModel(
        id=address_id,
        customer_id=customer_id,
        label="Home",
        line_1="10 Dame Street",
        city="Dublin",
        county="Dublin",
        eircode="D02 R234",
        is_default=True,
    )
    cat_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id, name="Drinks", slug="drinks", sort_order=1, is_active=True
    )
    std_tax = uuid4()
    state.tax_categories[std_tax] = TaxCategoryModel(
        id=std_tax, code="STANDARD_23", name="Standard 23%", rate=Decimal("0.2300"), is_active=True
    )
    state.store_settings = StoreSettingsModel(
        id=1,
        store_name="Dublin Grocer",
        min_order_eur=Decimal("10.00"),
        delivery_fee_eur=Decimal("4.99"),
        collection_fee_eur=Decimal("0.00"),
        delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
        tax_config_confirmed=True,
        allowed_eircode_prefixes=["D02"],
    )
    prod_id = uuid4()
    state.products[prod_id] = ProductModel(
        id=prod_id,
        category_id=cat_id,
        tax_category_id=std_tax,
        sku="API-DRK-1",
        name="Sparkling Berry",
        slug="sparkling-berry",
        unit_price_incl_vat=Decimal("12.30"),
        deposit_amount_eur=Decimal("0.25"),
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="6-pack",
        is_active=True,
    )
    state.inventory[prod_id] = InventoryItemModel(
        product_id=prod_id,
        on_hand_qty=Decimal("5.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("1.000"),
    )
    cart_id = uuid4()
    state.carts[customer_id] = CartModel(id=cart_id, customer_id=customer_id, updated_at=now)
    state.cart_items[(cart_id, prod_id)] = CartItemModel(
        id=uuid4(),
        cart_id=cart_id,
        product_id=prod_id,
        quantity=Decimal("1.000"),
        substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
    )
    slot_id = uuid4()
    state.slots[slot_id] = FulfilmentSlotModel(
        id=slot_id,
        slot_type=FulfilmentType.DELIVERY.value,
        slot_date=now.date(),
        starts_at=now + timedelta(hours=5),
        ends_at=now + timedelta(hours=7),
        cutoff_at=now + timedelta(hours=3),
        max_orders=2,
        reserved_count=0,
        is_blocked=False,
    )

    gateway = _ToggleGateway()
    app, settings = _create_checkout_test_app(state, users, gateway)
    token = create_access_token(subject=str(user.id), role=UserRole.CUSTOMER, settings=settings)
    headers = {"Authorization": f"Bearer {token}"}

    payload = {
        "fulfilment_type": "DELIVERY",
        "slot_id": str(slot_id),
        "address_id": str(address_id),
    }

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        assert (await client.post("/api/v1/checkout/preview", json=payload)).status_code == 401

        preview_resp = await client.post("/api/v1/checkout/preview", json=payload, headers=headers)
        assert preview_resp.status_code == 200
        assert preview_resp.json()["total_amount"] == "17.54"

        missing_key = await client.post("/api/v1/checkout/confirm", json=payload, headers=headers)
        assert missing_key.status_code == 422
        assert missing_key.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

        # Simulate uncertain Phase B outcome -> 503 PAYMENT_STATUS_UNCERTAIN preserves holds
        gateway.fail_uncertain = True
        uncertain_resp = await client.post(
            "/api/v1/checkout/confirm",
            json=payload,
            headers={**headers, "Idempotency-Key": "api-idem-1"},
        )
        assert uncertain_resp.status_code == 503
        assert uncertain_resp.json()["error"]["code"] == "PAYMENT_STATUS_UNCERTAIN"
        assert state.slots[slot_id].reserved_count == 1
        assert state.inventory[prod_id].reserved_qty == Decimal("1.000")

        # Retry same Idempotency-Key once gateway recovers -> 201 Created and completes idempotency
        gateway.fail_uncertain = False
        ok_resp = await client.post(
            "/api/v1/checkout/confirm",
            json=payload,
            headers={**headers, "Idempotency-Key": "api-idem-1"},
        )
        assert ok_resp.status_code == 201
        ok_json = ok_resp.json()
        assert ok_json["status"] == "PENDING_PAYMENT"
        assert ok_json["total_amount"] == "17.54"

        # Replay completed Idempotency-Key returns identical response
        replay_resp = await client.post(
            "/api/v1/checkout/confirm",
            json=payload,
            headers={**headers, "Idempotency-Key": "api-idem-1"},
        )
        assert replay_resp.status_code == 201
        assert replay_resp.json() == ok_json

        # Conflict on changed payload
        conflict_resp = await client.post(
            "/api/v1/checkout/confirm",
            json={**payload, "customer_notes": "Leave at gate"},
            headers={**headers, "Idempotency-Key": "api-idem-1"},
        )
        assert conflict_resp.status_code == 422
        assert conflict_resp.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"
