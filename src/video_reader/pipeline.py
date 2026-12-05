from __future__ import annotations
import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from .config import Settings
from .errors import PipelineError
from .media import validate_video, extract_audio
from .providers import ASRClient, LLMClient
from .storage import create_store

def write_json(path: Path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)

def markdown(summary: dict) -> str:
    blocks = [f"# {summary['title']}", summary["one_sentence"]]
    for heading, key in [("核心觀點", "key_points"), ("詳細內容", "detailed_summary"),
                         ("重要信息及數據", "important_information"), ("行動事項", "action_items")]:
        value = summary[key]
        body = "\n".join(f"- {x}" for x in value) if isinstance(value, list) else value
        blocks.extend([f"## {heading}", body or "未提及"])
        if key == "detailed_summary":
            for topic in summary.get("topics", []):
                blocks.extend([f"### {topic['title']}", topic["overview"]])
                for point in topic["points"]:
                    blocks.extend([f"#### {point['title']}", point["details"]])
    return "\n\n".join(blocks) + "\n"

class Runner:
    """One video's processing pipeline; TaskQueue handles scheduling."""
    def __init__(self, cfg: Settings, asr=None, llm=None):
        self.cfg = cfg
        self.root = cfg.data_dir
        self.root.mkdir(parents=True, exist_ok=True)
        self.store = create_store(cfg)
        self.asr = asr or ASRClient(cfg)
        self.llm = llm or LLMClient(cfg)

    def directory(self, job_id: str) -> Path:
        if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
            raise ValueError("無效任務 ID")
        return self.root / job_id

    def create(self, filename: str, owner_id: str = "local", owner_name: str = "") -> dict:
        job_id = uuid.uuid4().hex
        folder = self.directory(job_id)
        (folder / "media").mkdir(parents=True)
        state = {"id": job_id, "filename": filename, "owner_id": owner_id, "stage": "uploading",
                 "created_at": time.time(), "updated_at": time.time(), "asr_requests": 0,
                 "llm_requests": 0, "transcript_available": False, "summary_available": False,
                 "coverage": "unverified", "long_audio_acceptance": "pending",
                 "timings_seconds": {}, "temporary_media_cleaned": False}
        if owner_name:
            state['owner_name'] = owner_name
        self.store.create(state)
        return state

    def get(self, job_id: str) -> dict:
        self.directory(job_id)  # Validate before touching either storage adapter.
        return self.store.get(job_id)

    def update(self, job_id: str, **fields) -> dict:
        self.directory(job_id)
        return self.store.update(job_id, {**fields, "updated_at": time.time()})

    def cleanup(self, job_id: str):
        folder = self.directory(job_id) / "media"
        if folder.exists():
            shutil.rmtree(folder)
        self.update(job_id, temporary_media_cleaned=True)

    def recover(self):
        waiting = []
        for state in self.store.list():
                folder = self.directory(state['id'])
                if state["stage"] == "queued":
                    video = folder / "media" / ("video" + Path(state["filename"]).suffix.lower())
                    if state["transcript_available"] or video.is_file():
                        waiting.append(state)
                        continue
                if state["stage"] not in {"completed", "failed", "cancelled"}:
                    self.update(folder.name, stage="failed", failed_stage=state["stage"],
                        error={"code": "service_restarted", "message": "服務已重啟；有逐字稿可重試總結，否則重新上傳"})
                    self.cleanup(folder.name)
                elif (folder / "media").exists():
                    self.cleanup(folder.name)
        return [s["id"] for s in sorted(waiting, key=lambda s: (s.get("queued_at", s["created_at"]), s["id"]))]

    async def run(self, job_id: str, video: Path | None = None):
        folder = self.directory(job_id)
        stage = "validating"
        started = time.monotonic()
        timings = self.get(job_id).get("timings_seconds", {})
        try:
            if not self.get(job_id)["transcript_available"]:
                self.update(job_id, stage=stage, error=None)
                info = await validate_video(video, self.cfg)
                self.update(job_id, **info, video_bytes=video.stat().st_size)
                stage = "extracting"
                self.update(job_id, stage=stage)
                t = time.monotonic()
                audio = folder / "media" / "audio.mp3"
                audio_info = await extract_audio(video, audio, self.cfg)
                if abs(audio_info["audio_duration_seconds"] - info["duration_seconds"]) > 1:
                    raise PipelineError("audio_duration_mismatch", "音頻與原視頻時長不一致；未調用 ASR")
                timings["ffmpeg"] = round(time.monotonic() - t, 3)
                self.update(job_id, **audio_info, timings_seconds=timings)
                stage = "transcribing"
                self.update(job_id, stage=stage, asr_requests=self.get(job_id)["asr_requests"] + 1)
                t = time.monotonic()
                transcript, meta = await self.asr.transcribe(audio)
                if not transcript["text"].strip():
                    raise PipelineError("asr_empty", "ASR 未返回逐字稿")
                timings["asr"] = round(time.monotonic() - t, 3)
                self.store.save_stage(job_id, {'transcript.txt':transcript['text'],
                    'transcript.json':json.dumps(transcript,ensure_ascii=False)},
                    {'transcript_available':True,'asr_metadata':meta,'transcript_characters':len(transcript['text']),
                     'timings_seconds':timings,'updated_at':time.time()})
                # Once transcript is durable, all media can be removed even if LLM later fails.
                self.cleanup(job_id)
            stage = "summarizing"
            self.update(job_id, stage=stage, error=None, llm_requests=self.get(job_id)["llm_requests"] + 1)
            text = self.store.read_artifact(job_id, "transcript.txt")
            t = time.monotonic()
            summary, meta = await self.llm.summarize(text)
            timings["llm"] = round(time.monotonic() - t, 3)
            timings["last_attempt_total"] = round(time.monotonic() - started, 3)
            self.store.save_stage(job_id, {'summary.json':json.dumps(summary,ensure_ascii=False),'summary.md':markdown(summary)},
                {'stage':'completed','summary_available':True,'llm_metadata':meta,'timings_seconds':timings,
                 'error':None,'updated_at':time.time()})
        except PipelineError as exc:
            self.update(job_id, stage="failed", failed_stage=stage, error=exc.as_dict())
        except Exception:
            # Unknown exception strings can contain credentials / input data; do not persist them.
            self.update(job_id, stage="failed", failed_stage=stage,
                        error={"code": "internal_error", "message": "處理發生非預期錯誤，請檢查本機環境"})
        finally:
            self.cleanup(job_id)
        return self.get(job_id)

