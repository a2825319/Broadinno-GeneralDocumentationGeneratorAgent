"""Send verification mail via the container's Worker binding or local Cloudflare REST."""

import json
import logging
import os
import re
from html import escape
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from src.features.membership.schemas.auth import RegistrationEmail

logger = logging.getLogger(__name__)
SENDER = "noreply@notify.broadinno.com.tw"


def _verification_link(token: str) -> str:
    origin = os.getenv("MEMBERSHIP_PUBLIC_ORIGIN", "http://localhost:3000").strip().rstrip("/")
    url = urlsplit(origin)
    if (
        not url.hostname or url.username is not None or url.password is not None
        or url.path or url.query or url.fragment or url.port == 0
        or not re.fullmatch(r"https?://(?:[a-zA-Z0-9.-]+|\[::1\])(?::\d+)?", origin)
        or (url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError("Invalid MEMBERSHIP_PUBLIC_ORIGIN")
    return f"{origin}/verify-email#token={token}"


def _rest_request(email: str, token: str, ttl_seconds: int) -> Request | None:
    account = os.getenv("CLOUDFLARE_EMAIL_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_EMAIL_API_TOKEN", "").strip()
    if not re.fullmatch(r"[a-fA-F0-9]{32}", account) or not re.fullmatch(r"[!-~]+", api_token):
        logger.warning("Registration mail requires CLOUDFLARE_EMAIL_ACCOUNT_ID and CLOUDFLARE_EMAIL_API_TOKEN")
        return None

    link = _verification_link(token)
    minutes = (ttl_seconds + 59) // 60
    duration = f"{minutes} 分鐘" if minutes % 60 else f"{minutes // 60} 小時"
    instructions = f"請在 {duration}內驗證信箱，完成後即可使用這個信箱登入。補寄後請使用最新一封信。"
    disclaimer = "如果你沒有申請 Broadinno 帳號，請忽略這封信，請勿轉寄驗證連結。"
    payload = {
        "from": SENDER,
        "to": email,
        "subject": "驗證你的 Broadinno 會員信箱",
        "text": f"{instructions}\n\n驗證電子信箱\n{link}\n\n{disclaimer}",
        "html": f"""<!doctype html><html lang="zh-Hant"><body style="background:#f1f5f9;padding:24px 8px">
            <main style="max-width:500px;margin:auto;padding:32px;background:white;border-radius:16px;font:16px/1.7 sans-serif;color:#172b46">
            <strong style="color:#1761b4">Broadinno</strong>
            <h1 style="font-size:24px">驗證你的電子信箱</h1><p>{instructions}</p>
            <p style="margin:28px 0"><a style="background:#1559a7;color:white;padding:14px 22px;border-radius:8px;text-decoration:none" href="{escape(link)}">驗證電子信箱</a></p>
            <p style="font-size:14px">若按鈕無法開啟，請複製下方完整網址至瀏覽器。</p>
            <p style="word-break:break-all;font-size:13px">{escape(link)}</p>
            <p style="font-size:14px;color:#52667d">{disclaimer}</p></main></body></html>""",
    }
    request = Request(
        f"https://api.cloudflare.com/client/v4/accounts/{account}/email/sending/send",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    request.add_unredirected_header("Authorization", f"Bearer {api_token}")
    return request


def _rest_message_id(body: dict, email: str) -> str | None:
    result = body.get("result")
    if body.get("success") is not True or not isinstance(result, dict):
        return None
    # A single-recipient request can return HTTP 200 even on a bounce.
    if result.get("permanent_bounces") or result.get("suppressed_recipients"):
        return None
    for field in ("delivered", "queued"):
        recipients = result.get(field)
        if isinstance(recipients, list) and email in recipients:
            return result.get("message_id")
    return None


def send_registration_email(*, email: str, token: str, ttl_seconds: int) -> str | None:
    worker_url = os.getenv("REGISTRATION_EMAIL_URL", "").strip()
    transport = "worker" if worker_url else "rest"
    try:
        email = RegistrationEmail(email=email).email
        if not re.fullmatch(r"[A-Za-z0-9_-]{64}", token) or ttl_seconds <= 0:
            return None
        # Worker deployments inject the private URL. Never retry on the other
        # transport: a timeout can occur after Cloudflare accepted the mail.
        if worker_url:
            request = Request(
                worker_url,
                data=json.dumps({"email": email, "token": token, "ttlSeconds": ttl_seconds}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        else:
            request = _rest_request(email, token, ttl_seconds)
            if request is None:
                return None
        with urlopen(request, timeout=10) as response:
            body = json.load(response)
        if isinstance(body, dict):
            message_id = body.get("messageId") if worker_url else _rest_message_id(body, email)
            if isinstance(message_id, str) and message_id.strip():
                return message_id
        logger.warning("Registration mail not accepted via %s", transport)
    except HTTPError as error:
        logger.warning("Registration mail failed via %s (HTTP %d)", transport, error.code)
        error.close()
    except (OSError, HTTPException, ValueError) as error:
        # Never log addresses, verification links, credentials or provider responses.
        logger.warning("Registration mail failed via %s (%s)", transport, type(error).__name__)
    return None
