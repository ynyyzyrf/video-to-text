import asyncio
from dataclasses import replace
import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from video_reader.auth import PlatformIdentity
from video_reader.config import Settings
from video_reader.pipeline import Runner
from video_reader.server import create_app

KEY='offline-integration-key-with-32-characters'

def transport(request):
    token=request.headers.get('authorization','').removeprefix('Bearer ')
    if token in {'alice-token','bob-token','alice-renewed'}:
        return httpx.Response(200,json={'sub':'alice' if token.startswith('alice') else 'bob','name':'同名使用者'})
    return httpx.Response(401)

def test_service_key_requires_verified_user_and_never_uses_a_shared_owner():
    async def check():
        cfg=Settings(service_api_key=KEY)
        identity=PlatformIdentity(httpx.MockTransport(transport))
        for bearer,key in [('',KEY),('Bearer expired-token',KEY),('Bearer alice-token','wrong')]:
            with pytest.raises(HTTPException) as error: await identity.user(bearer,cfg,key)
            assert error.value.status_code==401
        alice=await identity.user('Bearer alice-token',cfg,KEY)
        bob=await identity.user('Bearer bob-token',cfg,KEY)
        assert alice!=bob and alice!='service:default'
        assert await identity.user('Bearer alice-renewed',cfg,KEY)==alice
        assert await identity.user('Bearer alice-token',replace(cfg,service_api_key=KEY+'rotated'),KEY+'rotated')==alice
    asyncio.run(check())

def test_same_name_users_are_isolated_across_all_read_and_write_endpoints(tmp_path,monkeypatch):
    cfg=Settings(api_key='offline-only',service_api_key=KEY,data_dir=tmp_path)
    identity=PlatformIdentity(httpx.MockTransport(transport))
    alice=asyncio.run(identity.user('Bearer alice-token',cfg,KEY))
    bob=asyncio.run(identity.user('Bearer bob-token',cfg,KEY))
    runner=Runner(cfg)
    legacy=runner.create('舊影片.mp4','service:default');runner.update(legacy['id'],stage='completed')
    job=runner.create('交接安排.mp4',alice);runner.update(job['id'],stage='completed',transcript_available=True)
    runner.store.write_artifact(job['id'],'transcript.txt','合成測試內容')
    monkeypatch.setattr('video_reader.task_queue.TaskQueue.enqueue',lambda self,r,j:r.update(j,stage='queued'))
    with TestClient(create_app(lambda:cfg,auth_transport=httpx.MockTransport(transport))) as client:
        a={'X-API-Key':KEY,'Authorization':'Bearer alice-token','X-Video-Reader':'1'}
        b={**a,'Authorization':'Bearer bob-token'}
        assert client.get('/api/identity',headers=a).json()=={'owner_id':alice,'display_name':'同名使用者'}
        assert client.get('/api/videos',headers={'X-API-Key':KEY}).status_code==401
        assert [s['id'] for s in client.get('/api/videos',headers=a).json()]==[job['id']]
        assert client.get('/api/videos',headers=b).json()==[]
        for suffix in ['', '/result','/download/transcript','/download/summary','/download/xmind','/download/evidence']:
            assert client.get(f"/api/videos/{job['id']}"+suffix,headers=b).status_code==404
        for suffix in ['/retry-summary','/cancel']:
            assert client.post(f"/api/videos/{job['id']}"+suffix,headers=b).status_code==404
        for headers in [a,b]:
            assert client.get(f"/api/videos/{legacy['id']}",headers=headers).status_code==404
        uploaded=client.post('/api/videos?userId=alice',headers={**b,'X-User-Id':'alice','X-User-Name':'forged-name'},files={'file':('新影片.mp4',b'fake-video','video/mp4')})
        assert uploaded.status_code==202
        state=uploaded.json()
        assert state['owner_id']==bob and state['owner_name']=='同名使用者'
        assert client.get(f"/api/videos/{state['id']}",headers=a).status_code==404
        assert client.get('/api/queue',headers=a).json()['waiting_count']==0
        assert client.get('/api/queue',headers=b).json()['waiting_count']==1

@pytest.mark.parametrize('status,payload',[(200,{'name':'沒有ID'}),(200,{'sub':None}),(200,{'sub':False}),(401,{}),(503,{})])
def test_ome_failure_cannot_downgrade_to_service_identity(status,payload):
    async def check():
        identity=PlatformIdentity(httpx.MockTransport(lambda _:httpx.Response(status,json=payload)))
        with pytest.raises(HTTPException): await identity.user('Bearer invalid-token',Settings(service_api_key=KEY),KEY)
    asyncio.run(check())
