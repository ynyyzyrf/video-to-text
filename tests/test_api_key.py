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

KEY = 'offline-test-key-with-at-least-32-characters'


def test_api_key_checks_do_not_fall_back_to_local_identity():
    async def check():
        cfg = Settings(service_api_key=KEY)
        identity = PlatformIdentity(httpx.MockTransport(lambda request:httpx.Response(200,json={'sub':'alice','name':'Alice'})))
        for key in ['', 'wrong', '測試']:
            with pytest.raises(HTTPException) as error:
                await identity.user('', cfg, key)
            assert error.value.status_code == 401
        with pytest.raises(HTTPException): await identity.user('', cfg, KEY)
        owner = await identity.user('Bearer alice-token', cfg, KEY)
        assert owner == 'ome:alice' and KEY not in owner
        assert owner == await identity.user('Bearer alice-token', replace(cfg, service_api_key=KEY+'other'), KEY+'other')
    asyncio.run(check())


def test_public_api_requires_key_and_enforces_cors_without_exposing_secrets(tmp_path):
    cfg = Settings(api_key='offline-only', service_api_key=KEY, data_dir=tmp_path, cors_origins=('https://apps.example',))
    transport = httpx.MockTransport(lambda request:httpx.Response(200,json={'sub':'alice','name':'Alice'}))
    with TestClient(create_app(lambda: cfg,auth_transport=transport)) as client:
        assert client.get('/healthz').status_code == 200
        for headers in [{}, {'X-API-Key':'wrong'}, {'Authorization':'Bearer '+KEY}]:
            assert client.get('/api/videos', headers=headers).status_code == 401
        headers = {'X-API-Key':KEY,'Authorization':'Bearer alice-token','X-Video-Reader':'1'}
        assert client.get('/api/videos', headers=headers).json() == []
        response = client.get('/api/config', headers=headers)
        assert response.status_code == 200 and KEY not in response.text
        assert client.post('/api/videos', headers={**headers,'Origin':'https://evil.example'}, files={'file':('x.mp4',b'video','video/mp4')}).status_code == 403
        assert Runner(cfg).store.list() == []
        preflight = client.options('/api/videos', headers={'Origin':'https://apps.example','Access-Control-Request-Method':'POST','Access-Control-Request-Headers':'X-API-Key,X-Video-Reader,Content-Type'})
        assert preflight.status_code == 200 and preflight.headers['access-control-allow-origin'] == 'https://apps.example'
        blocked = client.options('/api/videos', headers={'Origin':'https://evil.example','Access-Control-Request-Method':'POST'})
        assert blocked.status_code == 400 and 'access-control-allow-origin' not in blocked.headers
        assert KEY not in repr(cfg)
        schema = client.get('/openapi.json').json()
        assert schema['components']['securitySchemes']['ApiKeyAuth']['name'] == 'X-API-Key'
        assert schema['paths']['/api/videos']['post']['security'] == [{'ApiKeyAuth':[],'OmeToken':[]},{'PlatformToken':[]}]
        assert 'security' not in schema['paths']['/healthz']['get']


def test_api_key_and_platform_users_cannot_read_each_others_jobs(tmp_path):
    cfg = Settings(api_key='offline-only', service_api_key=KEY, auth_userinfo_url='https://platform.example/api/v1/auth/me', data_dir=tmp_path)
    transport = httpx.MockTransport(lambda request: httpx.Response(200,json={'sub':'alice','name':'Alice'} if request.url.path.endswith('/connect/userinfo') else {'data':{'userId':'alice'}}))
    owner = asyncio.run(PlatformIdentity(transport).user('Bearer alice-token',cfg,KEY))
    runner = Runner(cfg)
    job = runner.create('會議.mp4',owner); runner.update(job['id'],stage='completed')
    with TestClient(create_app(lambda:cfg,auth_transport=transport)) as client:
        assert len(client.get('/api/videos',headers={'X-API-Key':KEY,'Authorization':'Bearer alice-token'}).json()) == 1
        assert client.get('/api/videos',headers={'Authorization':'Bearer alice'}).json() == []
        assert client.get(f"/api/videos/{job['id']}/result",headers={'Authorization':'Bearer alice'}).status_code == 404
