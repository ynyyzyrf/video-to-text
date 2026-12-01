# 視頻速讀源碼分析

以下記錄以研究時固定的上游提交為準，並非對上游最新版本的評估。詳細文件及 blob SHA 見 [來源快照](upstream-sources.json)。

## 項目選擇

| 項目與固定提交 | 結構及依賴 | 授權與採用方式 |
| --- | --- | --- |
| [AI-Video-Transcriber](https://github.com/wendy7756/AI-Video-Transcriber/tree/7f1c6197766937adc98596a2641109477a1a8ee4) | FastAPI、OpenAI SDK；backend 媒體、轉錄、總結模塊；另含 faster-whisper、yt-dlp | Apache-2.0；改造媒體提取、流式文件寫入及 LLM 調用片段，未採用本地模型及下載器 |
| [whisper-transcriber](https://github.com/Wojciechowski-Marcin/whisper-transcriber/tree/c7cc4f49e9cd58f98cc499d025465d6556312649) | Python/FastAPI/httpx 後端及 React/Vite 前端 | MIT；復用 ASR 響應解析，改造 multipart 請求 |
| [open-transcribe](https://github.com/YannSTHLM/open-transcribe/tree/95ce0207326228331d45326baa6e50f931ef3121) | FastAPI、SQLAlchemy、faster-whisper、React/Vite | 該提交未見 LICENSE；僅研究，未複製代碼 |
| [VideoInsight-AI](https://github.com/Gyanendra-Gupta/VideoInsight-AI/tree/1f2e35d7f5c4f79eade091f995bde04409207eaf) | Whisper/Torch、Sarvam、LangChain/Gemini、Chroma | 該提交未見 LICENSE；包含切片、本地模型及 RAG，僅研究，未複製代碼 |

## 模塊清單

| 分類 | 模塊 | 本項目實現 |
| --- | --- | --- |
| 直接復用片段 | whisper-transcriber 的 TranscriptionResult、響應解析 | `asr_response.py`；保留來源及 MIT 授權 |
| 修改復用 | AI-Video-Transcriber 的 FFmpeg 提取模式 | `media.py`；MP3、16 kHz、單聲道、24 kbps，增加校驗與超時 |
| 修改復用 | AI-Video-Transcriber 的 LLM 線程調用 | `llm_client.py`；Responses API，非空、拒答及截斷檢查，取消自動重試 |
| 修改復用 | whisper-transcriber 的 HTTP multipart ASR 調用 | `providers.py`；服務端配置，整段一次請求，大小及安全錯誤處理 |
| 修改復用 | AI-Video-Transcriber 的循環文件寫入 | `server.py`；1 MB 讀寫，上傳並發限制，來源及身份驗證 |
| 新增 | 任務管理 | `task_queue.py`、`worker_service.py`；FIFO、單 worker、恢復等待任務、持鎖監測；中斷模型調用不自動重放 |
| 新增 | 持久化 | `storage.py`；PostgreSQL JSONB 任務及結果文本，同一交易保存階段結果和可用狀態 |
| 新增 | 用戶隔離 | `auth.py`；服務端驗證平台令牌，所有任務及下載校驗所有者 |
| 新增 | 結果及導出 | `summary_model.py`；結構化總結、僅核心論點的導圖及 XMind 文件 |
| 新增 | 部署及資料匯入 | `deploy/`、`migrate.py`；PostgreSQL、臨時磁盤、顯式所有者匯入 |

上游整包不能直接滿足本需求：主項目依賴本地 ASR/VAD，部分候選使用音頻切片、全文件讀入內存或缺少用戶隔離。因此只保留符合範圍及明確授權的片段，其餘在現有基礎上補齊。

兩小時音頻按 24 kbps 計算約 21.6 MB，仍須以實際文件大小及供應商響應為準。真實兩小時完整識別尚未驗收；本應用不使用音頻切片、不截斷輸入。第三方授權原文及修改說明見 [第三方聲明](../THIRD_PARTY_NOTICES.md)。
