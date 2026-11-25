import json
import os
from pathlib import Path
import sqlite3
from datetime import datetime, timezone
from .model import Config, SCHEMA_VERSION, sha256


def now():
    return datetime.now(timezone.utc).isoformat()


class JobLock:
    """OS advisory byte lock; released even on process termination (no stale lock deletion)."""
    def __init__(self, job):
        self.path = Path(job)/'run.lock'

    def __enter__(self):
        self.f = open(self.path, 'a+b')
        try:
            if self.path.stat().st_size == 0:
                self.f.write(b'0'); self.f.flush()
            self.f.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            self.f.close()
            raise RuntimeError('This job is already running or being exported') from e
        return self

    def __exit__(self, *args):
        self.f.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        self.f.close()


class Store:
    @classmethod
    def create(cls, job, source, config, document, blocks):
        job = Path(job).resolve()
        job.mkdir(parents=True, exist_ok=True)
        db = job/'state.sqlite3'
        if db.exists():
            raise FileExistsError('Job already exists; use resume')
        s = cls(job)
        s.db.executescript('''
            CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE blocks(id TEXT PRIMARY KEY, seq INTEGER UNIQUE, source TEXT NOT NULL,
                kind TEXT, location TEXT, meta TEXT, translation TEXT, status TEXT NOT NULL,
                flags TEXT NOT NULL DEFAULT '[]', updated TEXT);
            CREATE TABLE attempts(n INTEGER PRIMARY KEY, block_id TEXT, created TEXT,
                translation TEXT, flags TEXT, details TEXT);
        ''')
        metadata = dict(schema=SCHEMA_VERSION, source=str(Path(source).resolve()),
                        source_hash=sha256(source), config=config.to_dict(), document=document,
                        created=now(), model_digest=None)
        with s.db:
            for key,value in metadata.items(): s.set_meta(key,value)
            for i,b in enumerate(blocks):
                s.db.execute('INSERT INTO blocks(id,seq,source,kind,location,meta,status) VALUES(?,?,?,?,?,?,?)',
                             (b.id,i,b.text,b.kind,b.location,json.dumps(b.meta,ensure_ascii=False),'pending'))
        return s

    @classmethod
    def open(cls, job):
        if not (Path(job)/'state.sqlite3').is_file():
            raise FileNotFoundError('No prepared job at this path')
        s=cls(job)
        if s.meta('schema') != SCHEMA_VERSION:
            s.close(); raise ValueError('Unsupported job schema; prepare a new job')
        return s

    def __init__(self, job):
        self.job = Path(job).resolve()
        self.db = sqlite3.connect(self.job/'state.sqlite3', timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')

    def meta(self, key):
        row = self.db.execute('SELECT value FROM metadata WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_meta(self,key,value):
        self.db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',(key,json.dumps(value,ensure_ascii=False)))

    @property
    def config(self): return Config(**self.meta('config'))

    def validate(self, config=None):
        if sha256(self.meta('source')) != self.meta('source_hash'):
            raise ValueError('Source changed since prepare; create a new job')
        snapshot=self.meta('snapshot')
        if snapshot and (not (self.job/snapshot).is_file() or sha256(self.job/snapshot)!=self.meta('source_hash')):
            raise ValueError('Snapshot changed since prepare; create a new job')
        if config is not None and config.to_dict() != self.meta('config'):
            raise ValueError('Configuration changed; create a new job')

    def rows(self):
        result=[]
        for r in self.db.execute('SELECT * FROM blocks ORDER BY seq'):
            row=dict(r);row['meta']=json.loads(row['meta']);row['flags']=json.loads(row['flags'])
            result.append(row)
        return result

    def rows_for(self,ids):
        ids=list(dict.fromkeys(ids))
        if not ids:return {}
        result={}
        for r in self.db.execute('SELECT * FROM blocks WHERE id IN ('+','.join('?' for _ in ids)+')',ids):
            row=dict(r);row['meta']=json.loads(row['meta']);row['flags']=json.loads(row['flags']);result[row['id']]=row
        if set(result)!=set(ids):raise KeyError('Missing requested block')
        return result

    def save_result(self, bid, translation, flags, details, status=None):
        if not self.db.execute('SELECT 1 FROM blocks WHERE id=?',(bid,)).fetchone():
            raise KeyError(bid)
        if not translation.strip() and status != 'error':
            raise ValueError('Empty result cannot be saved as translated')
        status=status or ('needs_review' if flags else 'done')
        with self.db:
            self.db.execute('UPDATE blocks SET translation=?,status=?,flags=?,updated=? WHERE id=?',
                            (translation,status,json.dumps(flags,ensure_ascii=False),now(),bid))
            self.db.execute('INSERT INTO attempts(block_id,created,translation,flags,details) VALUES(?,?,?,?,?)',
                            (bid,now(),translation,json.dumps(flags,ensure_ascii=False),json.dumps(details,ensure_ascii=False)))

    def review(self,bid,text,note):
        if not text.strip() or not note.strip():
            raise ValueError('A nonempty translation and review note are required')
        self.save_result(bid,text,[],{'human_review':note},status='approved')

    def close(self): self.db.close()
    def __enter__(self): return self
    def __exit__(self,*args): self.close()
