# DaoStore 視頻速讀後端

獨立部署的 FastAPI 服務，將手動上傳的視頻轉為完整逐字稿及內容總結。DaoStore 靜態前端另行維護，本倉庫只包含後端、測試及部署模板。

## 處理流程

視頻上傳 → FFprobe 校驗 → FFmpeg 提取 MP3 → ASR API → LLM Responses API → PostgreSQL 保存結果。

- 支持 MP4、MOV，單個視頻最長 120 分鐘。
- 多視頻獨立任務，FIFO 排隊，單 worker 順序處理；頁面關閉後繼續執行。
- 音頻使用 16 kHz、單聲道、24 kbps；提交前校驗實際大小不超過 25,000,000 bytes。
- ASR 與 LLM 使用服務端配置的 OpenAI 兼容接口，共用 `OPENAI_API_KEY`。
- PostgreSQL 持久化任務、逐字稿及總結；視頻及臨時音頻處理結束後清理。
- 已生成逐字稿時，可單獨重試失敗的總結，避免重複轉錄。
- 依服務端驗證的用戶身份隔離任務及下載；支持 Markdown、TXT、XMind 導出。

不包含企業微信自動接入、Dify、Agent、VAD、應用層音頻切片、本地 ASR 模型、OSS、RAG 或視頻問答。

## 獨立部署

需要 Docker Compose。模板使用 PostgreSQL 16、Python 3.12 及 FFmpeg：

```bash
cp deploy/backend.env.example deploy/backend.env
# 編輯 backend.env，填入密鑰、資料庫密碼、認證地址及前端來源
docker compose --env-file deploy/backend.env -f deploy/compose.yml up -d --build
```

API 只映射到主機 `127.0.0.1:8766`，由外部反向代理提供 HTTPS；資料庫不映射主機端口。正式模式必須配置 `DATABASE_URL`、`AUTH_USERINFO_URL` 及 `CORS_ORIGINS`。認證接口約定為 GET，接收平台短期 Bearer，返回 `{"data":{"userId":"..."}}`。

詳細配置、反向代理要求、資料持久化及舊資料匯入見 [部署說明](deploy/README.md)。網域需由部署者填寫。僅運行一個 API 進程及一個副本；服務使用 PostgreSQL 會話鎖避免重複消費。

## 本機運行

安裝 Python 3.11+，並將 `ffmpeg`、`ffprobe` 加入 PATH：

```bash
python -m venv .venv
# 啟用虛擬環境後執行
python -m pip install -e ".[test]"
cp .env.example .env
python -m video_reader.cli
```

Windows 可用 `Copy-Item .env.example .env`。`.env` 自行填寫，禁止提交。默認 local 模式使用本機文件存儲及本機身份，僅適用於本機開發；正式服務使用部署模板。後端倉庫不提供獨立前端頁面，可從 DaoStore 前端上傳視頻。

健康檢查：`GET /healthz`。OpenAPI：`GET /docs`。前端跨域開發需配置明確的 `CORS_ORIGINS`。

## API

| 方法及路徑 | 用途 |
| --- | --- |
| GET /api/identity | 當前已驗證用戶的唯一 ID 與顯示名稱 |
| GET /api/config | 查詢公開配置及限制 |
| POST /api/videos | multipart 文件上傳並加入隊列，字段名 `file` |
| GET /api/videos | 當前用戶的任務列表 |
| GET /api/queue | 當前用戶的排隊狀態 |
| GET /api/videos/{id} | 任務狀態 |
| GET /api/videos/{id}/result | 逐字稿、總結及思維導圖數據 |
| POST /api/videos/{id}/retry-summary | 重試失敗的總結 |
| POST /api/videos/{id}/cancel | 取消等待中的任務 |
| GET /api/videos/{id}/download/{kind} | 下載 transcript、summary、xmind 或 evidence |

正式模式的 `/api/*` 接受兩條身份鏈路：原有直連前端使用 `Authorization: Bearer <平台短期令牌>`，由 `AUTH_USERINFO_URL` 驗證；DaoStore gateway 整合同時使用 `X-API-Key: <VIDEO_READER_API_KEY>` 及 `Authorization: Bearer <目前使用者的 OME access token>`，由 `OME_USERINFO_URL` 驗證。變更請求另需 `X-Video-Reader: 1`，並通過來源校驗。

`VIDEO_READER_API_KEY` 與模型用的 `OPENAI_API_KEY` 分開配置，至少 32 個無空白 ASCII 字元，可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 產生。真值只存部署平台的服務端環境變量及調用端的服務端 secret，不能放入靜態前端、URL 或 Git。缺少／錯誤 key 均返回 401；只要配置了 key，即使 local 模式也不再允許匿名存取。

共用 API key 只識別應用，不再授予 `service:<client>` 共用帳號。只有 key、缺少或無效 OME token 都返回 401。`OME_USERINFO_URL` 預設 `https://ome-account.omenow.com/connect/userinfo`；後端驗證後以 `ome:<sub>` 隔離影片，`name` 只記為 `owner_name` 供顯示，同名用戶仍分開。拒絕信任自傳 userId／人名，身份服務故障時不回退共用帳號。有效身份快取 30 秒。原平台身份的歷史資料仍保留，不自動混合兩種身份 ID。

前端網關元資料只傳 `X-API-Key: {{VIDEO_READER_API_KEY}}` 和 `Authorization: Bearer {{OME_ACCESS_TOKEN}}`；真值在服務端注入，平台 JWT 只驗證外層網關請求。所有列表、詳情、轉寫、下載、重試、取消及排隊接口沿用同一所有權檢查。

舊共用影片不會自動指派。取得並核對目標帳號的 `/api/identity` 後，按 [部署說明](deploy/README.md) 明確遷移；不刪影片、不重新分析。

CORS 支持 `Authorization`、`X-API-Key`、`Content-Type` 和 `X-Video-Reader`；只允許配置的前端 origin，無萬用符號，不允許跨站 cookie。`GET /healthz` 可匿名查詢健康狀態，不返回 key。請勿把模型或服務 API key 交給瀏覽器。

## 驗證範圍

```bash
python -m pytest -q
```

測試涵蓋媒體校驗、FFmpeg、API 契約、隊列、錯誤清理、結果兼容及 PostgreSQL 的持久化、權限隔離、交易回滾與 worker 恢復；模型接口使用測試替身，不產生模型費用。PostgreSQL 測試需要本機 `initdb`、`pg_ctl`；缺少時會跳過。

模板保留指定的 `gpt-transcribe`、`gpt-6-luna` 模型 ID，實際可用性及模型權限需用部署帳戶確認。符合 25 MB 大小限制並不代表可完整識別兩小時；真實 120 分鐘單次 ASR 完整性、批量壓力、正式 SSO、容器構建及線上部署仍待驗證。遇到時長、大小或上下文限制時明確失敗，不自動切片或截斷。

## 來源及授權

復用來源、固定提交與修改範圍見 [源碼分析](docs/source-review.md) 及 [第三方聲明](THIRD_PARTY_NOTICES.md)，授權原文保存在 `licenses/`。此倉庫保留已復用代碼的第三方授權，不替新增代碼另行指定授權。
