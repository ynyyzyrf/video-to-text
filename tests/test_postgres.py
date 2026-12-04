"""Integration tests against an isolated real PostgreSQL cluster, no provider calls."""
import asyncio
import json
import os
import secrets
import time
import shutil
import socket
import subprocess
from pathlib import Path
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from video_reader.config import Settings
from video_reader.pipeline import Runner
from video_reader.server import create_app
from video_reader.storage import PostgresStore
from test_poc import FakeASR, FakeLLM
import psycopg


@pytest.fixture(scope='session')
def postgres_dsn(tmp_path_factory):
    binary = Path('D:/PostgreSQL/bin') if os.name == 'nt' else Path(shutil.which('pg_ctl') or '/missing').parent
    suffix = '.exe' if os.name == 'nt' else ''
    if not (binary / ('initdb'+suffix)).is_file():
        pytest.skip('PostgreSQL binaries required for real integration test')
    root = tmp_path_factory.mktemp('video-postgres')
    password = secrets.token_urlsafe(24);pwfile = root/'password.txt';pwfile.write_text(password)
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    def run(name, *args):
        # Windows postgres inherits handles from pg_ctl: PIPE would wait forever
        # for the server to exit even after pg_ctl itself has returned successfully.
        output = root/(name+'-output.log')
        with output.open('wb') as stream:
            result = subprocess.run([str(binary/(name+suffix)), *map(str,args)], stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, creationflags=flags, timeout=60)
        if result.returncode: raise RuntimeError(name+' failed: '+output.read_text(errors='replace')[-800:])
    run('initdb','-D',root/'db','-U','video_test','--pwfile',pwfile,'--auth-host=scram-sha-256','--auth-local=scram-sha-256','--encoding=UTF8','--no-locale')
    pwfile.unlink()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    run('pg_ctl','-D',root/'db','-l',root/'postgres.log','-o',f'-h 127.0.0.1 -p {port}','-w','start')
    try:
        yield f'postgresql://video_test:{password}@127.0.0.1:{port}/postgres'
    finally:
        run('pg_ctl','-D',root/'db','-m','fast','-w','stop')


@pytest.fixture
def pgcfg(postgres_dsn,tmp_path):
    cfg=Settings(api_key='offline-only',database_url=postgres_dsn,data_dir=tmp_path/'media')
    store=PostgresStore(postgres_dsn);store.initialize()
    with store.connect() as conn:
        conn.execute('TRUNCATE video_reader_jobs CASCADE')
    return cfg


def test_postgres_pipeline_survives_artifact_disk_removal(pgcfg,tmp_path):
    video=tmp_path/'會議視頻.mp4'
    subprocess.run(['ffmpeg','-loglevel','error','-y','-f','lavfi','-i','color=s=160x90:r=2:d=2',
        '-f','lavfi','-i','sine=duration=2:sample_rate=16000','-c:v','libx264','-c:a','aac','-shortest',str(video)],check=True)
    r=Runner(pgcfg,FakeASR(),FakeLLM());job=r.create(video.name,'alice')
    result=asyncio.run(r.run(job['id'],video))
    assert result['stage']=='completed' and result['temporary_media_cleaned']
    assert not (r.directory(job['id'])/'transcript.txt').exists()
    restored=Runner(pgcfg)
    assert restored.store.read_artifact(job['id'],'transcript.txt')
    assert json.loads(restored.store.read_artifact(job['id'],'summary.json'))['title']
    assert restored.get(job['id'])['owner_id']=='alice'
    assert not restored.store.list('bob')
    # A second API worker cannot recover or consume the first worker's queue.
    with restored.store.worker_lock():
        with pytest.raises(RuntimeError,match='worker'):
            with PostgresStore(pgcfg.database_url).worker_lock(): pass


def test_postgres_owner_isolation_and_cors(pgcfg):
    cfg=replace(pgcfg,environment='production',auth_userinfo_url='https://platform.example/api/v1/auth/me',
                cors_origins=('https://apps.example',))
    def auth(request):
        token=request.headers.get('authorization','').removeprefix('Bearer ')
        return httpx.Response(200,json={'data':{'userId':token}}) if token in {'alice','bob'} else httpx.Response(401)
    r=Runner(cfg);job=r.create('會議視頻.mp4','alice')
    r.update(job['id'],stage='completed',transcript_available=True,summary_available=True)
    r.store.write_artifact(job['id'],'transcript.txt','保留完整逐字稿')
    r.store.write_artifact(job['id'],'summary.md','# 測試總結')
    from test_poc import SUMMARY
    r.store.write_artifact(job['id'],'summary.json',json.dumps(SUMMARY))
    with TestClient(create_app(lambda:cfg,auth_transport=httpx.MockTransport(auth))) as client:
        alice={'Authorization':'Bearer alice','X-Video-Reader':'1'}
        bob={'Authorization':'Bearer bob','X-Video-Reader':'1'}
        assert client.get('/api/videos').status_code==401
        assert len(client.get('/api/videos',headers=alice).json())==1
        assert client.get('/api/videos',headers=bob).json()==[]
        for tail in ['', '/result','/download/transcript','/download/summary','/download/xmind','/download/evidence']:
            assert client.get(f"/api/videos/{job['id']}"+tail,headers=bob).status_code==404
        for tail in ['/retry-summary','/cancel']:
            assert client.post(f"/api/videos/{job['id']}"+tail,headers=bob).status_code==404
        assert client.get(f"/api/videos/{job['id']}/download/xmind",headers=alice).content.startswith(b'PK')
        assert client.get('/api/queue',headers=bob).json()['waiting_count']==0
        preflight=client.options('/api/videos',headers={'Origin':'https://apps.example','Access-Control-Request-Method':'POST',
            'Access-Control-Request-Headers':'Authorization,X-Video-Reader'})
        assert preflight.status_code==200 and preflight.headers['access-control-allow-origin']=='https://apps.example'
        assert 'access-control-allow-origin' not in client.options('/api/videos',headers={'Origin':'https://evil.example',
            'Access-Control-Request-Method':'POST'}).headers


def test_ome_users_with_the_same_name_are_isolated_in_postgres(pgcfg):
    from test_ome_identity import KEY, transport
    from video_reader.auth import PlatformIdentity
    cfg=replace(pgcfg,service_api_key=KEY)
    auth=httpx.MockTransport(transport)
    alice=asyncio.run(PlatformIdentity(auth).user('Bearer alice-token',cfg,KEY))
    runner=Runner(cfg);job=runner.create('交接影片.mp4',alice)
    runner.update(job['id'],stage='completed')
    with TestClient(create_app(lambda:cfg,auth_transport=auth)) as client:
        a={'X-API-Key':KEY,'Authorization':'Bearer alice-token','X-Video-Reader':'1'}
        b={**a,'Authorization':'Bearer bob-token'}
        assert [s['id'] for s in client.get('/api/videos',headers=a).json()]==[job['id']]
        assert client.get('/api/videos',headers=b).json()==[]
        for suffix in ['', '/result','/download/evidence']:
            assert client.get(f"/api/videos/{job['id']}"+suffix,headers=b).status_code==404
        assert client.post(f"/api/videos/{job['id']}/retry-summary",headers=b).status_code==404


def test_legacy_reassignment_is_explicit_atomic_and_preserves_artifacts(pgcfg):
    from video_reader.reassign_owner import reassign
    runner=Runner(pgcfg)
    legacy=runner.create('舊交接影片.mp4','service:default');runner.update(legacy['id'],stage='completed')
    runner.store.write_artifact(legacy['id'],'transcript.txt','保留原轉寫')
    other=runner.create('其他用戶影片.mp4','ome:bob')
    plan=reassign(runner.store,'service:default','ome:mag','MAG.H')
    assert plan['count']==1 and plan['applied'] is False
    assert runner.store.list('ome:mag')==[]
    result=reassign(runner.store,'service:default','ome:mag','MAG.H',True)
    assert result['count']==1 and result['applied'] is True
    state=runner.get(legacy['id'])
    assert state['owner_id']=='ome:mag' and state['owner_name']=='MAG.H'
    assert state['ownership_migration']['from_owner_id']=='service:default'
    assert runner.store.list('service:default')==[]
    assert [s['id'] for s in runner.store.list('ome:mag')]==[legacy['id']]
    assert runner.store.read_artifact(legacy['id'],'transcript.txt')=='保留原轉寫'
    assert runner.get(other['id'])['owner_id']=='ome:bob'
    assert reassign(runner.store,'service:default','ome:mag','MAG.H',True)['count']==0
    with pytest.raises(ValueError):reassign(runner.store,'ome:bob','ome:mag','MAG.H',True)


def test_stage_transaction_rolls_back_results_and_availability(pgcfg):
    r=Runner(pgcfg);job=r.create('交易測試.mp4')
    with pytest.raises(psycopg.errors.NotNullViolation):
        r.store.save_stage(job['id'], {'transcript.txt':'完整逐字稿','transcript.json':None},
                           {'transcript_available':True})
    assert not r.get(job['id'])['transcript_available']
    with pytest.raises(FileNotFoundError):r.store.read_artifact(job['id'],'transcript.txt')
    r.store.save_stage(job['id'],{'transcript.txt':'完整逐字稿','transcript.json':'{}'},
                       {'transcript_available':True,'stage':'transcribing'})
    restored=Runner(pgcfg);restored.recover()
    assert restored.get(job['id'])['transcript_available']
    assert restored.store.read_artifact(job['id'],'transcript.txt')=='完整逐字稿'


def test_lost_lease_makes_service_unready_and_recovers(pgcfg):
    app=create_app(lambda:pgcfg)
    with TestClient(app) as client:
        service=app.state.worker_service;old=service.lease
        pid=old.info.backend_pid
        with PostgresStore(pgcfg.database_url).connect() as conn:
            conn.execute('SELECT pg_terminate_backend(%s)',(pid,))
        saw_unready=False
        for _ in range(150):
            response=client.get('/healthz')
            if response.status_code==503:saw_unready=True
            if saw_unready and response.status_code==200 and service.lease is not old:break
            time.sleep(.05)
        assert saw_unready
        assert service.ready and service.lease is not old
        assert client.get('/api/videos').status_code==200


def test_failed_worker_is_supervised(pgcfg,monkeypatch):
    from video_reader.task_queue import TaskQueue
    original=TaskQueue.worker;calls=[]
    async def flaky(self):
        calls.append(1)
        if len(calls)==1:
            await asyncio.sleep(.1)
            raise psycopg.OperationalError('Simulated storage outage')
        return await original(self)
    monkeypatch.setattr(TaskQueue,'worker',flaky)
    with TestClient(create_app(lambda:pgcfg)) as client:
        for _ in range(80):
            if len(calls)>1 and client.get('/healthz').status_code==200:break
            time.sleep(.05)
        assert len(calls)>1 and client.get('/healthz').status_code==200


def test_migration_requires_complete_artifacts_and_is_idempotent(pgcfg,tmp_path):
    from video_reader.migrate import migrate_results
    local=Runner(replace(pgcfg,database_url='',data_dir=tmp_path/'old'))
    job=local.create('遷移測試.mp4')
    local.update(job['id'],stage='completed',transcript_available=True,summary_available=True)
    target=PostgresStore(pgcfg.database_url)
    with pytest.raises(ValueError,match='必要結果'):migrate_results(local.store,target,'alice')
    assert target.list()==[]
    local.store.write_artifact(job['id'],'transcript.txt','逐字稿')
    local.store.write_artifact(job['id'],'summary.md','# 總結')
    assert migrate_results(local.store,target,'alice')==1
    assert migrate_results(local.store,target,'alice')==0
    assert target.get(job['id'])['owner_id']=='alice'
    assert local.store.read_artifact(job['id'],'transcript.txt')=='逐字稿'
