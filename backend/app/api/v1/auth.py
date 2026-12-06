from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request, status

from app.modules.auth.dependencies import (
    extract_client_ip,
    get_auth_service,
    get_auth_settings,
    get_current_user,
    get_login_rate_limiter,
    get_password_reset_confirm_rate_limiter,
    get_password_reset_rate_limiter,
    get_register_rate_limiter,
)
from app.modules.auth.rate_limiter import RateLimiter
from app.modules.auth.schemas import (
    AuthenticatedUserResponse,
    AuthTokenResponse,
    LoginRequest,
    LogoutRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    PasswordResetResponse,
    RefreshRequest,
    RegisterRequest,
)
from app.modules.auth.service import AuthService

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _extract_client_host(request: Request) -> str:
    settings = get_auth_settings(request)
    return extract_client_ip(request, trusted_proxy_ips=settings.trusted_proxy_ips)


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new customer account",
)
async def register(
    request: Request,
    payload: RegisterRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[RateLimiter, Depends(get_register_rate_limiter)],
) -> AuthTokenResponse:
    client_host = _extract_client_host(request)
    await rate_limiter.check_and_consume(
        [f"register:ip:{client_host}", f"register:email:{payload.email}"]
    )
    return await auth_service.register(payload)


@router.post(
    "/login",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate user and issue JWT access + refresh tokens",
)
async def login(
    request: Request,
    payload: LoginRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[RateLimiter, Depends(get_login_rate_limiter)],
) -> AuthTokenResponse:
    client_host = _extract_client_host(request)
    await rate_limiter.check_and_consume(
        [f"login:ip:{client_host}", f"login:email:{payload.email}"]
    )
    return await auth_service.login(payload)


@router.post(
    "/refresh",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate refresh token and issue a new JWT access token",
)
async def refresh(
    payload: RefreshRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthTokenResponse:
    return await auth_service.refresh(payload)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current refresh token family or all active user sessions",
)
async def logout(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    payload: Annotated[LogoutRequest | None, Body()] = None,
) -> None:
    await auth_service.logout(
        user_id=current_user.id,
        refresh_token=payload.refresh_token if payload is not None else None,
    )


@router.post(
    "/password-reset/request",
    response_model=PasswordResetResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a password reset email without exposing account existence",
)
async def request_password_reset(
    request: Request,
    payload: PasswordResetRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[RateLimiter, Depends(get_password_reset_rate_limiter)],
) -> PasswordResetResponse:
    client_host = _extract_client_host(request)
    await rate_limiter.check_and_consume(
        [f"pw_reset:ip:{client_host}", f"pw_reset:email:{payload.email}"]
    )
    return await auth_service.request_password_reset(payload)


@router.post(
    "/password-reset/confirm",
    response_model=PasswordResetResponse,
    status_code=status.HTTP_200_OK,
    summary="Confirm single-use password reset token and revoke all active sessions",
)
async def confirm_password_reset(
    request: Request,
    payload: PasswordResetConfirmRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
    rate_limiter: Annotated[RateLimiter, Depends(get_password_reset_confirm_rate_limiter)],
) -> PasswordResetResponse:
    client_host = _extract_client_host(request)
    await rate_limiter.check_and_consume([f"pw_reset_confirm:ip:{client_host}"])
    return await auth_service.confirm_password_reset(payload)


@router.get(
    "/me",
    response_model=AuthenticatedUserResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current authenticated user identity and role",
)
async def get_me(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
) -> AuthenticatedUserResponse:
    return current_user
