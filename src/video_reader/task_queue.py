"""FIFO scheduling backed by the existing per-job state files; single process only."""
from __future__ import annotations

import asyncio
import time
from collections import deque
from pathlib import Path

from .pipeline import Runner


class TaskQueue:
    def __init__(self):
        self.pending: deque[tuple[Runner, str]] = deque()
        self.uploading: set[str] = set()
        self.running_id: str | None = None
        self.wake = asyncio.Event()

    def reserve(self, job_id: str, limit: int):
        if len(self.pending) + len(self.uploading) >= limit:
            raise ValueError("等待隊列已滿，請等候部分任務完成後再上傳")
        self.uploading.add(job_id)

    def enqueue(self, runner: Runner, job_id: str):
        if job_id == self.running_id or any(jid == job_id for _, jid in self.pending):
            raise ValueError("任務已在隊列中")
        runner.update(job_id, stage="queued", queued_at=time.time_ns(), error=None)
        self.uploading.discard(job_id)
        self.pending.append((runner, job_id))
        self.wake.set()

    def restore(self, runner: Runner, job_ids: list[str]):
        self.pending.extend((runner, job_id) for job_id in job_ids)
        if self.pending:
            self.wake.set()

    def decorate(self, state: dict) -> dict:
        position = next((i for i, (_, job_id) in enumerate(self.pending, 1)
                         if job_id == state["id"]), None)
        return {**state, "queue_position": position, "is_running": state["id"] == self.running_id}

    def cancel(self, job_id: str) -> dict:
        item = next(((r, jid) for r, jid in self.pending if jid == job_id), None)
        if item is None:
            raise ValueError("只能取消正在等待的任務；處理中的任務請等待結束")
        runner, _ = item
        # Persist terminal state before removing it so a crash cannot restart a cancelled job.
        runner.update(job_id, stage="cancelled", error=None)
        self.pending.remove(item)
        runner.cleanup(job_id)
        return self.decorate(runner.get(job_id))

    async def worker(self):
        while True:
            await self.wake.wait()
            while self.pending:
                runner, job_id = self.pending.popleft()
                self.running_id = job_id
                try:
                    state = runner.get(job_id)
                    video = None if state["transcript_available"] else (
                        runner.directory(job_id) / "media" / ("video" + Path(state["filename"]).suffix.lower()))
                    await runner.run(job_id, video)
                except asyncio.CancelledError:
                    # Do not replay an interrupted provider call: its billing/result may be unknown.
                    runner.update(job_id, stage="failed", failed_stage=runner.get(job_id)["stage"],
                        error={"code": "service_stopped", "message": "服務已停止；已有逐字稿可重試總結，否則重新上傳"})
                    runner.cleanup(job_id)
                    raise
                except Exception:
                    runner.update(job_id, stage="failed",
                        error={"code": "queue_execution_failed", "message": "此任務處理失敗，隊列會繼續下一個"})
                    runner.cleanup(job_id)
                finally:
                    self.running_id = None
            # No await between checking the deque and clearing the event: no lost wakeup.
            self.wake.clear()
