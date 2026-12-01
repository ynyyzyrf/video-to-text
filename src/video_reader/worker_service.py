"""Supervise the queue and the exact PostgreSQL session holding its lease."""
import asyncio


class WorkerService:
    def __init__(self, runner, queue):
        self.runner=runner;self.queue=queue;self.ready=False;self.lease=None;self.task=None

    async def start(self):
        self.started=asyncio.get_running_loop().create_future()
        self.task=asyncio.create_task(self._supervise())
        await self.started

    async def stop(self):
        self.ready=False
        if self.task:
            self.task.cancel();await asyncio.gather(self.task,return_exceptions=True)

    async def _heartbeat(self, lease):
        while True:
            await asyncio.sleep(2)
            if lease is not None:
                def probe():
                    lease.execute('SELECT 1');lease.commit()
                await asyncio.to_thread(probe)

    async def _supervise(self):
        delay=1
        while True:
            try:
                with self.runner.store.worker_lock() as lease:
                    self.lease=lease
                    self.runner.store.initialize()
                    waiting=self.runner.recover()
                    self.queue.pending.clear();self.queue.uploading.clear();self.queue.restore(self.runner,waiting)
                    tasks=[asyncio.create_task(self.queue.worker()),asyncio.create_task(self._heartbeat(lease))]
                    try:
                        self.ready=True;delay=1
                        if not self.started.done():self.started.set_result(None)
                        done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                        for task in done:task.result()
                        raise RuntimeError('Queue worker exited')
                    finally:
                        self.ready=False
                        for task in tasks:task.cancel()
                        await asyncio.gather(*tasks,return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.ready=False;self.lease=None
                if not self.started.done():
                    self.started.set_exception(error)
                    return
                # Do not replay a paid call. Recovery marks interrupted jobs failed,
                # preserves committed transcripts, and restores only queued jobs.
                await asyncio.sleep(delay);delay=min(15,delay*2)
