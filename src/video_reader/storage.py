"""PostgreSQL persistence; file adapter preserves the existing local POC."""
from __future__ import annotations
import json
from pathlib import Path
from contextlib import nullcontext
import psycopg
from psycopg.types.json import Jsonb

ARTIFACTS = {"transcript.txt", "transcript.json", "summary.md", "summary.json"}


class FileStore:
    def __init__(self, root: Path):
        self.root = root

    def initialize(self):
        self.root.mkdir(parents=True, exist_ok=True)

    def worker_lock(self):
        return nullcontext()

    def create(self, state):
        from .pipeline import write_json
        write_json(self.root / state['id'] / 'state.json', state)

    def get(self, job_id):
        return json.loads((self.root / job_id / 'state.json').read_text(encoding='utf-8'))

    def update(self, job_id, fields):
        state = self.get(job_id); state.update(fields); self.create(state); return state

    def list(self, owner_id=None):
        states = []
        for folder in self.root.iterdir():
            if folder.is_dir() and len(folder.name) == 32 and (folder/'state.json').is_file():
                state = self.get(folder.name)
                if owner_id is None or state.get('owner_id', 'local') == owner_id:
                    states.append(state)
        return states

    def write_artifact(self, job_id, name, content):
        if name not in ARTIFACTS: raise ValueError('Invalid artifact')
        (self.root / job_id / name).write_text(content, encoding='utf-8')

    def read_artifact(self, job_id, name):
        if name not in ARTIFACTS: raise ValueError('Invalid artifact')
        return (self.root / job_id / name).read_text(encoding='utf-8')

    def save_stage(self, job_id, artifacts, fields):
        for name, content in artifacts.items(): self.write_artifact(job_id, name, content)
        return self.update(job_id, fields)


class PostgresStore:
    def __init__(self, dsn: str):
        self._dsn = dsn

    def connect(self):
        return psycopg.connect(self._dsn, connect_timeout=10)

    def initialize(self):
        with self.connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS video_reader_jobs (
                id text PRIMARY KEY, owner_id text NOT NULL, state jsonb NOT NULL,
                created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())''')
            conn.execute('CREATE INDEX IF NOT EXISTS video_reader_owner_idx ON video_reader_jobs(owner_id, created_at DESC)')
            conn.execute('''CREATE TABLE IF NOT EXISTS video_reader_artifacts (
                job_id text NOT NULL REFERENCES video_reader_jobs(id) ON DELETE CASCADE,
                name text NOT NULL, content text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(),
                PRIMARY KEY(job_id,name))''')

    def worker_lock(self):
        from contextlib import contextmanager
        @contextmanager
        def acquire():
            conn = self.connect()
            try:
                if not conn.execute('SELECT pg_try_advisory_lock(287120001)').fetchone()[0]:
                    raise RuntimeError('此資料庫已有視頻處理服務；請僅啟動一個API worker')
                conn.commit()
                yield conn
            finally:
                conn.close()
        return acquire()

    def create(self, state):
        with self.connect() as conn:
            conn.execute('INSERT INTO video_reader_jobs(id,owner_id,state) VALUES (%s,%s,%s)',
                         (state['id'], state.get('owner_id', 'local'), Jsonb(state)))

    def get(self, job_id):
        with self.connect() as conn:
            row = conn.execute('SELECT state FROM video_reader_jobs WHERE id=%s', (job_id,)).fetchone()
        if row is None: raise FileNotFoundError('Job not found')
        return row[0]

    def import_job(self, state, artifacts):
        with self.connect() as conn:
            existing=conn.execute('SELECT owner_id FROM video_reader_jobs WHERE id=%s FOR UPDATE',(state['id'],)).fetchone()
            if existing:
                if existing[0]!=state['owner_id']:raise ValueError('目標存在其他用戶的同ID任務')
                return False
            conn.execute('INSERT INTO video_reader_jobs(id,owner_id,state) VALUES (%s,%s,%s)',
                         (state['id'],state['owner_id'],Jsonb(state)))
            for name,content in artifacts.items():
                if name not in ARTIFACTS:raise ValueError('Invalid artifact')
                conn.execute('INSERT INTO video_reader_artifacts(job_id,name,content) VALUES (%s,%s,%s)',
                             (state['id'],name,content))
        return True

    def update(self, job_id, fields):
        with self.connect() as conn:
            row = conn.execute('''UPDATE video_reader_jobs SET state=state || %s, updated_at=now()
                WHERE id=%s RETURNING state''', (Jsonb(fields), job_id)).fetchone()
        if row is None: raise FileNotFoundError('Job not found')
        return row[0]

    def list(self, owner_id=None):
        with self.connect() as conn:
            rows = (conn.execute('SELECT state FROM video_reader_jobs ORDER BY created_at DESC') if owner_id is None else
                    conn.execute('SELECT state FROM video_reader_jobs WHERE owner_id=%s ORDER BY created_at DESC', (owner_id,))).fetchall()
        return [row[0] for row in rows]

    def write_artifact(self, job_id, name, content):
        if name not in ARTIFACTS: raise ValueError('Invalid artifact')
        with self.connect() as conn:
            conn.execute('''INSERT INTO video_reader_artifacts(job_id,name,content) VALUES (%s,%s,%s)
                ON CONFLICT(job_id,name) DO UPDATE SET content=excluded.content, updated_at=now()''', (job_id, name, content))

    def read_artifact(self, job_id, name):
        if name not in ARTIFACTS: raise ValueError('Invalid artifact')
        with self.connect() as conn:
            row = conn.execute('SELECT content FROM video_reader_artifacts WHERE job_id=%s AND name=%s', (job_id, name)).fetchone()
        if row is None: raise FileNotFoundError('Artifact not found')
        return row[0]

    def save_stage(self, job_id, artifacts, fields):
        if not set(artifacts).issubset(ARTIFACTS): raise ValueError('Invalid artifact')
        with self.connect() as conn:
            for name, content in artifacts.items():
                conn.execute('''INSERT INTO video_reader_artifacts(job_id,name,content) VALUES (%s,%s,%s)
                    ON CONFLICT(job_id,name) DO UPDATE SET content=excluded.content, updated_at=now()''', (job_id, name, content))
            row=conn.execute('UPDATE video_reader_jobs SET state=state || %s, updated_at=now() WHERE id=%s RETURNING state',
                             (Jsonb(fields),job_id)).fetchone()
            if row is None: raise FileNotFoundError('Job not found')
        return row[0]


def create_store(cfg):
    return PostgresStore(cfg.database_url) if cfg.database_url else FileStore(cfg.data_dir)
