"""Explicit, audited reassignment of legacy shared-service videos. Dry-run by default."""
import argparse
import json
import time
from psycopg.types.json import Jsonb
from .config import Settings
from .storage import PostgresStore


def reassign(store, source_owner, target_owner, display_name, apply=False):
    if not source_owner.startswith('service:') or not target_owner.startswith('ome:') or len(target_owner)<=4:
        raise ValueError('Only an explicit legacy service owner to verified OME user reassignment is supported')
    if not display_name or len(display_name)>200:
        raise ValueError('Verified display name is required')
    with store.connect() as connection:
        rows=connection.execute('SELECT id,state FROM video_reader_jobs WHERE owner_id=%s ORDER BY id'+(' FOR UPDATE' if apply else ''),(source_owner,)).fetchall()
        if any(state.get('owner_id')!=source_owner for _,state in rows):
            raise ValueError('Stored ownership is inconsistent; no videos were reassigned')
        if apply:
            fields={'owner_id':target_owner,'owner_name':display_name,'ownership_migration':{'from_owner_id':source_owner,'at':time.time()}}
            for job_id,_ in rows:
                connection.execute('UPDATE video_reader_jobs SET owner_id=%s,state=state || %s,updated_at=now() WHERE id=%s AND owner_id=%s',
                                   (target_owner,Jsonb(fields),job_id,source_owner))
    return {'applied':apply,'count':len(rows),'job_ids':[row[0] for row in rows],'source_owner':source_owner,'target_owner':target_owner}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-owner',required=True)
    parser.add_argument('--to-owner',required=True,help='ome:<verified OME sub>; never a display name')
    parser.add_argument('--display-name',required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    cfg=Settings.load()
    if not cfg.database_url: raise SystemExit('A PostgreSQL DATABASE_URL is required')
    result=reassign(PostgresStore(cfg.database_url),args.from_owner,args.to_owner,args.display_name,args.apply)
    print(json.dumps(result))


if __name__=='__main__':main()
