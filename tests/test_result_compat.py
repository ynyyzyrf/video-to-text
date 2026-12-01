import json
import pytest
from fastapi.testclient import TestClient
from video_reader.config import Settings
from video_reader.pipeline import Runner
from video_reader.server import create_app


@pytest.mark.parametrize('sidecar', ['{bad json', '[]', '{"title":null,"topics":"wrong"}'])
def test_bad_optional_sidecars_keep_readable_results(tmp_path, sidecar):
    cfg = Settings(api_key='test', data_dir=tmp_path)
    runner = Runner(cfg)
    job = runner.create('舊視頻.mp4')
    folder = runner.directory(job['id'])
    runner.update(job['id'], stage='completed', transcript_available=True, summary_available=True)
    (folder/'transcript.txt').write_text('原始逐字稿', encoding='utf-8')
    (folder/'summary.md').write_text('# 已保存總結', encoding='utf-8')
    for name in ['summary.json','transcript.json']:
        (folder/name).write_text(sidecar, encoding='utf-8')
    with TestClient(create_app(lambda: cfg)) as client:
        result = client.get(f"/api/videos/{job['id']}/result")
        assert result.status_code == 200
        assert result.json()['transcript'] == '原始逐字稿'
        assert result.json()['summary'] == '# 已保存總結'
        assert result.json()['mindmap'] is None
        assert client.get(f"/api/videos/{job['id']}/download/xmind").status_code == 404


def test_missing_artifact_does_not_hide_other_results(tmp_path):
    cfg = Settings(api_key='test', data_dir=tmp_path)
    r = Runner(cfg);job = r.create('舊視頻.mp4')
    r.update(job['id'], stage='completed', transcript_available=True, summary_available=True)
    (r.directory(job['id'])/'transcript.txt').write_text('保留逐字稿', encoding='utf-8')
    with TestClient(create_app(lambda: cfg)) as client:
        result = client.get(f"/api/videos/{job['id']}/result")
        assert result.status_code == 200 and result.json()['transcript'] == '保留逐字稿'
        assert result.json()['summary'] is None
        assert client.get(f"/api/videos/{job['id']}/download/summary").status_code == 404
