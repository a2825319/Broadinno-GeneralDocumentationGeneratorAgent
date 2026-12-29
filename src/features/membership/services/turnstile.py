"""Verify login and signup challenges before touching account data."""

import os
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import Request

from src.features.membership.core.exceptions import MembershipError


SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TEST_SITE_KEY = "1x00000000000000000000AA"
TEST_SECRET_KEY = "1x0000000000000000000000000000000AA"
TEST_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"


@dataclass(frozen=True)
class TurnstileSettings:
    site_key: str
    secret: str = field(repr=False)
    hostnames: frozenset[str]
    local_test: bool = False


def settings(request: Request) -> TurnstileSettings:
    site = os.getenv("TURNSTILE_SITE_KEY", "").strip()
    secret = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
    if os.getenv("TURNSTILE_LOCAL_TEST", "").lower() == "true" and not (site or secret):
        if request.client and request.client.host in {"127.0.0.1", "::1"}:
            return TurnstileSettings(TEST_SITE_KEY, TEST_SECRET_KEY, frozenset(), local_test=True)

    # Compare against configured frontend origins, never headers supplied by the caller.
    origins = os.getenv("CORS_ALLOW_ORIGINS") or os.getenv("MEMBERSHIP_PUBLIC_ORIGIN", "")
    hosts = frozenset(urlsplit(origin.strip()).hostname for origin in origins.split(",") if origin.strip())
    dummy_prefixes = ("1x000000", "2x000000", "3x000000")
    if (not site or not secret or not hosts or None in hosts
            or site.startswith(dummy_prefixes) or secret.startswith(dummy_prefixes)):
        raise MembershipError("人機驗證尚未設定完成，請聯絡管理員。", "TURNSTILE_NOT_CONFIGURED", 503)
    return TurnstileSettings(site, secret, hosts)


def verify_turnstile(request: Request, token: str, action: Literal["login", "register"]) -> None:
    config = settings(request)
    unavailable = MembershipError("人機驗證服務暫時無法使用，請稍後再試。", "TURNSTILE_UNAVAILABLE", 503)
    rejected = MembershipError("人機驗證未通過或已過期，請重新驗證。", "TURNSTILE_REJECTED", 403)
    if not token.strip():
        raise rejected
    # The always-pass test secret can also accept arbitrary nonempty strings.
    if (token == TEST_TOKEN) != config.local_test:
        raise rejected
    try:
        response = httpx.post(
            SITEVERIFY, data={"secret": config.secret, "response": token}, timeout=8.0,
        )
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError):
        raise unavailable from None
    if not isinstance(result, dict) or type(result.get("success")) is not bool:
        raise unavailable
    if not result["success"]:
        errors = result.get("error-codes")
        if isinstance(errors, list) and any(
            code in errors for code in ("internal-error", "invalid-input-secret", "missing-input-secret")
        ):
            raise unavailable
        raise rejected
    if config.local_test:
        # Cloudflare's test widget omits action and always returns example.com.
        if result.get("hostname") != "example.com":
            raise rejected
    elif (not isinstance(result.get("hostname"), str)
          or result["hostname"] not in config.hostnames or result.get("action") != action):
        raise rejected
