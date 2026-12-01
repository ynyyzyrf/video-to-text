import asyncio
from types import SimpleNamespace
from video_reader.config import Settings
from video_reader.upload_guard import UploadGuard


def test_streaming_body_without_length_is_limited_before_parser():
    async def run():
        scope={'type':'http','path':'/api/videos','method':'POST'}
        queue=SimpleNamespace(pending=[],uploading=[]);sent=[];read=[]
        async def parser(scope,receive,send):
            while True:
                message=await receive();read.append(1)
                if not message.get('more_body'):break
        guard=UploadGuard(parser,lambda:Settings(video_max_bytes=1),queue)
        async def receive():return {'type':'http.request','body':b'x'*(1024*1024+2),'more_body':False}
        async def send(message):sent.append(message)
        await guard(scope,receive,send)
        assert sent[0]['status']==413 and not read
        assert guard.active==0
    asyncio.run(run())


def test_concurrent_upload_rejected_before_reading_any_body():
    async def run():
        entered=asyncio.Event();release=asyncio.Event();sent=[]
        async def parser(scope,receive,send):entered.set();await release.wait()
        guard=UploadGuard(parser,lambda:Settings(max_concurrent_uploads=1),SimpleNamespace(pending=[],uploading=[]))
        async def receive():raise AssertionError('Request body must not be read')
        async def send(message):sent.append(message)
        scope={'type':'http','path':'/api/videos','method':'POST'}
        first=asyncio.create_task(guard(scope,receive,send));await entered.wait()
        await guard(scope,receive,send);assert sent[0]['status']==429
        release.set();await first
    asyncio.run(run())
