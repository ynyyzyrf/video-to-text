from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]

@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)
    service_api_key: str = field(default="", repr=False)
    service_client_id: str = 'default'
    database_url: str = field(default="", repr=False)
    environment: str = "local"
    auth_userinfo_url: str = ""
    ome_userinfo_url: str = "https://ome-account.omenow.com/connect/userinfo"
    cors_origins: tuple[str, ...] = ()
    base_url: str = "https://api.openai.com/v1"
    asr_model: str = "gpt-transcribe"
    asr_endpoint: str = "/audio/transcriptions"
    llm_model: str = "gpt-6-luna"
    llm_endpoint: str = "/responses"
    asr_max_audio_bytes: int = 25_000_000
    asr_max_duration_seconds: float = 0
    asr_timeout_seconds: float = 3600
    llm_timeout_seconds: float = 600
    llm_context_tokens: int = 1_050_000
    llm_output_tokens: int = 8192
    video_max_bytes: int = 5 * 1024**3
    ffmpeg_timeout_seconds: float = 1800
    queue_max_pending: int = 20
    max_concurrent_uploads: int = 2
    data_dir: Path = ROOT / "data"

    @classmethod
    def load(cls, env_path: Path | None = None) -> Settings:
        values = {**dotenv_values(env_path or ROOT / ".env"), **os.environ}
        def get(name, default):
            return values.get(name) or default
        data = Path(get("DATA_DIR", str(ROOT / "data")))
        if not data.is_absolute():
            data = ROOT / data
        cfg = cls(
            api_key=get("OPENAI_API_KEY", ""),
            service_api_key=get("VIDEO_READER_API_KEY", ""),
            service_client_id=get("VIDEO_READER_CLIENT_ID", "default"),
            database_url=get("DATABASE_URL", ""),
            environment=get("APP_ENV", "local"),
            auth_userinfo_url=get("AUTH_USERINFO_URL", ""),
            ome_userinfo_url=get("OME_USERINFO_URL", "https://ome-account.omenow.com/connect/userinfo"),
            cors_origins=tuple(x.strip() for x in get("CORS_ORIGINS", "").split(',') if x.strip()),
            base_url=get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            asr_model=get("ASR_MODEL", "gpt-transcribe"),
            asr_endpoint=get("ASR_ENDPOINT", "/audio/transcriptions"),
            llm_model=get("LLM_MODEL", "gpt-6-luna"),
            llm_endpoint=get("LLM_ENDPOINT", "/responses"),
            asr_max_audio_bytes=int(get("ASR_MAX_AUDIO_BYTES", 25_000_000)),
            asr_max_duration_seconds=float(get("ASR_MAX_DURATION_SECONDS", 0)),
            asr_timeout_seconds=float(get("ASR_TIMEOUT_SECONDS", 3600)),
            llm_timeout_seconds=float(get("LLM_TIMEOUT_SECONDS", 600)),
            llm_context_tokens=int(get("LLM_CONTEXT_TOKENS", 1_050_000)),
            llm_output_tokens=int(get("LLM_OUTPUT_TOKENS", 8192)),
            video_max_bytes=int(get("VIDEO_MAX_BYTES", 5 * 1024**3)),
            ffmpeg_timeout_seconds=float(get("FFMPEG_TIMEOUT_SECONDS", 1800)),
            queue_max_pending=int(get("QUEUE_MAX_PENDING", 20)),
            max_concurrent_uploads=int(get('MAX_CONCURRENT_UPLOADS',2)),
            data_dir=data.resolve())
        url = urlsplit(cfg.base_url)
        if cfg.environment not in {"local", "production"}:
            raise ValueError("APP_ENV 必須是local或production")
        if cfg.environment == 'production' and (not cfg.database_url or not (cfg.auth_userinfo_url or cfg.service_api_key) or not cfg.cors_origins):
            raise ValueError("正式服務必須配置DATABASE_URL、身份驗證及CORS_ORIGINS")
        if cfg.service_api_key and (len(cfg.service_api_key) < 32 or not cfg.service_api_key.isascii() or any(c.isspace() for c in cfg.service_api_key)):
            raise ValueError("VIDEO_READER_API_KEY 至少32個無空白ASCII字元")
        if not cfg.service_client_id or len(cfg.service_client_id) > 64 or not all(c in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in cfg.service_client_id):
            raise ValueError("VIDEO_READER_CLIENT_ID 只接受字母、數字、連字號及底線")
        for userinfo_url in (cfg.auth_userinfo_url, cfg.ome_userinfo_url):
            if not userinfo_url:
                continue
            auth_url = urlsplit(userinfo_url)
            if auth_url.scheme != 'https' or not auth_url.hostname or auth_url.username or auth_url.password or auth_url.query or auth_url.fragment:
                raise ValueError("身份驗證接口必須是無憑據的HTTPS地址")
        for origin in cfg.cors_origins:
            value = urlsplit(origin)
            if origin == '*' or value.path or value.query or value.fragment or value.username or value.password or not value.hostname:
                raise ValueError("CORS_ORIGINS 必須是明確來源，不含路徑或萬用符號")
            if value.scheme != 'https' and not (cfg.environment == 'local' and value.scheme == 'http' and value.hostname in {'localhost','127.0.0.1'}):
                raise ValueError("正式CORS來源必須使用HTTPS")
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("OPENAI_BASE_URL 必須是無憑據的 HTTPS 地址")
        if cfg.asr_endpoint != "/audio/transcriptions" or cfg.llm_endpoint != "/responses":
            raise ValueError("此 POC 僅支持 /audio/transcriptions 及 /responses")
        for n in (cfg.asr_max_audio_bytes, cfg.video_max_bytes, cfg.asr_timeout_seconds,
                  cfg.llm_timeout_seconds, cfg.ffmpeg_timeout_seconds, cfg.llm_output_tokens,
                  cfg.queue_max_pending,cfg.max_concurrent_uploads):
            if n <= 0:
                raise ValueError("大小、逾時及輸出限制必須大於0")
        if cfg.asr_max_audio_bytes > 25_000_000 or cfg.asr_max_duration_seconds < 0:
            raise ValueError("OpenAI 音頻上限不得高於25,000,000 bytes，時長限制不得為負")
        if cfg.llm_context_tokens <= cfg.llm_output_tokens + 4096:
            raise ValueError("LLM 上下文預算不足")
        return cfg

    def require_key(self):
        if not self.api_key or self.api_key.startswith("你的"):
            raise ValueError("請在項目根目錄 .env 填寫 OPENAI_API_KEY，再提交視頻")

