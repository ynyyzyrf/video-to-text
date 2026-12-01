import asyncio
import threading
import time
from dataclasses import replace

from fastapi.testclient import TestClient

from video_reader.config import Settings
from video_reader.pipeline import Runner
from video_reader.server import create_app

HEADERS = {"X-Video-Reader": "1"}


def wait_for(client, job_id, stages):
    for _ in range(200):
        state = client.get(f"/api/videos/{job_id}").json()
        if state["stage"] in stages:
            return state
        time.sleep(.02)
    raise AssertionError(state)


def submit(client, name):
    return client.post("/api/videos", files={"file": (name, b"test-video")}, headers=HEADERS)


def test_fifo_queue_is_serial_and_continues_after_failure(monkeypatch, tmp_path):
    cfg = Settings(api_key="test-key", data_dir=tmp_path)
    gate = threading.Event()
    started = []
    async def process(self, job_id, video=None):
        started.append(job_id)
        self.update(job_id, stage="transcribing")
        if len(started) == 1:
            while not gate.is_set():
                await asyncio.sleep(.01)
            raise RuntimeError("simulated task failure")
        self.update(job_id, stage="completed")
        self.cleanup(job_id)
    monkeypatch.setattr(Runner, "run", process)
    try:
        with TestClient(create_app(lambda: cfg)) as client:
            a = submit(client, "第一個視頻.mp4")
            assert a.status_code == 202
            a = a.json()["id"]
            wait_for(client, a, {"transcribing"})
            b, c = submit(client, "第二個視頻.mp4"), submit(client, "第三個視頻.mov")
            assert b.status_code == 202 and c.status_code == 202
            b, c = b.json()["id"], c.json()["id"]
            assert client.get(f"/api/videos/{b}").json()["queue_position"] == 1
            assert client.get(f"/api/videos/{c}").json()["queue_position"] == 2
            assert started == [a]
            gate.set()
            assert wait_for(client, a, {"failed"})["stage"] == "failed"
            assert wait_for(client, c, {"completed"})["stage"] == "completed"
            assert started == [a, b, c]
    finally:
        gate.set()


def test_waiting_jobs_survive_restart_in_fifo_order(monkeypatch, tmp_path):
    cfg = Settings(api_key="test-key", data_dir=tmp_path)
    r = Runner(cfg)
    ids = []
    for index in range(2):
        state = r.create(f"排隊視頻{index}.mp4")
        ids.append(state["id"])
        (r.directory(state["id"]) / "media" / "video.mp4").write_bytes(b"test")
        r.update(state["id"], stage="queued", queued_at=index + 1)
    started = []
    async def process(self, job_id, video=None):
        assert video.is_file()
        started.append(job_id)
        self.update(job_id, stage="completed")
        self.cleanup(job_id)
    monkeypatch.setattr(Runner, "run", process)
    with TestClient(create_app(lambda: cfg)) as client:
        wait_for(client, ids[-1], {"completed"})
        assert started == ids


def test_cancel_waiting_job_never_calls_processor(monkeypatch, tmp_path):
    cfg = Settings(api_key="test-key", data_dir=tmp_path)
    gate = threading.Event()
    started = []
    async def process(self, job_id, video=None):
        started.append(job_id)
        self.update(job_id, stage="transcribing")
        while not gate.is_set():
            await asyncio.sleep(.01)
        self.update(job_id, stage="completed")
        self.cleanup(job_id)
    monkeypatch.setattr(Runner, "run", process)
    try:
        with TestClient(create_app(lambda: cfg)) as client:
            a = submit(client, "正在處理.mp4").json()["id"]
            wait_for(client, a, {"transcribing"})
            b = submit(client, "等待處理.mp4")
            assert b.status_code == 202
            b = b.json()["id"]
            resp = client.post(f"/api/videos/{b}/cancel", headers=HEADERS)
            assert resp.status_code == 200 and resp.json()["stage"] == "cancelled"
            assert not (Runner(cfg).directory(b) / "media").exists()
            gate.set()
            wait_for(client, a, {"completed"})
            assert started == [a]
            assert client.post(f"/api/videos/{a}/cancel", headers=HEADERS).status_code == 409
    finally:
        gate.set()


def test_retry_summary_joins_fifo_without_duplicate_job(monkeypatch, tmp_path):
    cfg = Settings(api_key="test-key", data_dir=tmp_path)
    gate = threading.Event()
    seen = []
    r = Runner(cfg)
    failed = r.create("總結重試.mp4")["id"]
    (r.directory(failed) / "transcript.txt").write_text("已有逐字稿", encoding="utf-8")
    r.update(failed, stage="failed", transcript_available=True, asr_requests=1)
    r.cleanup(failed)
    async def process(self, job_id, video=None):
        seen.append((job_id, video))
        self.update(job_id, stage="transcribing" if video else "summarizing")
        if video:
            while not gate.is_set():
                await asyncio.sleep(.01)
        else:
            assert (self.directory(job_id) / "transcript.txt").read_text(encoding="utf-8") == "已有逐字稿"
        self.update(job_id, stage="completed")
        self.cleanup(job_id)
    monkeypatch.setattr(Runner, "run", process)
    try:
        with TestClient(create_app(lambda: cfg)) as client:
            first = submit(client, "先處理視頻.mp4").json()["id"]
            wait_for(client, first, {"transcribing"})
            resp = client.post(f"/api/videos/{failed}/retry-summary", headers=HEADERS)
            assert resp.status_code == 202 and resp.json()["queue_position"] == 1
            assert client.post(f"/api/videos/{failed}/retry-summary", headers=HEADERS).status_code == 409
            gate.set()
            state = wait_for(client, failed, {"completed"})
            assert [job_id for job_id, _ in seen] == [first, failed]
            assert seen[-1][1] is None and state["asr_requests"] == 1
    finally:
        gate.set()


def test_queue_capacity_rejects_extra_upload_without_disrupting_waiting(monkeypatch, tmp_path):
    cfg = Settings(api_key="test-key", data_dir=tmp_path, queue_max_pending=1)
    gate = threading.Event()
    async def process(self, job_id, video=None):
        self.update(job_id, stage="transcribing")
        while not gate.is_set():
            await asyncio.sleep(.01)
        self.update(job_id, stage="completed")
        self.cleanup(job_id)
    monkeypatch.setattr(Runner, "run", process)
    try:
        with TestClient(create_app(lambda: cfg)) as client:
            first = submit(client, "第一個視頻.mp4").json()["id"]
            wait_for(client, first, {"transcribing"})
            second = submit(client, "第二個視頻.mp4")
            assert second.status_code == 202
            assert submit(client, "第三個視頻.mp4").status_code == 429
            assert client.get(f"/api/videos/{second.json()['id']}").json()["queue_position"] == 1
            assert client.get("/api/queue").json()["waiting_count"] == 1
            gate.set()
            wait_for(client, second.json()["id"], {"completed"})
    finally:
        gate.set()
