from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import (
    PasswordHasher,
    UserRole,
    create_access_token,
    generate_opaque_token,
    hash_token_sha256,
)
from app.core.uow import UnitOfWork
from app.modules.auth.models import RefreshTokenModel, UserModel
from app.modules.auth.repository import AuthRepository, SqlAlchemyAuthRepository
from app.modules.auth.schemas import (
    AuthenticatedUserResponse,
    AuthTokenResponse,
    LoginRequest,
    RegisterRequest,
)
from app.modules.customers.models import CustomerProfileModel
from app.modules.customers.repository import (
    CustomerProfileRepository,
    SqlAlchemyCustomerProfileRepository,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class AuthService:
    """Domain service owning authentication workflows and UnitOfWork transaction boundaries."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        settings: Settings,
        password_hasher: PasswordHasher | None = None,
        auth_repo_factory: Callable[[Any], AuthRepository] = SqlAlchemyAuthRepository,
        customer_repo_factory: Callable[
            [Any], CustomerProfileRepository
        ] = SqlAlchemyCustomerProfileRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._settings = settings
        self._password_hasher = password_hasher or PasswordHasher()
        self._auth_repo_factory = auth_repo_factory
        self._customer_repo_factory = customer_repo_factory
        self._clock = clock
        self._dummy_hash = self._password_hasher.hash_password("timing-constant-dummy-secret")

    async def _issue_tokens_for_user(
        self,
        auth_repo: AuthRepository,
        user: UserModel,
        now: datetime,
    ) -> AuthTokenResponse:
        raw_refresh_token = generate_opaque_token()
        refresh_record = RefreshTokenModel(
            id=uuid4(),
            user_id=user.id,
            token_hash=hash_token_sha256(raw_refresh_token),
            family_id=uuid4(),
            expires_at=now + timedelta(days=self._settings.refresh_token_expire_days),
        )
        await auth_repo.add_refresh_token(refresh_record)

        role = UserRole(user.role)
        access_token = create_access_token(
            subject=str(user.id),
            role=role,
            settings=self._settings,
            now=now,
        )
        return AuthTokenResponse(
            access_token=access_token,
            refresh_token=raw_refresh_token,
            expires_in=self._settings.access_token_expire_minutes * 60,
            user=AuthenticatedUserResponse(
                id=user.id,
                email=user.email,
                role=role,
                is_active=user.is_active,
                email_verified_at=user.email_verified_at,
                created_at=user.created_at,
            ),
        )

    async def register(self, payload: RegisterRequest) -> AuthTokenResponse:
        """Register a customer account, create its profile, and issue session tokens atomically."""
        now = self._clock()
        password_hash = self._password_hasher.hash_password(payload.password)

        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            customer_repo = self._customer_repo_factory(uow.session)

            existing = await auth_repo.get_user_by_email(payload.email)
            if existing is not None:
                raise ConflictError(
                    "An account with this email already exists.",
                    code="EMAIL_ALREADY_REGISTERED",
                )

            user = UserModel(
                id=uuid4(),
                email=payload.email,
                password_hash=password_hash,
                role=UserRole.CUSTOMER.value,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            try:
                await auth_repo.add_user(user)
            except IntegrityError as exc:
                await uow.rollback()
                raise ConflictError(
                    "An account with this email already exists.",
                    code="EMAIL_ALREADY_REGISTERED",
                ) from exc

            profile = CustomerProfileModel(
                id=uuid4(),
                user_id=user.id,
                first_name=payload.first_name,
                last_name=payload.last_name,
                phone=payload.phone,
                default_substitution_pref=payload.default_substitution_pref.value,
                marketing_opt_in=payload.marketing_opt_in,
                created_at=now,
                updated_at=now,
            )
            await customer_repo.add_profile(profile)

            response = await self._issue_tokens_for_user(auth_repo, user, now)
            await uow.commit()
            return response

    async def login(self, payload: LoginRequest) -> AuthTokenResponse:
        """Verify credentials, enforce active account state, and issue session tokens."""
        now = self._clock()

        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            user = await auth_repo.get_user_by_email(payload.email)

            if user is None:
                # Execute dummy Argon2 verification to minimize email-enumeration timing signals.
                self._password_hasher.verify_password(payload.password, self._dummy_hash)
                raise AuthenticationError(
                    "Invalid email or password.",
                    code="INVALID_CREDENTIALS",
                )

            if not self._password_hasher.verify_password(payload.password, user.password_hash):
                raise AuthenticationError(
                    "Invalid email or password.",
                    code="INVALID_CREDENTIALS",
                )

            if not user.is_active:
                raise AuthenticationError(
                    "Account is inactive or disabled.",
                    code="INACTIVE_ACCOUNT",
                )

            if self._password_hasher.needs_rehash(user.password_hash):
                user.password_hash = self._password_hasher.hash_password(payload.password)
                user.updated_at = now

            response = await self._issue_tokens_for_user(auth_repo, user, now)
            await uow.commit()
            return response
