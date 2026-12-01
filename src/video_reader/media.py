# FFmpeg extraction adapted from AI-Video-Transcriber video_processor.py.
# Apache-2.0; see THIRD_PARTY_NOTICES.md and licenses/.
from __future__ import annotations
import asyncio
import json
import math
import subprocess
from pathlib import Path
from .config import Settings
from .errors import PipelineError

async def _run(cmd: list[str], timeout: float) -> str:
    def invoke():
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                                    encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise PipelineError("media_tool_missing", f"找不到 {cmd[0]}，請安裝 FFmpeg／FFprobe") from None
        except subprocess.TimeoutExpired:
            raise PipelineError("media_timeout", f"{cmd[0]} 執行超時") from None
        if result.returncode:
            raise PipelineError("media_decode_failed", f"{cmd[0]} 無法解碼或處理媒體",
                                process_exit_code=result.returncode)
        return result.stdout
    return await asyncio.to_thread(invoke)

async def probe(path: Path) -> dict:
    raw = await _run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                      "-of", "json", str(path)], 60)
    try:
        info = json.loads(raw)
        duration = float(info.get("format", {}).get("duration", 0))
        streams = info.get("streams", [])
    except (ValueError, TypeError):
        raise PipelineError("invalid_media", "無法讀取有效媒體資料") from None
    if not math.isfinite(duration) or duration <= 0:
        raise PipelineError("invalid_duration", "視頻時長無效")
    return {"duration_seconds": duration,
            "has_audio": any(s.get("codec_type") == "audio" for s in streams),
            "has_video": any(s.get("codec_type") == "video" for s in streams),
            "format_name": info.get("format", {}).get("format_name", "")}

async def validate_video(path: Path, cfg: Settings) -> dict:
    if path.suffix.lower() not in {".mp4", ".mov"}:
        raise PipelineError("unsupported_format", "只支持 MP4、MOV 視頻")
    if not 0 < path.stat().st_size <= cfg.video_max_bytes:
        raise PipelineError("video_size_limit", "視頻為空或超過服務端文件大小上限")
    info = await probe(path)
    if not {"mov", "mp4"}.intersection(info["format_name"].split(",")):
        raise PipelineError("invalid_container", "文件內容不是有效 MP4／MOV 容器")
    if not info["has_audio"] or not info["has_video"]:
        raise PipelineError("missing_stream", "視頻須包含有效畫面及音頻軌道")
    if info["duration_seconds"] > 7200:
        raise PipelineError("video_duration_limit", "視頻超過120分鐘上限",
                            duration_seconds=info["duration_seconds"])
    if cfg.asr_max_duration_seconds and info["duration_seconds"] > cfg.asr_max_duration_seconds:
        raise PipelineError("asr_duration_limit", "視頻超過已配置的 ASR 單次時長上限；未執行切片",
                            limit_seconds=cfg.asr_max_duration_seconds)
    return info

async def extract_audio(input_path: Path, output_path: Path, cfg: Settings) -> dict:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
           "-i", str(input_path), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
           "-c:a", "libmp3lame", "-b:a", "24k", str(output_path)]
    await _run(cmd, cfg.ffmpeg_timeout_seconds)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise PipelineError("empty_audio", "FFmpeg 未生成有效音頻")
    info = await probe(output_path)
    size = output_path.stat().st_size
    if size > cfg.asr_max_audio_bytes:
        raise PipelineError("asr_file_size_limit", "完整音頻超過 ASR 單次文件上限；未調用 ASR、未切片",
                            audio_bytes=size, limit_bytes=cfg.asr_max_audio_bytes)
    return {"audio_bytes": size, "audio_duration_seconds": info["duration_seconds"],
            "audio_codec": "mp3", "bitrate_kbps": 24, "sample_rate_hz": 16000, "channels": 1}

