"""Separate public intelligence storage. No import of the management database."""
import os, sqlite3, json, time, hashlib, re, uuid
from pathlib import Path
from contextlib import contextmanager
ROOT=Path(__file__).resolve().parents[1]
def location(management_path=None):
    if management_path is not None:
        p=Path(management_path); return p.with_name(p.stem+'.intel.sqlite')
    p=Path(os.getenv('DB_PATH',str(ROOT/'data'/'demo_v52.db')));return Path(os.getenv('INTEL_DB_PATH',str(p.with_name(p.stem+'.intel.sqlite'))))
SCHEMA='''
CREATE TABLE IF NOT EXISTS releases(id INTEGER PRIMARY KEY, dataset TEXT NOT NULL, url TEXT NOT NULL, sha TEXT NOT NULL, acquired REAL NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, raw BLOB NOT NULL, UNIQUE(dataset,sha));
CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY, release_id INTEGER NOT NULL REFERENCES releases(id), indicator TEXT NOT NULL, territory TEXT NOT NULL, year INTEGER NOT NULL, value REAL, unit TEXT NOT NULL, locator TEXT NOT NULL, UNIQUE(release_id,indicator,territory,year));
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, url TEXT NOT NULL, sha TEXT NOT NULL, title TEXT NOT NULL, acquired REAL NOT NULL, raw BLOB NOT NULL, UNIQUE(url,sha));
CREATE TABLE IF NOT EXISTS fragments(id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id), locator TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, question TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'queued', checkpoint TEXT NOT NULL DEFAULT '{}', result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL, lease REAL NOT NULL DEFAULT 0, token TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, snapshot TEXT NOT NULL DEFAULT '', approved_at REAL);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(state,created);
CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(owner,created);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, job_id TEXT, stage TEXT NOT NULL, detail TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS source_state(key TEXT PRIMARY KEY, url TEXT NOT NULL, checked REAL NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL);
'''
@contextmanager
def connect(path):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path,timeout=15);c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA busy_timeout=15000')
        yield c;c.commit()
    except BaseException:c.rollback();raise
    finally:c.close()
# Full-text index over document fragments (unicode61 folds Cyrillic case; prefix
# queries cover Russian word endings). Triggers keep it in sync with fragments.
FTS='''
CREATE VIRTUAL TABLE IF NOT EXISTS fragments_fts USING fts5(body, content='fragments', content_rowid='id', tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS fragments_ai AFTER INSERT ON fragments BEGIN INSERT INTO fragments_fts(rowid, body) VALUES (new.id, new.body); END;
CREATE TRIGGER IF NOT EXISTS fragments_ad AFTER DELETE ON fragments BEGIN INSERT INTO fragments_fts(fragments_fts, rowid, body) VALUES ('delete', old.id, old.body); END;
CREATE TRIGGER IF NOT EXISTS fragments_au AFTER UPDATE ON fragments BEGIN INSERT INTO fragments_fts(fragments_fts, rowid, body) VALUES ('delete', old.id, old.body); INSERT INTO fragments_fts(rowid, body) VALUES (new.id, new.body); END;
'''
FTS_VERSION=1
def setup(path):
    with connect(path) as c:
        c.execute('PRAGMA journal_mode=WAL');c.executescript(SCHEMA);c.executescript(FTS)
        if c.execute('PRAGMA user_version').fetchone()[0]<FTS_VERSION:
            # Index fragments saved before the index existed (6.0 databases).
            c.execute("INSERT INTO fragments_fts(fragments_fts) VALUES('rebuild')");c.execute(f'PRAGMA user_version={FTS_VERSION}')
    try:Path(path).chmod(0o600)
    except OSError:pass
def dump(x):return json.dumps(x,ensure_ascii=False,allow_nan=False)
def data():return json.loads((ROOT/'data/demo/atlas_public.json').read_text(encoding='utf8'))
def snapshot(c):
    return hashlib.sha256(dump([list(r) for r in c.execute('SELECT dataset,MAX(id) FROM releases WHERE status="validated" GROUP BY dataset ORDER BY dataset')]+[list(r) for r in c.execute('SELECT url,MAX(id) FROM documents GROUP BY url ORDER BY url')]).encode()).hexdigest()
def enqueue(path,owner,kind,question):
    if kind not in ('research','sync'):raise ValueError('Неизвестная задача.')
    question=' '.join(question.split())
    if not question or len(question)>2000:raise ValueError('Введите вопрос до 2000 символов.')
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');snap=snapshot(c);finger=hashlib.sha256(f'{kind}|{question.casefold()}|{snap}'.encode()).hexdigest()
        states="('queued','running')" if kind=='sync' else "('queued','running','ready','approved')"
        old=c.execute(f"SELECT id FROM jobs WHERE owner=? AND fingerprint=? AND state IN {states} ORDER BY created DESC LIMIT 1",(owner,finger)).fetchone()
        if old:return old[0]
        if c.execute("SELECT COUNT(*) FROM jobs WHERE owner=? AND state IN ('queued','running')",(owner,)).fetchone()[0]>=3:raise ValueError('Уже есть три активные задачи.')
        jid=uuid.uuid4().hex;now=time.time();c.execute('INSERT INTO jobs(id,owner,kind,question,fingerprint,state,created,updated,snapshot) VALUES(?,?,?,?,?,?,?,?,?)',(jid,owner,kind,question,finger,'queued',now,now,snap));return jid
def acquire(path):
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE');now=time.time()
        c.execute("UPDATE jobs SET state='failed',error='Лимит восстановления исчерпан',updated=? WHERE state='running' AND lease<? AND attempts>=3",(now,now))
        j=c.execute("SELECT * FROM jobs WHERE state='queued' OR (state='running' AND lease<?) ORDER BY created LIMIT 1",(now,)).fetchone()
        if not j:return None
        token=uuid.uuid4().hex;c.execute("UPDATE jobs SET state='running',lease=?,token=?,attempts=attempts+1,updated=? WHERE id=?",(now+180,token,now,j['id']));return dict(j,token=token)
def save(path,j,stage,cp,state='running',result=None,error=None):
    with connect(path) as c:
        cur=c.execute("UPDATE jobs SET stage=?,checkpoint=?,state=?,result=COALESCE(?,result),error=?,lease=?,updated=? WHERE id=? AND token=? AND state='running'",(stage,dump(cp),state,dump(result) if result is not None else None,error,time.time()+180,time.time(),j['id'],j['token']))
        if cur.rowcount!=1:raise InterruptedError('Задание отменено или передано другому worker.')
        c.execute('INSERT INTO events(job_id,stage,detail,at) VALUES(?,?,?,?)',(j['id'],stage,state,time.time()))
HIDDEN_OWNERS=('__scheduler__','__evaluation__')
def action(path,owner,jid,op,reviewer=False):
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE')
        # Cancel/resume: only the author. Approve: the National Commission for any research job.
        if op=='approve' and reviewer:j=c.execute("SELECT * FROM jobs WHERE id=? AND kind='research'",(jid,)).fetchone()
        else:j=c.execute('SELECT * FROM jobs WHERE id=? AND owner=?',(jid,owner)).fetchone()
        if not j:raise PermissionError('Нет доступа к исследованию.')
        if op=='cancel' and j['state'] in ('queued','running'):c.execute("UPDATE jobs SET state='cancelled',updated=? WHERE id=?",(time.time(),jid))
        elif op=='resume' and j['state'] in ('cancelled','failed','partial'):
            cp=json.loads(j['checkpoint'])
            if j['kind']=='sync':cp['done']={k:v for k,v in cp.get('done',{}).items() if v.get('status') in ('received','validated')}
            elif j['state']!='cancelled':
                # Keep what was already investigated; redo only the synthesis.
                cp={k:v for k,v in cp.items() if k in ('plan','question','scope','ledger','journal','notes','findings','investigated','web_calls','fetches')}
            c.execute("UPDATE jobs SET state='queued',attempts=0,error=NULL,checkpoint=?,updated=? WHERE id=?",(dump(cp),time.time(),jid))
        elif op=='approve' and reviewer and j['state']=='ready':c.execute("UPDATE jobs SET state='approved',approved_at=?,updated=? WHERE id=?",(time.time(),time.time(),jid))
        else:raise ValueError('Действие недоступно для текущего статуса.')
def jobs(path,owner,everyone=False,limit=100):
    """Own jobs; with everyone=True (National Commission) also research of all users.
    Research runs only on open data with the author's consent, so sharing it upward is safe."""
    cols='id,owner,kind,question,state,stage,created,updated,error'
    with connect(path) as c:
        if everyone:
            q=f"SELECT {cols} FROM jobs WHERE owner=? OR (kind='research' AND owner NOT IN (?,?)) ORDER BY created DESC LIMIT ?"
            return [dict(r) for r in c.execute(q,(owner,*HIDDEN_OWNERS,limit))]
        return [dict(r) for r in c.execute(f'SELECT {cols} FROM jobs WHERE owner=? ORDER BY created DESC LIMIT ?',(owner,limit))]
def job(path,owner,jid,everyone=False):
    with connect(path) as c:
        r=c.execute('SELECT * FROM jobs WHERE id=? AND owner=?',(jid,owner)).fetchone()
        if not r and everyone:r=c.execute("SELECT * FROM jobs WHERE id=? AND kind='research'",(jid,)).fetchone()
        if not r:raise PermissionError('Нет доступа к исследованию.')
        d=dict(r);d['result']=json.loads(d['result']) if d['result'] else None;d.pop('token',None);d.pop('checkpoint',None);return d
