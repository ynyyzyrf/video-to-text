# 第三方來源紀錄

## AI-Video-Transcriber

來源：https://github.com/wendy7756/AI-Video-Transcriber
固定提交：7f1c6197766937adc98596a2641109477a1a8ee4
授權：Apache-2.0（完整原文見 licenses/AI-Video-Transcriber-Apache-2.0.txt）。本快照未見上游 NOTICE。

- src/video_reader/llm_client.py 修改自 backend/llm_client.py：保留非空檢查及線程調用，改用 Responses API，取消自動重試，增加 incomplete／拒答／截斷失敗處理。
- src/video_reader/media.py 的 extract_audio 修改自 backend/video_processor.py 的 normalize_local_media_to_m4a：抽離 yt-dlp，改為MP3 24kbps、增加子進程逾時與媒體校驗。
- src/video_reader/server.py 的1MB循環讀取寫入改編自 backend/main.py _enqueue_upload_job；增加MOV、上傳並發限制、身份驗證及臨時媒體清理。
- src/video_reader/pipeline.py 保存原始逐字稿後再總結的流程參考 backend/main.py；並非直接複製主項目任務服務。

## whisper-transcriber

來源：https://github.com/Wojciechowski-Marcin/whisper-transcriber
固定提交：c7cc4f49e9cd58f98cc499d025465d6556312649
Copyright (c) 2026 Marcin Wojciechowski
授權：MIT（全文見 licenses/whisper-transcriber-MIT.txt）。

- src/video_reader/asr_response.py 的 TranscriptionResult 與 _parse_response 原樣摘錄自 backend/app/transcribe.py；僅抽取所需 imports 及異常類。
- src/video_reader/providers.py 的 ASRClient 修改自同文件 _post_to_upstream：服務端配置Base URL／Endpoint／模型／密鑰；使用MP3磁盤文件和JSON響應、移除diarize、增加文件大小／非空檢查及安全錯誤。

## 未納入代碼

YannSTHLM/open-transcribe 和 Gyanendra-Gupta/VideoInsight-AI 僅研究，不複製；原因見 docs/source-review.md。

新增 POC 文件不改變上述來源片段的授權。FFmpeg 是 PATH 上的外部可執行文件，本項目不分發其二進制或模型。

