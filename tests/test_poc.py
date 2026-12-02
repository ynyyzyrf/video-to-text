import asyncio
import json
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from video_reader.config import Settings
from video_reader.errors import PipelineError
from video_reader.media import extract_audio, validate_video
from video_reader.pipeline import Runner
from video_reader.providers import ASRClient, LLMClient
from video_reader.server import create_app


SUMMARY = {"title": "測試視頻摘要", "one_sentence": "討論產品測試安排。",
           "key_points": ["需測試長音頻。"], "detailed_summary": "團隊安排視頻轉錄測試。",
           "important_information": [], "action_items": [],
           "topics": [{"title": "視頻轉錄測試", "overview": "團隊安排測試。",
                       "points": [{"title": "長音頻", "details": "需測試長音頻。"}]}]}


@pytest.fixture
def cfg(tmp_path):
    return Settings(api_key="test-key", data_dir=tmp_path / "data")


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "測試視頻.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=2:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


class FakeASR:
    def __init__(self, cfg=None):
        self.calls = 0

    async def transcribe(self, path):
        self.calls += 1
        assert path.is_file()
        return {"text": "討論產品測試安排，需要測試長音頻。", "segments": []}, {"usage": None}


class FakeLLM:
    def __init__(self, cfg=None, fail=False):
        self.calls, self.fail = 0, fail

    async def summarize(self, text):
        self.calls += 1
        if self.fail:
            raise PipelineError("llm_timeout", "測試用總結超時")
        return SUMMARY, {"usage": None}


def test_real_ffmpeg_extracts_entire_audio(video, cfg, tmp_path):
    info = asyncio.run(validate_video(video, cfg))
    audio = tmp_path / "audio.mp3"
    result = asyncio.run(extract_audio(video, audio, cfg))
    assert abs(info["duration_seconds"] - result["audio_duration_seconds"]) < 1
    assert 0 < result["audio_bytes"] < 25000000
    assert video.exists()


def test_ffmpeg_size_gate(video, cfg, tmp_path):
    with pytest.raises(PipelineError, match="單次文件上限") as err:
        asyncio.run(extract_audio(video, tmp_path / "audio.mp3", replace(cfg, asr_max_audio_bytes=1)))
    assert err.value.code == "asr_file_size_limit"


def test_video_duration_and_missing_audio(monkeypatch, video, cfg):
    import video_reader.media as media
    async def long_probe(path):
        return {"duration_seconds": 7200.01, "has_audio": True, "has_video": True,
                "format_name": "mov,mp4"}
    monkeypatch.setattr(media, "probe", long_probe)
    with pytest.raises(PipelineError) as err:
        asyncio.run(validate_video(video, cfg))
    assert err.value.code == "video_duration_limit"
    async def silent_probe(path):
        return {"duration_seconds": 60, "has_audio": False, "has_video": True,
                "format_name": "mov,mp4"}
    monkeypatch.setattr(media, "probe", silent_probe)
    with pytest.raises(PipelineError) as err:
        asyncio.run(validate_video(video, cfg))
    assert err.value.code == "missing_stream"


def test_asr_one_multipart_request(cfg, tmp_path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"fake-test-audio")
    requests = []
    def handler(request):
        requests.append(request)
        assert request.url.path == "/v1/audio/transcriptions"
        body = request.read()
        assert b"gpt-transcribe" in body and b"fake-test-audio" in body
        assert b"vad" not in body and b"chunk" not in body
        assert request.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(200, json={"text": "完整測試文字", "languages": [{"code": "zh"}]},
                              headers={"x-request-id": "asr-test"})
    result, meta = asyncio.run(ASRClient(cfg, httpx.MockTransport(handler)).transcribe(audio))
    assert result["text"] == "完整測試文字" and meta["request_id"] == "asr-test"
    assert len(requests) == 1


def test_asr_oversized_never_posts(cfg, tmp_path):
    path = tmp_path / "large.mp3"
    with path.open("wb") as f:
        f.truncate(25000001)
    def forbidden(request):
        pytest.fail("Oversized audio must not be uploaded")
    with pytest.raises(PipelineError) as err:
        asyncio.run(ASRClient(cfg, httpx.MockTransport(forbidden)).transcribe(path))
    assert err.value.code == "asr_file_size_limit"


@pytest.mark.parametrize("status,payload,code", [
    (200, {"text": ""}, "asr_empty"),
    (200, {"text": "部分", "status": "incomplete"}, "asr_incomplete"),
    (400, {"error": {"message": "duration exceeds limit test-key sk-example", "code": "audio_too_long"}}, "asr_http_error"),
])
def test_asr_errors_are_explicit_and_redacted(cfg, tmp_path, status, payload, code):
    path = tmp_path / "audio.mp3"
    path.write_bytes(b"fake")
    count = []
    def handler(request):
        count.append(1)
        return httpx.Response(status, json=payload, headers={"x-request-id": "test"})
    with pytest.raises(PipelineError) as err:
        asyncio.run(ASRClient(cfg, httpx.MockTransport(handler)).transcribe(path))
    assert err.value.code == code and len(count) == 1
    assert "test-key" not in str(err.value) and "sk-example" not in str(err.value)


def test_asr_timeout_not_retried(cfg, tmp_path):
    path = tmp_path / "audio.mp3"
    path.write_bytes(b"fake")
    calls = []
    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("test", request=request)
    with pytest.raises(PipelineError) as err:
        asyncio.run(ASRClient(cfg, httpx.MockTransport(handler)).transcribe(path))
    assert err.value.code == "asr_timeout" and len(calls) == 1


def test_responses_api_wire_contract(cfg):
    requests = []
    def handler(request):
        requests.append(request)
        body = json.loads(request.read())
        assert request.url.path == "/v1/responses"
        assert body["model"] == "gpt-6-luna"
        assert json.loads(body["input"]) == {"transcript": "原始逐字稿"}
        assert body["store"] is False and "tools" not in body
        assert body["text"]["format"]["type"] == "json_schema"
        return httpx.Response(200, json={"id": "resp_test", "object": "response", "created_at": 0,
            "model": cfg.llm_model, "status": "completed", "usage": None,
            "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(SUMMARY), "annotations": []}]}]})
    with openai.OpenAI(api_key=cfg.api_key, base_url=cfg.base_url, max_retries=0,
                       http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        summary, meta = asyncio.run(LLMClient(cfg, client).summarize("原始逐字稿"))
    assert summary == SUMMARY and len(requests) == 1


@pytest.mark.parametrize("status,text,code", [
    ("incomplete", '{"title":"partial"}', "llm_incomplete"),
    ("completed", "", "llm_empty"),
    ("completed", "not-json", "llm_invalid_json"),
    ("completed", "{}", "llm_invalid_schema"),
])
def test_llm_does_not_accept_partial_output(cfg, status, text, code):
    response = SimpleNamespace(status=status, id="test", output_text=text,
                               incomplete_details=SimpleNamespace(reason="max_output_tokens"))
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: response))
    with pytest.raises(PipelineError) as err:
        asyncio.run(LLMClient(cfg, client).summarize("逐字稿"))
    assert err.value.code == code


def test_short_summary_accepts_schema_valid_empty_topics(cfg):
    summary = {**SUMMARY, 'topics': [], 'action_items': ['核對交接照片。']}
    response = SimpleNamespace(status='completed', id='short', output_text=json.dumps(summary), usage=None)
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: response))
    result, _ = asyncio.run(LLMClient(cfg, client).summarize('核對交接照片。'))
    assert result == summary
    assert result['topics'] == []
    from video_reader.summary_model import normalize_summary
    assert normalize_summary(result)['topics'][0]['overview'] == summary['detailed_summary']


def test_failure_retry_reuses_transcript_and_cleans_media(video, cfg):
    asr, llm = FakeASR(), FakeLLM(fail=True)
    r = Runner(cfg, asr, llm)
    state = r.create(video.name)
    failed = asyncio.run(r.run(state["id"], video))
    assert failed["stage"] == "failed" and failed["transcript_available"]
    assert failed["temporary_media_cleaned"] and video.exists()
    assert not (r.directory(state["id"]) / "media").exists()
    llm.fail = False
    done = asyncio.run(r.run(state["id"]))
    assert done["stage"] == "completed" and asr.calls == 1 and llm.calls == 2
    assert done["coverage"] == "unverified" and done["long_audio_acceptance"] == "pending"


def test_recovery_marks_interrupted_and_cleans_owned_media(cfg):
    r = Runner(cfg)
    state = r.create("會議視頻.mp4")
    (r.directory(state["id"]) / "media" / "video.mp4").write_bytes(b"fake")
    r.update(state["id"], stage="transcribing")
    r.recover()
    state = r.get(state["id"])
    assert state["error"]["code"] == "service_restarted"
    assert state["stage"] == "failed" and state["temporary_media_cleaned"]


def test_upload_web_flow_with_fake_providers(monkeypatch, cfg, video):
    import video_reader.pipeline as pipeline
    monkeypatch.setattr(pipeline, "ASRClient", FakeASR)
    monkeypatch.setattr(pipeline, "LLMClient", FakeLLM)
    with TestClient(create_app(lambda: cfg)) as client:
        config = client.get("/api/config").json()
        assert config["key_configured"] and "test-key" not in json.dumps(config)
        with video.open("rb") as f:
            resp = client.post("/api/videos", files={"file": (video.name, f, "video/mp4")},
                               headers={"X-Video-Reader": "1"})
        assert resp.status_code == 202
        job_id = resp.json()["id"]
        for _ in range(150):
            state = client.get(f"/api/videos/{job_id}").json()
            if state["stage"] in {"completed", "failed"}:
                break
            time.sleep(.05)
        assert state["stage"] == "completed", state
        result = client.get(f"/api/videos/{job_id}/result").json()
        assert result["transcript"] and result["summary"]
        assert result["summary_data"]["topics"] == SUMMARY["topics"]
        assert result["mindmap"]["title"] == SUMMARY["title"]
        export = client.get(f"/api/videos/{job_id}/download/xmind")
        assert export.status_code == 200 and export.content.startswith(b"PK")
        assert client.get(f"/api/videos/{job_id}").json()["llm_requests"] == 1
        assert client.get(f"/api/videos/{job_id}/download/transcript").status_code == 200
        assert client.get(f"/api/videos/{job_id}/download/evidence").json()["asr_requests"] == 1
        assert client.get("/api/videos/invalid").status_code == 404
        assert client.post("/api/videos", files={"file": ("x.mp4", b"fake")}).status_code == 403
        assert client.post("/api/videos", files={"file": ("x.mp4", b"fake")},
            headers={"X-Video-Reader": "1", "Origin": "https://evil.example"}).status_code == 403


def test_missing_config_never_creates_job(cfg):
    cfg = replace(cfg, api_key="")
    with TestClient(create_app(lambda: cfg)) as client:
        resp = client.post("/api/videos", files={"file": ("test.mp4", b"fake")},
                           headers={"X-Video-Reader": "1"})
        assert resp.status_code == 503
        assert client.get("/api/videos").json() == []
