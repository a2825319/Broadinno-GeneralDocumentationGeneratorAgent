import string
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.features.membership.schemas.common import ReportCounts


class RegistrationEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(
        max_length=254,
        pattern=(
            r"^[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
            r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$"
        ),
    )

    @field_validator("email", mode="before")
    @classmethod
    def trim_field(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        if value.index("@") > 64:
            raise ValueError("email local part is too long")
        return value.lower()


class RegisterCommand(RegistrationEmail):
    turnstileToken: str = Field(min_length=1, max_length=2048, repr=False)
    displayName: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=16, pattern=r"^[!-~]+$", repr=False)

    @field_validator("displayName", mode="before")
    @classmethod
    def trim_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        for group in (string.ascii_letters, string.digits, string.punctuation):
            if not any(char in group for char in value):
                raise ValueError("password must contain letters, digits and symbols")
        return value


class RegisterResponse(BaseModel):
    verificationSent: bool
    username: str


class LoginCommand(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    turnstileToken: str = Field(min_length=1, max_length=2048, repr=False)
    login: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    rememberMe: bool = False

    @field_validator("login")
    @classmethod
    def normalize_login(cls, value: str) -> str:
        return value.strip().lower()


class RefreshTokenCommand(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    refreshToken: str = Field(min_length=20)


class LogoutCommand(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    refreshToken: str | None = None


class ForgotPasswordCommand(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: str = Field(min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class ResetPasswordCommand(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    token: str = Field(min_length=20)
    newPassword: str = Field(min_length=8, max_length=128)


class EmailVerificationCommand(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    token: str = Field(pattern=r"^[A-Za-z0-9_-]{64}$", repr=False)


class AuthUserResponse(BaseModel):
    id: str
    username: str
    email: str
    displayName: str
    status: str
    emailVerifiedAt: str | None
    mustChangePassword: bool


class DailyProfileUsage(ReportCounts):
    day: str


class MemberProfileResponse(BaseModel):
    id: str
    username: str
    email: str
    displayName: str
    status: str
    emailVerifiedAt: str | None
    emailVerificationRequired: bool
    createdAt: str
    lastLoginAt: str | None
    plan: Literal["FREE", "PAID"]
    upgradeRequestedAt: str | None
    limits: ReportCounts
    remaining: ReportCounts
    resetsAt: str
    history: list[DailyProfileUsage]


class AuthTokenResponse(BaseModel):
    accessToken: str
    refreshToken: str
    tokenType: str
    expiresIn: int
    refreshExpiresAt: str
    sessionId: str
    user: AuthUserResponse


class ForgotPasswordResponse(BaseModel):
    accepted: bool
    resetToken: str | None = None


class EmailVerificationResponse(BaseModel):
    accepted: bool


class SessionResponse(BaseModel):
    id: str
    userId: str
    rememberMe: bool
    ipAddress: str
    userAgent: str
    startedAt: str
    lastSeenAt: str
    expiresAt: str
    revokedAt: str | None
