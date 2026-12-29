# Broadinno General Documentation Generator Backend

FastAPI backend for report generation, membership and role management, and the
authenticated workspace. Local Python setups can also run the credit investigation chatbot.
For the hosted report and membership backend, see [Cloudflare Containers 部署](#cloudflare-containers-部署).

## Setup

Use Python 3.10 or later and run `make start` from the backend root to create
`venv`, install the `pyproject.toml` dependencies, and start `app.py`. Once
dependencies are installed, use `make run` to start the app. The default local
URL is `http://localhost:3009`, with API docs at `/docs` and a health check at
`/health`.

## 登入與註冊使用 Cloudflare Turnstile

兩個表單每次送出都要附上 `turnstileToken`。前端從 `GET /api/membership/auth/turnstile`
取得公開 Site Key。後端先呼叫 [Siteverify](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/)，
驗證成功才會檢查密碼、建立會員或寄信。驗證服務無法連線時會拒絕提交。

### 本機

在本機後端私有的 `.env` 加入 `TURNSTILE_LOCAL_TEST=true`，不要同時填入正式金鑰。
重啟 FastAPI，將前端 `NEXT_PUBLIC_BACKEND_API_BASE_URL` 設為 `http://localhost:3009`。
此模式僅供本機回環連線使用，請勿透過公開代理或 tunnel 分享。
[官方測試元件](https://developers.cloudflare.com/turnstile/troubleshooting/testing/)會顯示測試提示並自動通過，
沒有正式的防機器人效果。要測試正式規則，請用獨立開發元件配置下方兩個金鑰，並設定對應的前端來源。

### 正式環境

1. 在 [Cloudflare Turnstile 控制台](https://developers.cloudflare.com/turnstile/get-started/widget-management/dashboard/)
   新增一個 Managed 元件，在 Hostname Management 加入實際前端主機名稱 `demo.broadinno.com.tw`。
   若也使用預設 Pages 網域，加入 `broadinno-general-documentation-generator.pages.dev`。
   正式元件不要加入 localhost。Worker 的 `CORS_ALLOW_ORIGINS` 應包含這些 HTTPS 來源。
2. 將元件的 Site Key 和 Secret Key 分別存為目標 Worker 的 `TURNSTILE_SITE_KEY`、
   `TURNSTILE_SECRET_KEY`，參考[設定 Worker secrets](#首次設定或更新-worker-secrets)。
   請勿把 Secret Key 放在前端、版本庫或日誌。Worker 固定關閉本機測試模式。
3. 配合更新前端與後端。舊版表單缺少驗證欄位會收到 422。
   正式站驗證回應的主機名稱須符合已設定的前端來源，action 須符合 `login` 或 `register`。
   用瀏覽器分別驗證註冊與登入，確認失敗後可重新驗證。

## 註冊信與帳號驗證

新會員在 `/register` 註冊後，須點選信中的驗證連結才能登入。管理員在
「系統管理 → 會員帳號 → 會員帳號管理」檢視待驗證、寄送失敗與已驗證的會員，
並可補寄。既有帳號與管理員建立的帳號保留原登入方式。

### 本機 FastAPI 使用 Cloudflare REST API

直接執行 `make run` 時，註冊、會員補寄和管理員補寄會呼叫
[Cloudflare Email Sending REST API](https://developers.cloudflare.com/email-service/api/send-emails/rest-api/)。
在本機專案根目錄的 `.env` 設定以下三項，並保持 `REGISTRATION_EMAIL_URL` 未設定。

```dotenv
CLOUDFLARE_EMAIL_ACCOUNT_ID=
CLOUDFLARE_EMAIL_API_TOKEN=
MEMBERSHIP_PUBLIC_ORIGIN=http://localhost:3000
```

使用寄件網域所屬的 Cloudflare Account ID 和限定該帳戶、具備
[Email Sending Write 權限](https://developers.cloudflare.com/api/email-sending/methods/send/)的 API Token。
Token 只放在本機 FastAPI 的環境變數或私有 `.env`，不要放在前端或 Worker 設定檔。
寄件人固定為 `noreply@notify.broadinno.com.tw`，本機也需要完成下方的寄件網域設定。

更新 `.env` 後重新啟動 FastAPI。已註冊者可在 `/verify-email` 申請補寄。
預設連結會開啟 `http://localhost:3000/verify-email`，請在執行前端的電腦上點選。
若使用其他裝置，請改用連到同一套本機 API 的可信 HTTPS 前端來源。
REST 回應須有 `message_id`，且收件人在 `delivered` 或 `queued` 清單內才會記為已受理。
退信、受抑制的收件人或缺少設定會記為寄送失敗。

### 雲端容器使用 Cloudflare Workers

Worker 會為容器注入內部 `REGISTRATION_EMAIL_URL`，優先使用 `env.EMAIL.send()`。
雲端不需要本機的寄信 Token。任一途徑逾時或失敗時都不會切換寄送途徑，以免重複寄信。
部署前請依序確認以下項目。

1. 依 [Cloudflare Email Sending 設定](https://developers.cloudflare.com/email-service/get-started/send-emails/)
   確認 `notify.broadinno.com.tw` 已啟用寄送並通過 DNS 驗證。
   [Workers Free](https://developers.cloudflare.com/email-service/platform/pricing/) 只能寄給帳戶內已驗證的收件人，
   對一般註冊會員發信需使用 Workers Paid。
2. 兩份 Wrangler 設定的 [send_email](https://developers.cloudflare.com/email-service/api/send-emails/workers-api/)
   都綁定為 `EMAIL`，寄件人限 `noreply@notify.broadinno.com.tw`。確認
   `MEMBERSHIP_PUBLIC_ORIGIN` 為實際前端 HTTPS 來源，預設 `https://demo.broadinno.com.tw`，
   不附路徑或尾斜線。變更來源時也要更新 `CORS_ALLOW_ORIGINS`。前端須支援直接開啟 `/verify-email`，
   並將 `NEXT_PUBLIC_BACKEND_API_BASE_URL` 指向同一套會員 API。
3. D1 先依[部署流程](#首次部署或新增-d1-migration)套用至
   [0003_registration_email.sql](src/sql/migrations/d1/0003_registration_email.sql)，
   SQLite 啟動時自動套用至 V1.16，PostgreSQL 至 V1.18。部署相符的 Worker、容器與前端版本。
4. 用自己可收信的測試帳號確認登入先被拒絕，收到信並點擊後可登入，重開舊連結會被拒絕。
   若 Cloudflare 已受理但沒收到信，請檢查垃圾信件匣與 Cloudflare 寄送紀錄。

[註冊驗證 API、限流與本機測試](src/features/membership/README.md#註冊信驗證流程)

## 報告方案與每日額度

在前端 `/pricing` 比較方案、查詢今日剩餘額度或申請升級。報告產生器位於
`/report-generator`。新舊會員初始方案皆為 FREE，原有的角色與報告權限仍然生效。

| 使用身分 | 每日對話修改 | 每日產生報告 |
| --- | ---: | ---: |
| FREE 會員 | 50 | 5 |
| 付費會員 | 10,000 | 1,000 |

- 每次成功送出報告需求、提問、補充或修改計一次。一般及串流 DOCX 共用報告額度。
  後端在呼叫模型前先預扣，處理失敗時退回。超額回傳 HTTP 429 和 `REPORT_QUOTA_EXCEEDED`。
  每日台北時間 00:00 換日。跨日完成的工作計入開始日，刪除對話、換裝置或升級不會重設會員用量。
- 未登入時只能透過 `GET /api/report-generator/plans` 比較會員方案。使用報告產生器、
  查詢個人額度與讀取對話都需要登入並具備 `report-generator.create` 權限。
  額度按會員帳號計算。舊訪客對話保留在資料庫，不會併入會員帳號。
- 會員送出升級申請後，具備會員管理讀寫權限的管理員在「會員帳號管理 → 待審核升級申請」
  核對會員與線下付款後核准，或退回申請。管理員不可核准自己的申請。
  核准即生效，直到管理員調回 FREE。系統沒有自動收款、續費或到期機制。
  稽核紀錄可依 `report.plan.request`、`report.plan.approve`、`report.plan.decline` 和
  `report.plan.downgrade` 查詢。
- 報告方案資料表由 SQLite 與 PostgreSQL 的 V1.15 建立。部分 PostgreSQL 資料庫已將
  V1.15、V1.16 用於文件版本及對話追蹤。V1.17、V1.18 會補齊方案、額度與註冊驗證結構，
  並保留原有資料和遷移紀錄。D1 也需套用
  [0002_report_plans.sql](src/sql/migrations/d1/0002_report_plans.sql)，詳見[部署流程](#首次部署或新增-d1-migration)。

執行 `venv/bin/python -m unittest discover -s tests/unit/report_generator -v` 可在暫存資料庫驗證額度與審核。

### 管理員查看今日用量

具備 `membership.read` 權限的管理員可在「系統管理 → 管理總覽」查看今日使用人數、
對話修改次數與報告產生次數。點選「查看全部用量」或左側「今日剩餘額度用量區」，
可依姓名、帳號、電子信箱與方案篩選，並查看各會員的已用次數、方案上限及剩餘額度。
統計涵蓋所有符合篩選條件且未刪除的會員，含停用帳號，依台北時間換日。
降級後保留當日已用次數，剩餘額度最低為 0。

唯讀 API `GET /api/membership/admin/report-usage` 支援 `keyword`、`plan`（FREE 或 PAID）、
`page` 和 `pageSize`（預設 20，最多 100）。統計包含全部符合條件的分頁。

## LLM Provider

The backend uses `src/features/chatbot/core/providers/chat_openAI_provider.py` as the shared chat model provider. Existing behavior remains OpenAI by default:

```bash
LLM_PROVIDER=openai
OPENAI_API_KEY=your-openai-api-key
OPENAI_MODEL_NAME=gpt-6-luna
```

To use an OpenAI-compatible local LLM server, switch only the environment variables:

```bash
LLM_PROVIDER=local
LOCAL_LLM_BASE_URL=http://192.168.20.169:8004/v1
LOCAL_LLM_MODEL_NAME=JunHowie/Qwen3-30B-A3B-Instruct-2507-GPTQ-Int4
LOCAL_LLM_API_KEY=not-needed
```

`LOCAL_LLM_BASE_URL` may also be set to a full chat completions endpoint such as `http://192.168.20.169:8004/v1/chat/completions`; the provider normalizes it to the `/v1` base URL required by LangChain.

## Database Connection Mode

The backend selects its database connection mode with `DATABASE_MODE`.

Use a local SQLite file:

```bash
DATABASE_MODE=sqlite
SQLITE_DB_PATH=FinancialStatementXBRL.db
```

Use an external PostgreSQL database:

```bash
DATABASE_MODE=postgresql
DATABASE_HOST=your-database.example.com
DATABASE_PORT=5432
DATABASE_NAME=aitc_credit_investigation
DATABASE_USER=aitc_app
DATABASE_PASSWORD=replace-with-a-secret
DATABASE_SSLMODE=require
DATABASE_SSLROOTCERT=
DATABASE_CONNECT_TIMEOUT_SECONDS=10
DATABASE_APPLICATION_NAME=aitc-credit-investigation-backend
DATABASE_SCHEMA=public
```

Render or another provider may supply one `DATABASE_URL` instead of
`DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USER`, and
`DATABASE_PASSWORD`. `DATABASE_MODE=postgresql` is still required. Explicit
`DATABASE_SSLMODE` and `DATABASE_SCHEMA` settings continue to apply.

Database passwords are read from the environment and are excluded from startup
diagnostics. For local Python development, put the settings in an ignored
`.env` file at the backend root.

## Cloudflare Containers 部署

### 日常更新 D1 容器

修改後端程式、依賴、Dockerfile、Worker 或 CORS 設定後，啟動 Docker Desktop
或相容的 Docker engine，然後在後端專案根目錄執行

```bash
npx wrangler deploy --config wrangler.d1.jsonc
```

此指令部署 `broadinno-report-backend-d1-jr`，Wrangler 會用目前的本機檔案建置容器映像、
上傳到 Cloudflare Registry，並部署 Worker 和新版映像設定。它會讀取尚未提交的檔案，
實際打包內容依 [Dockerfile](Dockerfile) 和 [.dockerignore](.dockerignore) 而定。
後端程式由 `app.py` 和 `src/` 複製到映像，Python 容器依賴由
`requirements-container.txt` 安裝。日常更新沿用既有的 D1 資料與 Worker secrets。
參考 [Cloudflare 容器部署文件](https://developers.cloudflare.com/containers/guides/deploy/)。

第一次在這台電腦部署時，先安裝 Node.js LTS 與 npm，並確認 Docker 和 Cloudflare 登入狀態。

```bash
docker info
npx wrangler login
npx wrangler whoami
```

### 選擇 Worker 和資料庫

用 `--config` 指定要部署的 Worker。若更新的是 PostgreSQL Worker，執行
`npx wrangler deploy --config wrangler.postgresql.jsonc`。

| 設定檔 | Worker | 資料庫 |
|---|---|---|
| [wrangler.d1.jsonc](wrangler.d1.jsonc) | `broadinno-report-backend-d1-jr` | Cloudflare D1，透過 Worker 的 `DB` binding 查詢 |
| [wrangler.postgresql.jsonc](wrangler.postgresql.jsonc) | `broadinno-report-backend` | 外部 PostgreSQL，透過 `DATABASE_URL` 連線 |

兩份設定共用 [cloudflare/worker.mjs](cloudflare/worker.mjs) 和 [Dockerfile](Dockerfile)。
Worker 啟動 FastAPI 容器並等 `/health` 通過後才轉送請求。容器提供報告、會員和工作台功能，
Dockerfile 會停用徵信聊天機器人、稽核歸檔與會員自助驗證／密碼重設。
D1 Worker 的 `CORS_ALLOW_ORIGINS` 已包含 Cloudflare Pages 前端和 `https://demo.broadinno.com.tw`。
要追加前端網域時，填入包含協定的來源，例如 `https://demo.broadinno.com.tw`，以逗號分隔多個來源，
再部署 D1 Worker。路徑和查詢參數不屬於來源。

### 首次部署或新增 D1 migration

新環境先在 Cloudflare 建立 D1 資料庫，再把 `database_name` 和 `database_id`
填入 `wrangler.d1.jsonc` 的 `DB` binding。首次部署或新增 [D1 migration](src/sql/migrations/d1) 時，
先確認待套用的 migration，再套用到遠端 D1 並部署使用新 schema 的程式。

```bash
npx wrangler d1 migrations list DB --config wrangler.d1.jsonc --remote
npx wrangler d1 migrations apply DB --config wrangler.d1.jsonc --remote
```

FastAPI 啟動時會檢查 D1 schema 並補齊預設會員資料，既有帳號會保留原密碼。
若從 PostgreSQL 搬到 D1，既有資料需另外移轉。PostgreSQL Worker 由 FastAPI 在啟動時套用 PostgreSQL migration。
參考 [D1 migration 文件](https://developers.cloudflare.com/d1/reference/migrations/)。

### 首次設定或更新 Worker secrets

首次設定 D1 Worker 時，在專案根目錄建立由 Git 忽略的 `.env.cloudflare.d1`，
填入 `OPENAI_API_KEY`、`MEMBERSHIP_JWT_SECRET`、`MEMBERSHIP_BOOTSTRAP_ADMIN_PASSWORD`、
`TURNSTILE_SITE_KEY` 和 `TURNSTILE_SECRET_KEY`，
再將檔案隨部署上傳。日後要更新 secrets，檔案可以只放需要更新的值。

```bash
npx wrangler deploy --config wrangler.d1.jsonc --secrets-file .env.cloudflare.d1
```

PostgreSQL Worker 的首次部署要在 `.env.cloudflare` 填入上述五項與 `DATABASE_URL`。

```bash
npx wrangler deploy --config wrangler.postgresql.jsonc --secrets-file .env.cloudflare
```

參考 [Wrangler deploy 選項](https://developers.cloudflare.com/workers/wrangler/commands/workers/#deploy)。

### 確認新版容器已啟動

兩份設定都採用 `scheduling_policy: "durable_object"`。部署成功後，執行中的容器會繼續使用
啟動時的映像與環境變數。Worker 設定的閒置時間為 2 分鐘。等舊容器閒置到停止後，
下一個請求才會用新版映像和設定啟動容器。持續流量或定期呼叫 `/health` 可能讓舊容器繼續執行。
若需要在持續有流量時換版，須由 Durable Object 實作停止舊容器並啟動新版的流程。
`--containers-rollout=immediate` 只適用於 `default` 排程。
參考 [命名映像更新](https://developers.cloudflare.com/containers/guides/image-management/#roll-out-a-named-image-update)
和 [Cloudflare 容器更新模式](https://developers.cloudflare.com/containers/configuration/rollouts/)。

`deployments list` 可確認 Worker 部署紀錄。等容器換版後，再用 `/health` 確認
FastAPI 回傳 `{"status":"ok"}`，並驗證這次變更的功能。若部署到其他帳號，換成部署指令輸出的網址。

```bash
npx wrangler deployments list --config wrangler.d1.jsonc
curl -fsS --max-time 60 'https://broadinno-report-backend-d1-jr.leonlin6.workers.dev/health'
```

如果這次改的是 CORS，從 `demo.broadinno.com.tw` 模擬登入預檢，應回 `200` 並帶有
`Access-Control-Allow-Origin: https://demo.broadinno.com.tw`。

```bash
curl -i --max-time 60 -X OPTIONS \
  -H 'Origin: https://demo.broadinno.com.tw' \
  -H 'Access-Control-Request-Method: POST' \
  -H 'Access-Control-Request-Headers: content-type' \
  'https://broadinno-report-backend-d1-jr.leonlin6.workers.dev/api/membership/auth/login'
```

若冷啟動後仍發生錯誤，可用 `npx wrangler tail --config wrangler.d1.jsonc`
查看 Worker 日誌，並在 Cloudflare Dashboard 查容器狀態和日誌。

### 追蹤 D1 API 的回應時間

部署 D1 Worker 並等新版容器啟動後，在瀏覽器 Network 選一筆 API 請求，複製回應標頭
`X-Request-Timing-ID`。到 Cloudflare Dashboard 的 Observability → Logs，在 Workers 和 Containers
資料集中搜尋同一個 ID。Workers 可篩選 `request_id`，容器日誌可直接從日誌訊息搜尋 ID。

| `event` | 可查看的時間與資訊 |
| --- | --- |
| `worker_request` | Worker 等到回應標頭的時間、HTTP 狀態、Ray ID 與入口機房 |
| `container_forward` | 容器就緒等待 `readiness_ms`、轉送後等待回應標頭 `forward_ms`、健康檢查次數 |
| `fastapi_request` | FastAPI 從收到請求到送出回應標頭的時間與容器位置 |
| `fastapi_stage` | 會員啟動初始化、登入驗證與授權、總覽資料讀取的時間 |
| `d1_container_request`、`d1_binding` | 用 `d1_call_id` 配對容器的 HTTP 往返與 Worker 的 D1 呼叫，並查看所屬處理階段、SQL 執行時間和機房 |

上述時間單位為毫秒。各階段時間互相包含，應比較差值。瀏覽器到 Cloudflare 的 DNS、TCP 與 TLS
時間用瀏覽器 Network 或 `curl` 查看。新增的計時日誌省略查詢字串、登入憑證、SQL 及其參數。

### 排查重新整理大綱的 502

當 `POST /api/report-generator/threads/{thread_id}/messages` 回傳「報告大綱整理失敗，請重試」時，
從 Network 複製該次回應的 `X-Request-Timing-ID`。在 Containers 日誌以這個值搜尋
`request_id`，保留所有日誌等級。若只有發生時間，先搜尋 `report_thread_message_failed`，
再用該筆的 `request_id` 找同一次請求。重送訊息會產生新的 ID。

| 要確認的問題 | 檢查方式 |
| --- | --- |
| 哪一步失敗 | 查看 `report_thread_message_failed` 的 `stage`、`error_type` 和 `stack_trace`。堆疊由外到內排列，最後一項是拋出例外的位置。 |
| 模型是否重試成功 | 依 `operation` 和 `attempt` 比對 `report_llm.error` 與 `report_llm.success`。若有上游 HTTP 狀態或已知錯誤碼，查看 `upstream_status` 和 `error_code`。 |
| D1 哪次操作失敗 | 從 `d1_container_request` 取得 `d1_call_id`，到 Workers 找對應的 `d1_binding`。例如 `missing_column` 表示缺少欄位，`size_limit` 表示資料或查詢超過大小限制。 |
| 訊息是否已寫入 | 若 `fastapi_stage` 的 `save_thread` 已完成而 `reload_thread` 失敗，代表交易已提交。先重新載入對話確認訊息，避免重送。 |

容器每行輸出一筆 JSON。錯誤摘要只保留已知安全訊息，其餘以 `Exception details redacted` 取代。
堆疊只包含檔名、行號和函式名稱。這些日誌不包含提示詞、模型回覆、SQL 參數或登入憑證。
本機直接呼叫此端點時，若未帶追蹤 ID，後端會產生一組並放在回應標頭中。

### 本機啟動 Worker、容器與 D1

保持 Docker 運行，在 Wrangler 設定檔同層建立 `.dev.vars`，填入 D1 Worker
需要的五個 secret 名稱與本機開發用值，然後執行

```bash
npx wrangler d1 migrations apply DB --config wrangler.d1.jsonc --local
npx wrangler dev --config wrangler.d1.jsonc
```

預設可從 `http://localhost:8787/health` 確認啟動。本機 D1 使用獨立資料。
修改容器檔案後，在 Wrangler 終端機按 `r` 重新建置映像與啟動容器。
參考 [Cloudflare 容器本機開發文件](https://developers.cloudflare.com/containers/guides/local-dev/)。

## Semantic Workflow Routing

After question rewriting and scope classification, the chatbot uses its existing
LLM category classifier to choose one of 14 standard credit analysis workflows.
A classification with confidence below 0.55, or the `OTHER` category, goes to
the Deep Agent fallback. Standard categories use the Python templates in
`src/features/chatbot/core/agent/nodes/semantic_workflow_templates.py` for
analysis purposes, data requirements, retrieval focus, steps, and output rules.
This runtime route does not open a Neo4j connection or require Neo4j settings.

All standard workflows continue through semantic planning, optional frontend
source selection, retrieval, and answer generation. The old Neo4j compose file
and sync scripts are retained only as inactive reference material; they are not
part of application startup or routing.

The shared connection layer uses SQLAlchemy 2.x for SQLite and PostgreSQL
(`sqlite+pysqlite` and `postgresql+psycopg`). Runtime parameters, result rows,
transactions, schema inspection, inserts, and upserts are normalized through
that layer. Business services do not branch on SQLite versus PostgreSQL;
dialect-specific timestamp compilation, locking, table clearing, and metadata
inspection are centralized in the shared database layer. Migration files remain
separated under `src/sql/migrations/sqlite`
and `src/sql/migrations/postgresql` because DDL differs by dialect; XBRL
migrations V1.0 and V2.0 plus membership migrations V1.1 through V1.16
(through V1.18 on PostgreSQL) are
selected automatically from `DATABASE_MODE` and applied when the backend
starts. Startup initialization also inserts missing default membership seed
records without replacing existing records.

Chatbot uploads are stored under `storage/chat_documents` by default. The
database stores document metadata and a relative storage key, not the raw file
bytes. Set `CHAT_DOCUMENT_STORAGE_DIR` to use another local directory and
`CHAT_DOCUMENT_MAX_FILE_SIZE_BYTES` to change the default 20 MB per-file limit.

### Document Parser Layer

`src/features/chatbot/services/document_parsers` provides a common
`BaseDocumentParser` interface and format-specific PDF, DOCX, text/Markdown,
CSV, and XLSX parsers. Parsers convert raw bytes into `ParsedDocument` blocks
and do not create embeddings. PDF output remains page-based, Markdown and DOCX
retain section information, and spreadsheet formats retain columns and rows.
Expected limitations, such as scanned PDFs without extractable text or
irregular Excel layouts, are returned as a parser status or warning instead of
silently fabricating content.

The normalization layer converts every parser result into a parser-neutral
`list[DocumentElement]`. Each element contains the document ID, source file
information, `text` or `table` content, optional page, sheet, and section
coordinates, plus parser diagnostics in metadata. Table content is serialized
as JSON so downstream chunking, embedding, and retrieval code only depends on
the standard document schema instead of format-specific parser models.

### Docling Format Structure Layer

After normalization, `src/features/chatbot/services/document_structure` runs
Docling against the original in-memory file. PDF content is partitioned by page,
XLSX content by sheet, CSV content by table, and DOCX/Markdown content by its
detected top-level section. Docling reading order, item labels, heading levels,
groups, tables, page coordinates, and source references are retained in element
metadata. PDF heading-hierarchy inference is enabled.

The Docling layer handles PDF, DOCX, HTML, Markdown, CSV, XLSX, and XBRL.
Plain TXT keeps the normalized paragraph structure because Docling does not
expose TXT as a native input format. General HTML and Inline XBRL are
distinguished from their content instead of their filename alone. If conversion
fails or returns no usable structure, the layer
explicitly reports a warning and supplies format partitions derived from the
normalized elements instead of failing the upload.

### Structure-aware Chunking Layer

`src/features/chatbot/services/document_chunking` selects an extensible profile
for DOCX, PDF, HTML, XBRL, Markdown, plain text, or tabular files and converts
the prepared elements into retrieval-ready `DocumentChunk` records. The shared
engine first keeps semantic sections intact, then follows element and paragraph
boundaries before using token windows as the final fallback. PDF pages remain
source metadata rather than mandatory chunk boundaries. Oversized tables are
split by complete rows while repeating their headers, caption/title, section,
and unit context.

XBRL narrative content follows normal structure-aware chunking. Structured
facts become atomic retrieval units so concept, label, entity, context, period,
dimensions, unit, and value cannot be separated by token splitting. Docling is
used for XBRL narrative structure, while the local XBRL parser preserves the
complete fact context that Docling's current flattened key-value output omits.

Every chunk uses one schema with document title, content type, section title and
level, parent section, page, sheet, chat, case, and upload-user provenance.
Chunk metadata also records the selected strategy, source element indexes,
source parser metadata, structure level, token count, and overlap. Set
`CHAT_DOCUMENT_CHUNK_SIZE` and `CHAT_DOCUMENT_CHUNK_OVERLAP` to override the
default 800-token size and 80-token overlap.

### Inspecting an Upload

Keep the backend terminal visible, stage a document in the Chat upload dialog,
and then send the Chat message. Confirming the upload dialog only stages the
file; sending the message performs the backend upload. Search the terminal for
`FINAL EMBEDDING CHUNKS`. The JSON array between its `START` and `END` markers
contains only the final `DocumentChunk` records intended to become the source
objects for embedding and Vector DB persistence. Parser, normalization,
Docling, decision-summary, and content-preview debug payloads are not printed.
This marker is printed immediately before vector indexing, so it verifies chunk
generation only. A successful upload response means the subsequent embedding
and Vector DB upsert also completed; an indexing failure rolls the upload back.

### Document Embedding and Retrieval

The upload API passes final `DocumentChunk` objects to a separate vector
indexing pipeline. Phase 5 currently indexes `content_type=text` chunks only;
table, XBRL fact, and mixed chunks remain available to the parser pipeline but
are not embedded. It uses `intfloat/multilingual-e5-large` locally, prefixes
stored passages with `passage: `, prefixes retrieval queries with `query: `,
L2-normalizes the resulting 1024-dimensional vectors, and stores the raw
segment text plus flat filter metadata in Chroma. The default adapter connects
to a Chroma Docker/server instance at `127.0.0.1:8010`; local persistent mode
remains available as an adapter configuration.

E5 accepts at most 512 model tokens. Existing parser and chunker behavior is
unchanged: an indexing-only segmenter checks each final chunk with the E5
tokenizer and splits only chunks that exceed that limit, using a default
64-token overlap. One source chunk may therefore create multiple vector
records; `source_chunk_id`, `embedding_segment_index`, and
`embedding_segment_count` preserve that relationship.

The vector domain models, embedding adapter, Chroma repository, indexing
service, and retrieval service are independent layers. Business logic searches
with a `VectorSearchFilter` instead of Chroma `where` dictionaries. Uploaded
raw files remain under document storage and are never stored in Chroma. On the
first indexed upload, Hugging Face downloads the configured model unless it is
already present in the local cache.

Configuration:

```env
CHAT_EMBEDDING_MODEL=intfloat/multilingual-e5-large
CHAT_EMBEDDING_DEVICE=auto
CHAT_EMBEDDING_BATCH_SIZE=8
CHAT_EMBEDDING_SEGMENT_OVERLAP=64
CHAT_VECTOR_STORE_PROVIDER=chroma
CHAT_VECTOR_COLLECTION=chat_documents_multilingual_e5_large
CHAT_CHROMA_MODE=http
CHAT_CHROMA_HOST=127.0.0.1
CHAT_CHROMA_PORT=8010
CHAT_CHROMA_SSL=FALSE
CHAT_CHROMA_TENANT=default_tenant
CHAT_CHROMA_DATABASE=default_database
# Only used for CHAT_CHROMA_MODE=persistent
CHAT_VECTOR_STORE_DIR=storage/chroma
```

When the backend itself runs in Docker, set `CHAT_CHROMA_HOST` to the Chroma
Compose service/container DNS name instead of `127.0.0.1`.

## Regression Tests

Run the backend regression suite with:

```bash
make test-regression
```

The runner first prints the current FastAPI API feature inventory, then executes contract and CRUD checks. It copies `FinancialStatementXBRL.db` to a temporary SQLite file and sets `SQLITE_DB_PATH` to that copy, so test writes do not modify the project database.

To only list the current API features:

```bash
venv/bin/python scripts/run_regression_tests.py --list-only
```

The default suite avoids successful chatbot/report generation calls because those paths may invoke an external or local LLM. It still verifies protected chatbot auth behavior and local LLM provider URL normalization.

## Project Structure
- `app.py`: Main entry point for the backend server.
- `pyproject.toml`: Project metadata, supported Python version, and Python dependencies.

## Backend Modules

Backend feature code is organized under `src/features`. Each module owns the API entry points, business logic, schemas, and module-specific utilities for one business domain.

Current modules:

- `src/features/chatbot`: Chatbot APIs, expert-knowledge APIs, warehouse-data APIs, LangGraph agent flow, LLM provider, XBRL mapping resources, and chatbot-specific helper services.
- `src/features/membership`: Membership, authentication, RBAC, menu permissions, organization, audit, notification, and admin APIs.
- `src/features/report_generator`: Credit report generation APIs, report history/dashboard logic, LLM conclusion service, and DOCX chapter generation services.
- `src/features/workspace` provides `GET /api/workspace` for signed-in users. It returns their role names, features available under the deployment settings and their permissions, and a paginated list of recent report and chat work.

Common module folders:

| Folder | Purpose |
|---|---|
| `api` | FastAPI routers and endpoints. This is the HTTP entry layer called by frontend clients. |
| `schemas` | Pydantic request/response models and API validation shapes. These also affect Swagger/OpenAPI documentation. |
| `services` | Business logic and workflow orchestration. API handlers should delegate main behavior here. |
| `repositories` | Database access logic such as queries, inserts, updates, deletes, and row mapping. |
| `models` | Domain/data models used by the module, including database entities or workflow state types. |
| `core` | Module-specific shared utilities and lower-level building blocks, such as auth helpers, JWT/password utilities, LangGraph agent code, providers, or mappings. |
| `seeds` | Default seed data used during bootstrap, currently mainly used by membership. |
| `validation` | Shared validation helpers inside a module, currently mainly used by membership. |

Cross-module utilities should go under `src/shared` instead of inside one module. For example, shared database path utilities are under `src/shared/database`.

Placement rules for future changes:

- New API route: `src/features/<module>/api`
- New business workflow/service: `src/features/<module>/services`
- New DB access code: `src/features/<module>/repositories`
- New request/response schema: `src/features/<module>/schemas`
- New module-only helper: `src/features/<module>/core`
- Utility used by multiple modules: `src/shared`

## XBRL To SQL

Use `scripts/build_xbrl_sql.py` to parse a `tifrs-20200630` taxonomy directory together with one XBRL instance file, then generate SQL `INSERT` statements for these tables:

- `report_instance`
- `taxonomy_entry_point`
- `taxonomy_concept`
- `taxonomy_presentation`
- `taxonomy_calculation`
- `xbrl_fact`
- `field_dictionary`
- `field_concept_mapping`
- `financial_metric_value`

Example:

```bash
python3 scripts/build_xbrl_sql.py \
  --taxonomy-root /path/to/tifrs-20200630 \
  --instance /path/to/report.xbrl \
  --sql-output ./output/report_import.sql
```

### PostgreSQL XBRL parser

When `DATABASE_MODE=postgresql`, the common `scripts/build_xbrl_sql.py` command
automatically delegates to `scripts/build_xbrl_sql_postgresql.py`. The latter
can also be called directly. It reads connection settings from the database ENV
variables and generates idempotent PostgreSQL UPSERT statements.

First import, including taxonomy metadata:

```bash
venv/bin/python scripts/build_xbrl_sql_postgresql.py \
  --taxonomy-root "/path/to/tifrs-20200630" \
  --instance-dir "/path/to/financial-report-folder" \
  --sql-output output/xbrl_import_postgresql.sql \
  --load-db
```

After taxonomy data already exists in PostgreSQL:

```bash
venv/bin/python scripts/build_xbrl_sql_postgresql.py \
  --taxonomy-from-db \
  --instance "/path/to/company-report.html" \
  --sql-output output/company_report_postgresql.sql \
  --load-db
```

Omit `--load-db` to generate the SQL file without changing the database. The
PostgreSQL XBRL schema migrations V1.0 and V2.0 must exist first; normal
backend startup applies them automatically.

## 財務報表解析匯入流程

如果要把下載好的財務報表 XBRL/iXBRL 檔案匯入資料庫，主要使用 `scripts/build_xbrl_sql.py`。它會依 `DATABASE_MODE` 產生 SQLite 或 PostgreSQL 語法，並寫入 `report_instance`、`xbrl_fact`、`financial_metric_value` 等查詢報告會用到的資料表。

### 1. 準備財報檔案

把同一批要匯入的財報放在同一個資料夾中，支援副檔名：

- `.xbrl`
- `.xml`
- `.html`
- `.htm`

檔名建議維持公開資訊觀測站下載格式，例如：

```text
tifrs-fr1-m1-ci-cr-4960-2025Q1.html
tifrs-fr1-m1-ci-cr-4960-2025Q2.html
tifrs-fr1-m1-ci-cr-4960-2025Q3.html
tifrs-fr1-m1-ci-cr-4960-2025Q4.html
```

### 2. 使用既有 DB taxonomy 匯入財報

如果 `FinancialStatementXBRL.db` 已經有 taxonomy 資料，使用 `--taxonomy-from-db` 即可，不需要重新解析 taxonomy 目錄。

```bash
python3 scripts/build_xbrl_sql.py \
  --taxonomy-from-db \
  --db-path FinancialStatementXBRL.db \
  --instance-dir /path/to/financial-report-folder \
  --sql-output ./output/import_financial_reports.sql
```

這個指令會做兩件事：

- 產生 SQL 檔到 `--sql-output`
- 因為有帶 `--db-path`，會直接把 SQL 載入 `FinancialStatementXBRL.db`

匯入後會影響的主要資料表：

- `report_instance`: 每一份財報的基本資料，例如公司代碼、年度、季度、檔名、期間。
- `xbrl_fact`: 財報裡每一個 XBRL 科目的實際數值或文字，例如營收、淨利、資產、負債。
- `financial_metric_value`: 依照目前 mapping 建出的查詢用指標值，報告產生與趨勢圖會用到。

### 3. 只解析單一財報檔案

如果只要匯入一個檔案，用 `--instance`：

```bash
python3 scripts/build_xbrl_sql.py \
  --taxonomy-from-db \
  --db-path FinancialStatementXBRL.db \
  --instance /path/to/tifrs-fr1-m1-ci-cr-4960-2025Q1.html \
  --sql-output ./output/import_4960_2025Q1.sql
```

### 4. 第一次建立 taxonomy 資料

如果 DB 還沒有 taxonomy，才需要用 `--taxonomy-root` 指向 taxonomy 目錄。這會把 taxonomy metadata 與財報一起產生 SQL。

```bash
python3 scripts/build_xbrl_sql.py \
  --taxonomy-root /path/to/tifrs-20200630 \
  --instance-dir /path/to/financial-report-folder \
  --db-path FinancialStatementXBRL.db \
  --sql-output ./output/import_with_taxonomy.sql
```

### 5. 匯入後檢查

確認 `report_instance` 是否有進資料：

```bash
python3 -c "import sqlite3; con=sqlite3.connect('FinancialStatementXBRL.db'); print(con.execute(\"select report_id, company_code, year, quarter from report_instance where company_code='4960' order by year, quarter\").fetchall()); con.close()"
```

確認每季 `xbrl_fact` 筆數：

```bash
python3 -c "import sqlite3; con=sqlite3.connect('FinancialStatementXBRL.db'); print(con.execute(\"select ri.quarter, count(xf.fact_id) from report_instance ri left join xbrl_fact xf on xf.report_id=ri.report_id where ri.company_code='4960' and ri.year=2025 group by ri.quarter order by ri.quarter\").fetchall()); con.close()"
```

確認 `financial_metric_value` 筆數：

```bash
python3 -c "import sqlite3; con=sqlite3.connect('FinancialStatementXBRL.db'); print(con.execute(\"select quarter, count(*) from financial_metric_value where company_code='4960' and year=2025 group by quarter order by quarter\").fetchall()); con.close()"
```

### 6. XBRL Dictionary 與公司基本資料維護 scripts

以下四支 script 都是人工執行的維護工具，不會由 FastAPI 啟動流程或 Chatbot API 自動呼叫：

- `parse_xbrl_dictionary.py`、`build_xbrl_mapping_json.py`、`split_xbrl_dictionary.py` 只產生 JSON，不會產生 SQL 檔或修改 SQLite DB。
- `import_listed_company_profile.py` 不會產生 SQL 檔，會依 `DATABASE_MODE` 連線並執行 `INSERT ... ON CONFLICT DO UPDATE`，直接修改 `company_profile`。
- 真正會產生 XBRL SQL 檔的是 `scripts/build_xbrl_sql.py`。

#### 6.1 `parse_xbrl_dictionary.py`

目的：解析完整的 XBRL Criteria/Taxonomy 目錄，建立 Chatbot 科目比對所需的完整 Dictionary、精簡索引與解析摘要。

支援解析：

- XSD Concept 定義
- Label Linkbase
- Presentation Linkbase
- Calculation Linkbase
- Definition Linkbase（目錄模式）

建議在 XBRL Criteria 版本或原始檔更新時重新執行：

```bash
python3 scripts/parse_xbrl_dictionary.py \
  --root-dir "/path/to/XBRL Criteria tifrs-20200630" \
  --output src/features/chatbot/services/xbrl_data_dictionary_all.json \
  --compact-output src/features/chatbot/services/xbrl_account_title_compact.json \
  --summary-output src/features/chatbot/services/xbrl_dictionary_summary_all.json
```

主要輸出：

- `xbrl_data_dictionary_all.json`：完整 Concept、Label、Role、Presentation、Calculation 與 Definition 資訊。
- `xbrl_account_title_compact.json`：精簡的 Concept、中文、英文與代碼索引。
- `xbrl_dictionary_summary_all.json`：來源路徑、檔案數與 Concept 數量摘要。

也支援單組檔案模式；此模式必須同時提供 `--xsd`、`--label`、`--presentation`、`--calculation`。

#### 6.2 `build_xbrl_mapping_json.py`

目的：讀取 `parse_xbrl_dictionary.py` 產出的完整 Dictionary，整理每個 Concept 的中文、英文、Alias、報表類型、產業類型與 Presentation Path，供 Chatbot 科目名稱比對。

應在 `parse_xbrl_dictionary.py` 完成後執行：

```bash
python3 scripts/build_xbrl_mapping_json.py \
  --dictionary-json src/features/chatbot/services/xbrl_data_dictionary_all.json \
  --output src/features/chatbot/services/xbrl_mapping/concept_mapping.json \
  --summary-output src/features/chatbot/services/xbrl_mapping/summary.json \
  --taxonomy-root "/path/to/XBRL Criteria tifrs-20200630"
```

主要輸出：

- `xbrl_mapping/concept_mapping.json`：Chatbot 使用的 Concept 名稱與 Alias Mapping。
- `xbrl_mapping/summary.json`：Concept、中文、英文、Alias 與 Label Role 統計。

`--taxonomy-root` 只會記錄在 Summary 中供追溯，不會在這支 script 內重新解析 Criteria 原始檔。

#### 6.3 `split_xbrl_dictionary.py`

目的：將完整 Dictionary 依報表類型與 Taxonomy Family 拆成較小 JSON，讓 Chatbot 優先載入與公司及報表類型相關的候選科目。

應在 `parse_xbrl_dictionary.py` 完成後執行：

```bash
python3 scripts/split_xbrl_dictionary.py \
  --input src/features/chatbot/services/xbrl_data_dictionary_all.json \
  --output-dir src/features/chatbot/services/xbrl_dictionary_splits \
  --summary-output src/features/chatbot/services/xbrl_dictionary_splits/summary.json
```

主要輸出目錄：

- `xbrl_dictionary_splits/balance_sheet/`
- `xbrl_dictionary_splits/comprehensive_income_statement/`
- `xbrl_dictionary_splits/statement_of_cash_flows/`

每個報表目錄包含 `__all__.json`，以及 BSCI、SCF、IFRS 等 Family 分檔。Chatbot Runtime 會依公司實際使用的 Taxonomy Family 選擇這些檔案。

#### 6.4 `import_listed_company_profile.py`

目的：將上市公司基本資料 JSON 匯入 `company_profile`，供報告產生器查詢公司名稱、統編、產業、負責人、地址、資本額、會計師與聯絡資料。

輸入 JSON 的根節點必須是公司物件陣列，例如：

```json
[
  {
    "出表日期": "2026-01-01",
    "公司代號": "1101",
    "公司名稱": "台灣水泥股份有限公司",
    "公司簡稱": "台泥",
    "產業別": "01",
    "營利事業統一編號": "11913502"
  }
]
```

執行方式：

```bash
python3 scripts/import_listed_company_profile.py \
  /path/to/listed_company_profiles.json
```

未指定 `--db` 時，會依 `DATABASE_MODE` 使用完整的 DB ENV 設定；SQLite
預設為專案根目錄的 `FinancialStatementXBRL.db`。`--db` 僅供 SQLite
臨時覆寫檔案路徑，PostgreSQL 模式不可使用。

匯入以 `company_code` 為唯一鍵：公司已存在時更新資料，不存在時新增。這支 script 會直接修改 DB，執行前應確認 JSON 與 DB 路徑。

#### 6.5 建議使用順序

XBRL Criteria 更新時：

```text
1. parse_xbrl_dictionary.py
   ↓ 產生 xbrl_data_dictionary_all.json
2. build_xbrl_mapping_json.py
   ↓ 產生 xbrl_mapping/concept_mapping.json
3. split_xbrl_dictionary.py
   ↓ 產生 xbrl_dictionary_splits/*
4. 重新啟動後端服務
   ↓ 清除 lru_cache，讓 Runtime 載入新版 JSON
```

`build_xbrl_mapping_json.py` 與 `split_xbrl_dictionary.py` 都依賴第 1 步的完整 Dictionary，兩者彼此沒有先後相依。

上市公司基本資料更新時，獨立執行：

```text
import_listed_company_profile.py
→ 直接新增或更新 company_profile
```

公司財報 XBRL/iXBRL 匯入則使用 `scripts/build_xbrl_sql.py`，不屬於上述 Dictionary JSON 維護流程。

If you only want taxonomy SQL first, `--instance` is optional:

```bash
python3 scripts/build_xbrl_sql.py \
  --taxonomy-root /path/to/tifrs-20200630 \
  --sql-output ./output/taxonomy_only.sql
```

By default, `field_dictionary` and `field_concept_mapping` are created in `auto-concept` mode, which means each parsed concept is mapped 1:1 to an internal field. If you already have your own business field definitions, switch to `--field-mode custom` and provide a JSON file shaped like:

```json
{
  "fields": [
    {
      "field_id": "assets",
      "canonical_name": "assets",
      "zh_name": "資產總額",
      "en_name": "Assets",
      "module": "BSCI",
      "statement_type": "balance_sheet",
      "value_type": "numeric",
      "description": "Total assets"
    }
  ],
  "mappings": [
    {
      "field_id": "assets",
      "taxonomy_id": "tifrs-20200630:BSCI",
      "concept_ids": ["ifrs-full_Assets"],
      "industry_type": "CI",
      "priority": 1,
      "effective_from": "2020-06-30",
      "effective_to": null
    }
  ]
}
```
