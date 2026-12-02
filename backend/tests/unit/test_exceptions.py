import inspect

import pytest
from app.core import exceptions
from app.core.exceptions import (
    DomainException,
    InsufficientStockError,
    InvalidOrderStateTransitionError,
    SlotFullError,
    TaxConfigurationUnconfirmedError,
)


@pytest.mark.unit
def test_exceptions_module_does_not_import_fastapi_or_starlette() -> None:
    source = inspect.getsource(exceptions)
    assert "fastapi" not in source.lower()
    assert "starlette" not in source.lower()


@pytest.mark.unit
def test_domain_exceptions_carry_structured_code_message_and_details() -> None:
    exc = InsufficientStockError(
        message="Only 2 units remain.",
        details=[{"product_id": "prod-1", "available_qty": "2.000"}],
    )

    assert isinstance(exc, DomainException)
    assert exc.code == "INSUFFICIENT_STOCK"
    assert exc.message == "Only 2 units remain."
    assert exc.details == [{"product_id": "prod-1", "available_qty": "2.000"}]

    assert SlotFullError().code == "SLOT_FULL"
    assert InvalidOrderStateTransitionError().code == "INVALID_ORDER_STATE_TRANSITION"
    assert TaxConfigurationUnconfirmedError().code == "TAX_CONFIGURATION_UNCONFIRMED"
