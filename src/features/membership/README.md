# Enterprise Membership & Authorization Module

This module provides enterprise membership, authorization, organization data scope, notification, and admin dashboard APIs.

## Scope

- Folder structure for api routers, services, repositories, models, schemas, validation, core utilities, and seed data.
- SQLite and PostgreSQL migrations for users, credentials, organizations, roles, permissions, menus, refresh tokens, audit logs, and notification outbox.
- SQLAlchemy-backed connections with lightweight dataclass entities and repository row mapping.
- Base repository and service classes.
- Standard API response envelope and membership error handling.
- Pydantic validation structure.
- Idempotent seed data for root organization, system administrator, roles, permissions, menu items, notification templates, and super-admin grants.

## 會員自助註冊

從登入頁選「立即註冊」或開啟 `/register`。電子信箱、顯示名稱、密碼與確認密碼皆為必填。
密碼須為 8 至 16 碼，限半形英文字母、數字及符號，三類都要有，不可含空白。
前端比對兩次密碼後，向 `POST /api/membership/auth/register` 送出 `email`、`displayName`、`password` 和 `turnstileToken`。
每次登入與註冊都需要[人機驗證](../../../README.md#登入與註冊使用-cloudflare-turnstile)。
缺少驗證欄位時回傳 HTTP 422，驗證失敗回傳 HTTP 403，缺少設定或驗證服務異常回傳 HTTP 503。
後端去除信箱首尾空白並轉為小寫，將同一值寫入 `email` 和 `username`。重複信箱回傳 HTTP 409，
欄位格式錯誤回傳 HTTP 422。註冊成功回傳 HTTP 201、`data.username` 與 `data.verificationSent`。
新自助註冊帳號的 `email_verification_required` 在建立時即為 1。註冊後不自動登入。
既有帳號與後台建立的帳號預設免信箱驗證。稽核日誌可透過 `auth.register` 查詢。

後端啟動時會建立「自助註冊會員」角色（`REGISTERED_USER`）。新會員完成信箱驗證後才可登入，
不隸屬任何組織，預設只授予 `report-generator.create`。歷史報告和歷史儀表板均需
`report-generator.history`。既有帳號及後台新增帳號的預設角色保持原設定。

- 在「角色管理」可調整此角色的建立報告和授信 AI 助理權限。調整會影響所有持有此角色的帳號，重啟會保留變更。其他權限請透過「會員帳號管理」逐一指派額外角色。
- 停用角色會暫停註冊，也會停止此角色對現有會員的授權。若只要關閉新註冊，請將後端或 Cloudflare Worker 的 `MEMBERSHIP_REGISTRATION_ENABLED` 設成 `FALSE` 並重啟服務。預設為 `TRUE`，與測試用密碼重設功能的 `MEMBERSHIP_SELF_SERVICE_ENABLED` 分開。
- 新帳號驗證並登入後可使用報告產生服務。對外部署前請確認用量限制、管理員密碼和 JWT 密鑰，並關閉尚未接上寄信服務的測試用密碼重設流程。

## 註冊信驗證流程

1. FastAPI 建立待驗證帳號。本機透過 Cloudflare Email Sending REST API 寄信，
   雲端則透過容器內部的 `REGISTRATION_EMAIL_URL` 呼叫 Worker 的 `env.EMAIL.send`。
   註冊、自助補寄和管理員補寄使用相同的寄送途徑。
   寄件網域和環境變數請參考[本機與雲端設定](../../../README.md#註冊信與帳號驗證)。
   未設定寄信服務或寄送失敗時帳號保留，`verificationSent` 為 `false`，可稍後補寄。
2. 未驗證者輸入正確密碼仍會收到 HTTP 403 和 `EMAIL_VERIFICATION_REQUIRED`。
   信中網址為前端 `/verify-email#token=...`，瀏覽器移除片段後將憑證放入
   `POST /api/membership/auth/email-verification/verify` 的 JSON 欄位 `token`。
   資料庫只保存雜湊，憑證預設 24 小時內有效，限用一次。驗證不會解除停用或鎖定。
3. `POST /api/membership/auth/email-verification/request` 接受 JSON 欄位 `email`。
   格式正確時統一回覆 `accepted`，避免以回應查詢他人狀態。每個帳號每 60 秒限一次，
   從該時段第一封起算，一小時內最多 5 次，包含首次寄送、失敗及後台補寄。
   重新產生連結會立即使前一個連結失效。自助註冊帳號更換信箱後，原有連結與登入工作階段失效，
   使用者須在登入頁申請補寄，或由管理員補寄至新信箱。
4. `GET /api/membership/users` 可帶 `verification=pending`、`failed` 或 `verified`。
   `verificationDelivery` 為 `SENT` 代表 Cloudflare 已受理，實際驗證時間由 `emailVerifiedAt` 表示。
   具備 `membership.write` 者可呼叫 `POST /api/membership/users/{user_id}/resend-verification`。
   系統只會寄到該帳號的信箱。管理員補寄與連結驗證記錄在 `auth.email_verification.resend`
   與 `auth.email_verification.verify`。
5. 本機設定 REST Token 後會實際寄信。若要使用隔離的測試收件服務，可另外設定 `REGISTRATION_EMAIL_URL`，
   接受 JSON 欄位 `email`、`token` 和 `ttlSeconds`，成功時回傳含 `messageId` 的 JSON。
   請勿記錄請求內容或開放公開轉寄。測試用密碼重設 API 預設停用，寄註冊信無需開啟。

以下測試使用暫存 SQLite 與模擬的寄信服務，不會對外發信。

```bash
venv/bin/python -m unittest discover -s tests/unit/membership -v
node --test tests/unit/cloudflare/registration-email.test.mjs
```

## Phase 8 Admin APIs

```http
GET /api/membership/admin/dashboard
GET /api/membership/admin/audit-logs
GET /api/membership/admin/notification-templates
POST /api/membership/admin/notification-templates
GET /api/membership/admin/notification-outbox
POST /api/membership/admin/notification-outbox/{outbox_id}/dispatch
```

Implemented notification events:

- `AUTH_PASSWORD_RESET`
- `RBAC_PERMISSION_CHANGED`
- `MEMBERSHIP_ACCOUNT_LOCKED`
- `AUTH_LOGIN_ANOMALY`

Registration emails use the internal Worker binding directly. Other notifications use the database outbox pattern. The dispatch endpoint marks an outbox item as `SENT` or `FAILED`; an SMTP worker can later consume the same table without changing the API contract.

## Bootstrap

Migration、功能資料表檢查與預設資料建立會在後端啟動時統一執行。一般 API request
不會再觸發 Migration 或 Schema 檢查；若啟動階段失敗，後端會停止啟動。

## Metadata

Inspect module readiness through:

```http
GET /api/membership/system/metadata
```

## Deployment Settings

Recommended environment variables:

```env
MEMBERSHIP_ACCESS_TOKEN_TTL_SECONDS=900
MEMBERSHIP_REFRESH_TOKEN_TTL_SECONDS=86400
MEMBERSHIP_REMEMBER_ME_REFRESH_TOKEN_TTL_SECONDS=2592000
MEMBERSHIP_PASSWORD_RESET_TTL_SECONDS=1800
MEMBERSHIP_EMAIL_VERIFICATION_TTL_SECONDS=86400
MEMBERSHIP_MAX_FAILED_LOGIN_COUNT=5
MEMBERSHIP_LOGIN_LOCK_MINUTES=15
CORS_ALLOW_ORIGINS=http://localhost:3000
```

## Smoke Test

```bash
env PYTHONPYCACHEPREFIX=/tmp/aitc-backend-pycache venv/bin/python scripts/phase8_smoke_test.py
```

The script writes `output/phase8_test_results.json`.
