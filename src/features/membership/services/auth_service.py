import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from src.features.membership.core.exceptions import ConflictError, MembershipError, ForbiddenError, ResourceNotFoundError, UnauthorizedError, ValidationFailureError
from src.features.membership.core.jwt import decode_jwt, encode_jwt
from src.features.membership.core.password import PASSWORD_ALGORITHM, hash_password, verify_password
from src.features.membership.core.tokens import generate_opaque_token, hash_token
from src.features.membership.core.time import utc_now_iso
from src.features.membership.repositories.auth_repository import AuthRepository
from src.features.membership.seeds.default_seed_data import REGISTERED_USER_ROLE_ID
from src.features.membership.services.audit_service import AuditService
from src.features.membership.services.registration_email import send_registration_email
from src.features.membership.services.user_service import UserManagementService


ACCESS_TOKEN_TTL_SECONDS = int(os.getenv("MEMBERSHIP_ACCESS_TOKEN_TTL_SECONDS", "900"))
REFRESH_TOKEN_TTL_SECONDS = int(os.getenv("MEMBERSHIP_REFRESH_TOKEN_TTL_SECONDS", "86400"))
REMEMBER_ME_REFRESH_TOKEN_TTL_SECONDS = int(
    os.getenv("MEMBERSHIP_REMEMBER_ME_REFRESH_TOKEN_TTL_SECONDS", str(30 * 86400))
)
PASSWORD_RESET_TTL_SECONDS = int(os.getenv("MEMBERSHIP_PASSWORD_RESET_TTL_SECONDS", "1800"))
EMAIL_VERIFICATION_TTL_SECONDS = int(os.getenv("MEMBERSHIP_EMAIL_VERIFICATION_TTL_SECONDS", "86400"))
MAX_FAILED_LOGIN_COUNT = int(os.getenv("MEMBERSHIP_MAX_FAILED_LOGIN_COUNT", "5"))
LOCK_MINUTES = int(os.getenv("MEMBERSHIP_LOGIN_LOCK_MINUTES", "15"))


class AuthService:
    def __init__(self, repository: AuthRepository | None = None):
        self.repository = repository or AuthRepository()
        self.audit = AuditService()

    def register(
        self, *, email: str, display_name: str, password: str,
        ip_address: str, user_agent: str,
    ) -> dict[str, Any]:
        if os.getenv("MEMBERSHIP_REGISTRATION_ENABLED", "TRUE").strip().upper() != "TRUE":
            raise ForbiddenError("目前未開放註冊。")
        try:
            user = UserManagementService().create_user({
                "username": email,
                "email": email,
                "displayName": display_name,
                "password": password,
                "mustChangePassword": False,
                "roleIds": [REGISTERED_USER_ROLE_ID],
            }, require_email_verification=True)
        except ConflictError as exc:
            raise ConflictError("此電子信箱已被使用，請登入或申請補寄驗證信。") from exc
        except ValidationFailureError as exc:
            # The server selects the role. Never fall back to DEFAULT_USER.
            raise ForbiddenError("目前未開放註冊，請聯絡管理員。") from exc
        self.audit.record(
            actor_user_id=user["id"],
            action="auth.register",
            resource_type="membership_user",
            resource_id=user["id"],
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"module": "登入與帳號", "actionLabel": "會員註冊", "roleId": REGISTERED_USER_ROLE_ID},
        )
        sent = self._send_verification(user["id"], user["email"], ip_address)
        return {"username": user["username"], "verificationSent": sent == "SENT"}

    def login(
        self,
        *,
        login: str,
        password: str,
        remember_me: bool,
        ip_address: str,
        user_agent: str,
    ) -> dict[str, Any]:
        user = self.repository.find_user_by_login(login)
        if user is None:
            self.audit.record(
                actor_user_id=None,
                action="auth.login.failed",
                resource_type="membership_user",
                resource_id=login.strip(),
                outcome="FAILURE",
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"module": "登入與帳號", "actionLabel": "登入失敗", "reason": "ACCOUNT_NOT_FOUND"},
            )
            raise UnauthorizedError("Invalid username/email or password.")
        try:
            self._assert_active(user)
        except Exception as exc:
            self.audit.record(
                actor_user_id=user["id"],
                action="auth.login.failed",
                resource_type="membership_user",
                resource_id=user["id"],
                outcome="FAILURE",
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"module": "登入與帳號", "actionLabel": "登入失敗", "reason": type(exc).__name__},
            )
            raise

        if not verify_password(password, user["password_hash"]):
            failed_count = int(user.get("failed_login_count") or 0) + 1
            locked_until = None
            if failed_count >= MAX_FAILED_LOGIN_COUNT:
                locked_until = self._future_iso(minutes=LOCK_MINUTES)
            self.repository.record_failed_login(
                user_id=user["id"],
                failed_count=failed_count,
                locked_until=locked_until,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            raise UnauthorizedError("Invalid username/email or password.")

        self._assert_verified(user)
        refresh_token = generate_opaque_token()
        refresh_ttl = (
            REMEMBER_ME_REFRESH_TOKEN_TTL_SECONDS if remember_me else REFRESH_TOKEN_TTL_SECONDS
        )
        refresh_expires_at = self._future_iso(seconds=refresh_ttl)
        session = self.repository.create_session_and_refresh_token(
            user_id=user["id"],
            refresh_token_hash=hash_token(refresh_token),
            expires_at=refresh_expires_at,
            remember_me=remember_me,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.repository.record_successful_login(
            user_id=user["id"],
            ip_address=ip_address,
            user_agent=user_agent,
        )
        fresh_user = self.repository.get_user_by_id(user["id"]) or user
        return self._build_token_response(
            user=fresh_user,
            refresh_token=refresh_token,
            session_id=session["sessionId"],
            refresh_expires_at=refresh_expires_at,
        )

    def refresh(self, *, refresh_token: str) -> dict[str, Any]:
        token_row = self.repository.get_refresh_token(hash_token(refresh_token))
        if token_row is None:
            raise UnauthorizedError("Invalid refresh token.")
        if self._is_past(token_row["expires_at"]):
            self.repository.revoke_session(refresh_token_hash=hash_token(refresh_token))
            raise UnauthorizedError("Refresh token expired.")
        user = self.repository.get_user_by_id(token_row["user_id"])
        if user is None:
            raise UnauthorizedError("User not found.")
        self._assert_user_can_login(user)
        if token_row.get("session_id"):
            self.repository.touch_session(token_row["session_id"])
        return self._build_token_response(
            user=user,
            refresh_token=refresh_token,
            session_id=token_row.get("session_id") or "",
            refresh_expires_at=token_row["expires_at"],
        )

    def logout(self, *, refresh_token: str | None, access_token: str | None) -> dict[str, bool]:
        revoked = False
        if refresh_token:
            revoked = self.repository.revoke_session(refresh_token_hash=hash_token(refresh_token))
        elif access_token:
            payload = decode_jwt(access_token)
            session_id = str(payload.get("sid") or "")
            if session_id:
                revoked = self.repository.revoke_session(session_id=session_id)
        return {"loggedOut": True, "revoked": revoked}

    def me(self, access_token: str) -> dict[str, Any]:
        return self._auth_user(self.authenticate_access_token(access_token))

    def forgot_password(
        self,
        *,
        email: str,
        ip_address: str,
        user_agent: str,
    ) -> dict[str, Any]:
        # TEMPORARY: 前端以紅字標示尚未完成，這是目前的權宜處理；完成寄信服務後應移除前後端標示。
        # NOTE: 目前尚未串接實際寄信服務。這裡只建立 reset token、寫入通知 outbox，
        # 並把 token 回傳給前端供開發測試；正式產品應改由 mail worker 寄出重設連結。
        user = self.repository.find_user_by_login(email)
        if user is None:
            self.audit.record(
                actor_user_id=None,
                action="auth.password.forgot",
                resource_type="membership_user",
                resource_id=email.strip().lower(),
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"module": "登入與帳號", "actionLabel": "忘記密碼", "accountFound": False},
            )
            return {"accepted": True, "resetToken": None}
        token = generate_opaque_token()
        self.repository.create_password_reset_token(
            user_id=user["id"],
            token_hash=hash_token(token),
            expires_at=self._future_iso(seconds=PASSWORD_RESET_TTL_SECONDS),
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.audit.record(
            actor_user_id=None,
            action="auth.password.forgot",
            resource_type="membership_user",
            resource_id=user["id"],
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"module": "登入與帳號", "actionLabel": "忘記密碼", "accountFound": True},
        )
        return {"accepted": True, "resetToken": token}

    def reset_password(self, *, token: str, new_password: str, ip_address: str = "", user_agent: str = "") -> dict[str, bool]:
        token_row = self.repository.get_password_reset_token(hash_token(token))
        if token_row is None:
            self.audit.record(
                actor_user_id=None,
                action="auth.password.reset",
                resource_type="membership_user",
                outcome="FAILURE",
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"module": "登入與帳號", "actionLabel": "重設密碼", "reason": "INVALID_TOKEN"},
            )
            raise ValidationFailureError("Invalid password reset token.")
        if self._is_past(token_row["expires_at"]):
            self.audit.record(
                actor_user_id=None,
                action="auth.password.reset",
                resource_type="membership_user",
                resource_id=token_row["user_id"],
                outcome="FAILURE",
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"module": "登入與帳號", "actionLabel": "重設密碼", "reason": "EXPIRED_TOKEN"},
            )
            raise ValidationFailureError("Password reset token expired.")
        self.repository.update_password(
            user_id=token_row["user_id"],
            password_hash=hash_password(new_password),
            password_algorithm=PASSWORD_ALGORITHM,
        )
        self.repository.mark_password_reset_used(token_row["id"])
        self.audit.record(
            actor_user_id=None,
            action="auth.password.reset",
            resource_type="membership_user",
            resource_id=token_row["user_id"],
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"module": "登入與帳號", "actionLabel": "重設密碼"},
        )
        return {"reset": True}

    def _send_verification(self, user_id: str, email: str, ip_address: str) -> str:
        token = generate_opaque_token()
        digest = hash_token(token)
        now = datetime.now(timezone.utc)
        if not self.repository.reserve_verification_email(
            user_id=user_id, email=email, token_hash=digest, ip_address=ip_address,
            now=now.isoformat(), expires_at=(now + timedelta(seconds=EMAIL_VERIFICATION_TTL_SECONDS)).isoformat(),
            cooldown=(now - timedelta(seconds=60)).isoformat(), window=(now - timedelta(hours=1)).isoformat(),
        ):
            return "LIMITED"
        message_id = send_registration_email(email=email, token=token, ttl_seconds=EMAIL_VERIFICATION_TTL_SECONDS)
        self.repository.record_verification_delivery(digest, message_id)
        return "SENT" if message_id else "FAILED"

    def request_email_verification(self, *, email: str, ip_address: str) -> dict[str, bool]:
        user = self.repository.find_user_by_login(email)
        if user and user["email"] == email and user["email_verification_required"] and not user["email_verified_at"]:
            self._send_verification(user["id"], email, ip_address)
        # Give the same response for unknown, inactive, verified or throttled addresses.
        return {"accepted": True}

    def resend_for_user(self, user_id: str, actor_id: str, ip_address: str) -> dict[str, bool]:
        user = self.repository.get_user_by_id(user_id)
        if not user:
            raise ResourceNotFoundError("找不到會員。")
        if not user["email_verification_required"] or user["email_verified_at"] or user["status"] != "ACTIVE":
            raise ConflictError("僅能補寄給啟用中且尚待驗證的會員。")
        result = self._send_verification(user_id, user["email"], ip_address)
        self.audit.record(
            actor_user_id=actor_id, action="auth.email_verification.resend",
            resource_type="membership_user", resource_id=user_id, ip_address=ip_address,
            outcome="SUCCESS" if result == "SENT" else "FAILURE",
            metadata={"module": "登入與帳號", "actionLabel": "補寄驗證信", "result": result},
        )
        if result == "LIMITED":
            raise MembershipError("請間隔 60 秒再補寄，每小時最多 5 封。", "RESEND_LIMITED", 429)
        if result == "FAILED":
            raise MembershipError("寄送未成功，請檢查 Cloudflare 寄信設定後再試。", "EMAIL_SEND_FAILED", 502)
        return {"accepted": True}

    def verify_email(self, *, token: str, ip_address: str = "", user_agent: str = "") -> dict[str, bool]:
        user_id = self.repository.consume_verification_email(hash_token(token))
        if not user_id:
            self.audit.record(
                actor_user_id=None, action="auth.email_verification.verify",
                resource_type="membership_user", outcome="FAILURE",
                ip_address=ip_address, user_agent=user_agent,
                metadata={"module": "登入與帳號", "actionLabel": "信箱驗證", "phase": "VERIFY", "reason": "INVALID_TOKEN"},
            )
            raise ValidationFailureError("驗證連結無效、已使用或已過期。請使用最新的驗證信，或申請補寄。")
        self.audit.record(
            actor_user_id=None, action="auth.email_verification.verify",
            resource_type="membership_user", resource_id=user_id,
            ip_address=ip_address, user_agent=user_agent,
            metadata={"module": "登入與帳號", "actionLabel": "信箱驗證"},
        )
        return {"verified": True}

    def list_sessions(self, access_token: str) -> list[dict[str, Any]]:
        payload = self._decode_and_validate_session(access_token)
        user_id = str(payload.get("sub") or "")
        sessions = self.repository.list_sessions(user_id)
        return [
            {
                "id": row["id"],
                "userId": row["user_id"],
                "rememberMe": bool(row["remember_me"]),
                "ipAddress": row["ip_address"],
                "userAgent": row["user_agent"],
                "startedAt": row["started_at"],
                "lastSeenAt": row["last_seen_at"],
                "expiresAt": row["expires_at"],
                "revokedAt": row["revoked_at"],
            }
            for row in sessions
        ]

    def authenticate_access_token(self, access_token: str) -> dict[str, Any]:
        payload = self._decode_and_validate_session(access_token)
        user = self.repository.get_user_by_id(str(payload.get("sub") or ""))
        if user is None:
            raise UnauthorizedError("User not found.")
        self._assert_user_can_login(user)
        return user

    def _decode_and_validate_session(self, access_token: str) -> dict[str, Any]:
        payload = decode_jwt(access_token)
        session_id = str(payload.get("sid") or "")
        if not session_id:
            raise UnauthorizedError("Access token session is missing.")
        session = self.repository.get_active_session(session_id)
        if session is None:
            raise UnauthorizedError("Session is no longer active.")
        if self._is_past(session["expires_at"]):
            self.repository.revoke_session(session_id=session_id)
            raise UnauthorizedError("Session expired.")
        self.repository.touch_session(session_id)
        return payload

    def _build_token_response(
        self,
        *,
        user: dict[str, Any],
        refresh_token: str,
        session_id: str,
        refresh_expires_at: str,
    ) -> dict[str, Any]:
        now = int(time.time())
        access_token = encode_jwt(
            {
                "iss": "aitc-membership",
                "sub": user["id"],
                "username": user["username"],
                "sid": session_id,
                "iat": now,
                "exp": now + ACCESS_TOKEN_TTL_SECONDS,
            }
        )
        return {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "tokenType": "Bearer",
            "expiresIn": ACCESS_TOKEN_TTL_SECONDS,
            "refreshExpiresAt": refresh_expires_at,
            "sessionId": session_id,
            "user": self._auth_user(user),
        }

    def _auth_user(self, user: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "displayName": user["display_name"],
            "status": user["status"],
            "emailVerifiedAt": user.get("email_verified_at"),
            "mustChangePassword": bool(user.get("must_change_password") or 0),
        }

    def _assert_user_can_login(self, user: dict[str, Any]) -> None:
        self._assert_active(user)
        self._assert_verified(user)

    def _assert_verified(self, user: dict[str, Any]) -> None:
        if user.get("email_verification_required") and not user.get("email_verified_at"):
            raise MembershipError("請先點選註冊信中的連結，完成信箱驗證後再登入。", "EMAIL_VERIFICATION_REQUIRED", 403)

    def _assert_active(self, user: dict[str, Any]) -> None:
        if user.get("status") != "ACTIVE":
            raise ForbiddenError("User account is inactive.")
        locked_until = user.get("locked_until")
        if locked_until and not self._is_past(locked_until):
            raise ForbiddenError("User account is locked.", {"lockedUntil": locked_until})

    def _future_iso(self, *, seconds: int = 0, minutes: int = 0) -> str:
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds, minutes=minutes)).isoformat()

    def _is_past(self, value: str) -> bool:
        try:
            return datetime.fromisoformat(value) <= datetime.now(timezone.utc)
        except Exception:
            return True
