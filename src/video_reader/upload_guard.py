"""Bound ingress before Starlette parses multipart files into temporary storage."""
from starlette.responses import JSONResponse


class UploadTooLarge(Exception):
    pass


class UploadGuard:
    def __init__(self, app, settings_factory, queue):
        self.app=app;self.settings_factory=settings_factory;self.queue=queue;self.active=0

    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or scope.get('path')!='/api/videos' or scope.get('method')!='POST':
            return await self.app(scope,receive,send)
        cfg=self.settings_factory()
        if self.active>=cfg.max_concurrent_uploads or self.active+len(self.queue.pending)+len(self.queue.uploading)>=cfg.queue_max_pending:
            return await JSONResponse({'detail':'上傳或等待隊列已滿，請稍後再試'},status_code=429)(scope,receive,send)
        self.active+=1;total=0;exceeded=False;started=False
        async def limited_receive():
            nonlocal total,exceeded
            message=await receive()
            if message['type']=='http.request':
                total+=len(message.get('body',b''))
                if total>cfg.video_max_bytes+1024*1024:
                    exceeded=True;raise UploadTooLarge()
            return message
        async def limited_send(message):
            nonlocal started
            if exceeded:return
            if message['type']=='http.response.start':started=True
            await send(message)
        try:
            try:await self.app(scope,limited_receive,limited_send)
            except BaseException:
                if not exceeded:raise
            if exceeded and not started:
                await JSONResponse({'detail':'視頻超過服務端大小上限'},status_code=413)(scope,receive,send)
        finally:
            self.active-=1
