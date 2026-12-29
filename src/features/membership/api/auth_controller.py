"""會員註冊、信箱驗證、登入與工作階段。測試用的密碼重設 API 另行啟用。"""

import os

from fastapi import APIRouter, Depends, Header, Request, Response

from src.features.membership.api.base import create_membership_router
from src.features.membership.core.auth_middleware import extract_bearer_token, require_authenticated_user
from src.features.membership.core.responses import ok
from src.features.membership.schemas.auth import (
    AuthTokenResponse,
    AuthUserResponse,
    EmailVerificationCommand,
    EmailVerificationResponse,
    ForgotPasswordCommand,
    ForgotPasswordResponse,
    LoginCommand,
    LogoutCommand,
    MemberProfileResponse,
    RefreshTokenCommand,
    RegisterCommand,
    RegistrationEmail,
    RegisterResponse,
    ResetPasswordCommand,
    SessionResponse,
)
from src.features.membership.schemas.common import StandardResponse
from src.features.membership.services.auth_service import AuthService
from src.features.membership.services import turnstile
from src.features.membership.services.report_usage_service import member_profile
from src.shared.request_timing import measure_request_stage


membership_auth_router = create_membership_router(
    prefix="/api/membership/auth",
    tags=["membership-auth"],
)
self_service_router = APIRouter()


def auth_service() -> AuthService:
    return AuthService()


def request_ip(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip()
    return request.client.host if request.client else ""


def request_user_agent(request: Request) -> str:
    return request.headers.get("user-agent", "")


@membership_auth_router.get("/turnstile", response_model=StandardResponse[dict[str, str]])
def turnstile_config(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return ok({"siteKey": turnstile.settings(request).site_key})


@membership_auth_router.post(
    "/register",
    response_model=StandardResponse[RegisterResponse],
    status_code=201,
)
def register(payload: RegisterCommand, request: Request):
    turnstile.verify_turnstile(request, payload.turnstileToken, "register")
    return ok(auth_service().register(
        email=payload.email,
        display_name=payload.displayName,
        password=payload.password,
        ip_address=request_ip(request),
        user_agent=request_user_agent(request),
    ))


@membership_auth_router.post(
    "/login",
    response_model=StandardResponse[AuthTokenResponse],
)
def login(payload: LoginCommand, request: Request):
    turnstile.verify_turnstile(request, payload.turnstileToken, "login")
    return ok(
        auth_service().login(
            login=payload.login,
            password=payload.password,
            remember_me=payload.rememberMe,
            ip_address=request_ip(request),
            user_agent=request_user_agent(request),
        )
    )


@membership_auth_router.post(
    "/refresh",
    response_model=StandardResponse[AuthTokenResponse],
)
async def refresh_token(payload: RefreshTokenCommand):
    return ok(auth_service().refresh(refresh_token=payload.refreshToken))


@membership_auth_router.post(
    "/logout",
    response_model=StandardResponse[dict[str, bool]],
)
async def logout(payload: LogoutCommand, authorization: str | None = Header(default=None)):
    access_token = None
    if authorization:
        access_token = extract_bearer_token(authorization)
    return ok(auth_service().logout(refresh_token=payload.refreshToken, access_token=access_token))


@membership_auth_router.get(
    "/me",
    response_model=StandardResponse[AuthUserResponse],
)
async def me(authorization: str | None = Header(default=None)):
    with measure_request_stage("membership_authentication"):
        return ok(auth_service().me(extract_bearer_token(authorization)))


@membership_auth_router.get("/profile", response_model=StandardResponse[MemberProfileResponse])
def get_my_profile(response: Response, user: dict = Depends(require_authenticated_user)):
    response.headers["Cache-Control"] = "private, no-store"
    return ok(member_profile(user))


@membership_auth_router.get(
    "/sessions",
    response_model=StandardResponse[list[SessionResponse]],
)
async def list_sessions(authorization: str | None = Header(default=None)):
    return ok(auth_service().list_sessions(extract_bearer_token(authorization)))


@self_service_router.post(
    "/forgot-password",
    response_model=StandardResponse[ForgotPasswordResponse],
)
async def forgot_password(payload: ForgotPasswordCommand, request: Request):
    return ok(
        auth_service().forgot_password(
            email=payload.email,
            ip_address=request_ip(request),
            user_agent=request_user_agent(request),
        )
    )


@self_service_router.post(
    "/reset-password",
    response_model=StandardResponse[dict[str, bool]],
)
async def reset_password(payload: ResetPasswordCommand, request: Request):
    return ok(auth_service().reset_password(
        token=payload.token,
        new_password=payload.newPassword,
        ip_address=request_ip(request),
        user_agent=request_user_agent(request),
    ))


@membership_auth_router.post(
    "/email-verification/request",
    response_model=StandardResponse[EmailVerificationResponse],
)
def request_email_verification(payload: RegistrationEmail, request: Request):
    return ok(auth_service().request_email_verification(
        email=payload.email, ip_address=request_ip(request),
    ))


@membership_auth_router.post(
    "/email-verification/verify",
    response_model=StandardResponse[dict[str, bool]],
)
async def verify_email(payload: EmailVerificationCommand, request: Request):
    return ok(auth_service().verify_email(
        token=payload.token,
        ip_address=request_ip(request),
        user_agent=request_user_agent(request),
    ))


if os.getenv("MEMBERSHIP_SELF_SERVICE_ENABLED", "FALSE").strip().upper() == "TRUE":
    membership_auth_router.include_router(self_service_router)
