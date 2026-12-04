# 獨立後端部署

前端位於 DaoStore `287-videototext` 分支 `apps/video-reader/`，只產出靜態 `dist/`；本目錄的API／FFmpeg／PostgreSQL獨立部署。正式網域尚未配置，本模板沒有發布任何公共服務。

## 設置

```bash
cp deploy/backend.env.example deploy/backend.env
# 在服務器上用編輯器填入模型密鑰、資料庫密碼、平台認證地址及允許來源
docker compose --env-file deploy/backend.env -f deploy/compose.yml up -d --build
```

`DATABASE_URL` 的密碼必須URL編碼，解碼後與 `POSTGRES_PASSWORD` 一致。模型地址／模型ID和API密鑰均只放後端，`backend.env` 不提交。

API預設只綁主機 `127.0.0.1:8766`，資料庫不映射主機端口。由現有反向代理為API網域提供HTTPS，允許最大5GiB請求並關閉上傳緩衝／將請求超時設至至少3600秒。前端上傳後即輪詢任務狀態，頁面關閉不影響已提交任務。

正式模式必須配置 `DATABASE_URL`、`CORS_ORIGINS` 及身份驗證。原直連前端使用 `AUTH_USERINFO_URL`（DaoStore `GET /api/v1/auth/me`，返回 `data.userId`）。經 DaoStore gateway 的請求同時需要服務 API key 及服務端注入的 OME token，由 `OME_USERINFO_URL`（預設 `https://ome-account.omenow.com/connect/userinfo`）驗證 `sub`。身份查詢最多緩存 30 秒，故障時拒絕存取；不信任前端自行傳入的 userId 或人名。

`CORS_ORIGINS` 是靜態前端的實際origin，不能帶路徑或尾斜線，不能用 `*`。本機跨域測試可在local環境設定 `http://127.0.0.1:5178`；正式模式僅接受HTTPS。

## 資料與運行

- `video_reader_jobs`：用戶所有權、持久化任務狀態、請求次數及處理紀錄。
- `video_reader_artifacts`：完整逐字稿、ASR原始JSON、總結JSON和Markdown；不依賴容器本地文本文件。
- `temporary_media` 卷：等待處理的視頻與FFmpeg臨時音頻，成功及失敗後清理；`postgres_data` 卷持久化資料庫。
- 一個API進程、一個順序worker。PostgreSQL會話 advisory lock 禁止第二個進程同時恢復或消費隊列；不要使用多worker或多副本。模型中斷不自動重放已計費請求，已有逐字稿可單獨重試總結。 持鎖會話每2秒探測；失聯或worker退出時停止接收工作、健康檢查報503，監督程序重新連線、取鎖並恢復等待任務。
- 健康檢查 `GET /healthz` 驗證資料庫連線，不輸出憑據。資料庫備份使用既有pg_dump／運維策略；刪除卷會刪資料，不在更新流程中執行 `down -v`。

每個模型階段的結果及可用狀態以單一PostgreSQL交易提交。multipart解析前已限制同時最多2個上傳並累計實際body大小；spool亦位於臨時卷。反代仍須設容量及超時。

## 前端配置

在前端app目錄執行 `pnpm configure-backend https://實際API網域`，同步更新可提交的 `src/config/backend.json` 及 `daostore.app.json` 的 `egress`。將兩個文件隨287分支提交，TeamCity便可按同一SHA取得公開地址與CSP；不要依賴被Git忽略的 `.env.local` 作正式配置。後端 `CORS_ORIGINS` 同時允許前端origin。前端只把平台簽發的短期Bearer交給自有API；簽發失敗時拒絕傳送宿主bootstrap憑據。

## 舊本機結果

保留原 `data/` 及 `.env`。先備份並確認無處理中的任務，配置目標PostgreSQL後，按實際擁有者執行：

```bash
python -m video_reader.migrate --owner-id 實際DaoStore用戶ID
```

匯入只複製終態任務及結果，不刪原文件，不重新調用模型。原本無用戶身份的本機紀錄不會自動指派給任何正式用戶。

## 舊共用帳號影片歸屬

新版不再接受只有 API key 的共用服務身份。先配合前端改用 `{{OME_ACCESS_TOKEN}}`，並以目標登入者經網關查詢 `GET /api/identity`，核對唯一 ID 和名稱。使用者已指定既有共用影片歸 MAG.H，但不能以名稱猜測 OME sub。

在正式服務容器執行以下命令，預設只預覽清單；核對後加 `--apply`。必須填上實際驗證過的 `ome:<sub>`：

```bash
python -m video_reader.reassign_owner --from-owner service:default --to-owner 'ome:VERIFIED_SUB' --display-name 'MAG.H'
python -m video_reader.reassign_owner --from-owner service:default --to-owner 'ome:VERIFIED_SUB' --display-name 'MAG.H' --apply
```

單一交易同步更新資料庫所有者及 state JSON，保留 job ID、轉寫、總結和其他用戶資料。每筆 state 保存 `ownership_migration.from_owner_id` 和時間作稽核；重跑不重複遷移。不可把平台 `usr_...` ID 當作 OME sub。身份與舊片遷移需正式登入聯調後確認；52 項後端測試已通過，含真實本機 PostgreSQL 的同名用戶隔離及遷移測試。
