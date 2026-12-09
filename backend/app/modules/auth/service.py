from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import (
    PasswordHasher,
    UserRole,
    create_access_token,
    encrypt_outbox_secret,
    generate_opaque_token,
    hash_token_sha256,
)
from app.core.uow import UnitOfWork
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.auth.repository import AuthRepository, SqlAlchemyAuthRepository
from app.modules.auth.schemas import (
    AuthenticatedUserResponse,
    AuthTokenResponse,
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    PasswordResetResponse,
    RefreshRequest,
    RegisterRequest,
)
from app.modules.customers.models import CustomerProfileModel
from app.modules.customers.repository import (
    CustomerProfileRepository,
    SqlAlchemyCustomerProfileRepository,
)
from app.modules.notifications.models import (
    CustomerNotificationPreferenceModel,
    MarketingConsentHistoryModel,
    OutboxJobModel,
)
from app.modules.notifications.repository import OutboxRepository, SqlAlchemyOutboxRepository


def _utc_now() -> datetime:
    return datetime.now(UTC)


@lru_cache(maxsize=1)
def _get_default_dummy_hash() -> str:
    """Compute one process-wide Argon2id hash for constant-work unknown-email login checks."""
    return PasswordHasher().hash_password("timing-constant-dummy-secret")


def _to_user_response(user: UserModel) -> AuthenticatedUserResponse:
    return AuthenticatedUserResponse(
        id=user.id,
        email=user.email,
        role=UserRole(user.role),
        is_active=user.is_active,
        email_verified_at=user.email_verified_at,
        created_at=user.created_at,
    )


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
        outbox_repo_factory: Callable[[Any], OutboxRepository] = SqlAlchemyOutboxRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._settings = settings
        self._password_hasher = password_hasher or PasswordHasher()
        self._auth_repo_factory = auth_repo_factory
        self._customer_repo_factory = customer_repo_factory
        self._outbox_repo_factory = outbox_repo_factory
        self._clock = clock

    async def _issue_tokens_for_user(
        self,
        auth_repo: AuthRepository,
        user: UserModel,
        now: datetime,
        *,
        family_id: UUID | None = None,
    ) -> tuple[AuthTokenResponse, RefreshTokenModel]:
        raw_refresh_token = generate_opaque_token()
        refresh_record = RefreshTokenModel(
            id=uuid4(),
            user_id=user.id,
            token_hash=hash_token_sha256(raw_refresh_token),
            family_id=family_id or uuid4(),
            expires_at=now + timedelta(days=self._settings.refresh_token_expire_days),
            created_at=now,
        )
        await auth_repo.add_refresh_token(refresh_record)

        role = UserRole(user.role)
        access_token = create_access_token(
            subject=str(user.id),
            role=role,
            settings=self._settings,
            now=now,
        )
        response = AuthTokenResponse(
            access_token=access_token,
            refresh_token=raw_refresh_token,
            expires_in=self._settings.access_token_expire_minutes * 60,
            user=_to_user_response(user),
        )
        return response, refresh_record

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
            if isinstance(uow.session, AsyncSession):
                uow.session.add(
                    CustomerNotificationPreferenceModel(
                        id=uuid4(),
                        customer_id=profile.id,
                        transactional_email_enabled=True,
                        marketing_email_consent=bool(payload.marketing_opt_in),
                        marketing_consent_granted_at=now if payload.marketing_opt_in else None,
                        marketing_consent_withdrawn_at=None,
                        marketing_consent_source=(
                            "REGISTRATION" if payload.marketing_opt_in else None
                        ),
                        created_at=now,
                        updated_at=now,
                    )
                )
                if payload.marketing_opt_in:
                    uow.session.add(
                        MarketingConsentHistoryModel(
                            id=uuid4(),
                            customer_id=profile.id,
                            consent_granted=True,
                            source="REGISTRATION",
                            actor_user_id=user.id,
                            recorded_at=now,
                        )
                    )

            response, _ = await self._issue_tokens_for_user(auth_repo, user, now)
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
                self._password_hasher.verify_password(payload.password, _get_default_dummy_hash())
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

            response, _ = await self._issue_tokens_for_user(auth_repo, user, now)
            await uow.commit()
            return response

    async def refresh(self, payload: RefreshRequest) -> AuthTokenResponse:
        """Rotate a valid refresh token or revoke its entire token family on replay."""
        now = self._clock()
        token_hash = hash_token_sha256(payload.refresh_token)

        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            token = await auth_repo.get_refresh_token_by_hash(token_hash, for_update=True)

            if token is None:
                raise AuthenticationError(
                    "Invalid refresh token.",
                    code="INVALID_REFRESH_TOKEN",
                )

            if token.revoked_at is not None:
                await auth_repo.revoke_refresh_token_family(token.family_id, revoked_at=now)
                await uow.commit()
                raise AuthenticationError(
                    "Refresh token has been revoked.",
                    code="REFRESH_TOKEN_REVOKED",
                )

            if token.expires_at <= now:
                raise AuthenticationError(
                    "Refresh token has expired.",
                    code="REFRESH_TOKEN_EXPIRED",
                )

            user = await auth_repo.get_user_by_id(token.user_id)
            if user is None or not user.is_active:
                await auth_repo.revoke_refresh_token_family(token.family_id, revoked_at=now)
                await uow.commit()
                raise AuthenticationError(
                    "Account is inactive or disabled.",
                    code="INACTIVE_ACCOUNT",
                )

            response, replacement = await self._issue_tokens_for_user(
                auth_repo,
                user,
                now,
                family_id=token.family_id,
            )
            token.revoked_at = now
            token.replaced_by_id = replacement.id
            await uow.commit()
            return response

    async def logout(self, *, user_id: UUID, refresh_token: str | None = None) -> None:
        """Revoke the specified refresh token family or all active user refresh tokens."""
        now = self._clock()

        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            if refresh_token is not None:
                token_hash = hash_token_sha256(refresh_token)
                token = await auth_repo.get_refresh_token_by_hash(token_hash, for_update=True)
                if token is None or token.user_id != user_id:
                    raise AuthenticationError(
                        "Invalid refresh token.",
                        code="INVALID_REFRESH_TOKEN",
                    )
                if token.expires_at <= now:
                    raise AuthenticationError(
                        "Refresh token has expired.",
                        code="REFRESH_TOKEN_EXPIRED",
                    )
                await auth_repo.revoke_refresh_token_family(token.family_id, revoked_at=now)
            else:
                await auth_repo.revoke_all_user_refresh_tokens(user_id, revoked_at=now)
            await uow.commit()

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        """Load an active authenticated user from storage for JWT Bearer validation."""
        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            user = await auth_repo.get_user_by_id(user_id)
            if user is None:
                raise AuthenticationError("Invalid access token.")
            if not user.is_active:
                raise AuthenticationError(
                    "Account is inactive or disabled.",
                    code="INACTIVE_ACCOUNT",
                )
            return _to_user_response(user)

    async def request_password_reset(
        self,
        payload: PasswordResetRequest,
    ) -> PasswordResetResponse:
        """Issue a 30-min hashed reset token + outbox email job without enumerating accounts."""
        now = self._clock()
        generic_response = PasswordResetResponse(
            message=(
                "If an account exists for that email, password reset instructions have been sent."
            )
        )

        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            user = await auth_repo.get_user_by_email(payload.email)
            if user is None or not user.is_active:
                return generic_response

            raw_token = generate_opaque_token()
            expires_at = now + timedelta(minutes=self._settings.password_reset_token_expire_minutes)
            reset_record = PasswordResetTokenModel(
                id=uuid4(),
                user_id=user.id,
                token_hash=hash_token_sha256(raw_token),
                expires_at=expires_at,
                created_at=now,
            )
            await auth_repo.add_password_reset_token(reset_record)

            outbox_repo = self._outbox_repo_factory(uow.session)
            encrypted_token = encrypt_outbox_secret(
                raw_token,
                key=self._settings.outbox_encryption_key,
                associated_data=f"password_reset:{user.id}",
            )
            await outbox_repo.add_job(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="EMAIL_PASSWORD_RESET",
                    dedupe_key=f"pw_reset:{reset_record.id}",
                    payload={
                        "user_id": str(user.id),
                        "email": user.email,
                        "encrypted_reset_token": encrypted_token,
                        "expires_at": expires_at.isoformat(),
                    },
                    created_at=now,
                )
            )
            await uow.commit()
            return generic_response

    async def confirm_password_reset(
        self,
        payload: PasswordResetConfirmRequest,
    ) -> PasswordResetResponse:
        """Validate single-use reset token, update password, and revoke all refresh tokens."""
        now = self._clock()
        token_hash = hash_token_sha256(payload.token)

        async with self._uow_factory() as uow:
            auth_repo = self._auth_repo_factory(uow.session)
            reset_token = await auth_repo.get_password_reset_token_by_hash(
                token_hash,
                for_update=True,
            )
            if (
                reset_token is None
                or reset_token.used_at is not None
                or reset_token.expires_at <= now
            ):
                raise AuthenticationError(
                    "Invalid or expired password reset token.",
                    code="INVALID_RESET_TOKEN",
                )

            user = await auth_repo.get_user_by_id(reset_token.user_id)
            if user is None or not user.is_active:
                raise AuthenticationError(
                    "Invalid or expired password reset token.",
                    code="INVALID_RESET_TOKEN",
                )

            reset_token.used_at = now
            user.password_hash = self._password_hasher.hash_password(payload.new_password)
            user.updated_at = now
            await auth_repo.revoke_all_user_refresh_tokens(user.id, revoked_at=now)
            await uow.commit()
            return PasswordResetResponse(message="Password has been reset successfully.")
