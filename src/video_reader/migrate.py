"""Explicit, non-destructive import of terminal local results into PostgreSQL."""
import argparse
import json
from .config import Settings
from .storage import FileStore, PostgresStore, ARTIFACTS


def migrate_results(source, target, owner_id):
    if not owner_id.strip(): raise ValueError('Required owner ID')
    prepared=[];imported=0
    for state in source.list():
        if state['stage'] not in {'completed','failed','cancelled'}:
            raise ValueError('先停止處理並完成或取消所有非終態任務，再遷移')
        if state['stage']=='completed' and not (state.get('transcript_available') and state.get('summary_available')):
            raise ValueError('已完成任務缺少結果標記，未匯入')
        artifacts={}
        for name in ARTIFACTS:
            try: content=source.read_artifact(state['id'],name)
            except FileNotFoundError: continue
            if name.endswith('.json'):json.loads(content)
            artifacts[name]=content
        for key,name in [('transcript_available','transcript.txt'),('summary_available','summary.md')]:
            if state.get(key) and not artifacts.get(name,'').strip():
                raise ValueError('必要結果文件缺失或為空，未匯入')
        prepared.append(({**state,'owner_id':owner_id},artifacts))
    target.initialize()
    with target.worker_lock():
        for state,artifacts in prepared:
            imported+=int(target.import_job(state,artifacts))
    return imported


def main():
    parser=argparse.ArgumentParser(description='保留原文件，匯入已完成的本機結果')
    parser.add_argument('--owner-id',required=True,help='DaoStore auth/me返回的實際userId')
    args=parser.parse_args();cfg=Settings.load()
    if not cfg.database_url: raise SystemExit('請先配置DATABASE_URL')
    count=migrate_results(FileStore(cfg.data_dir),PostgresStore(cfg.database_url),args.owner_id)
    print(f'Imported {count} jobs; original files preserved.')


if __name__=='__main__': main()
