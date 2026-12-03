import sqlite3, json
from contextlib import contextmanager
from config import DB_PATH
SCHEMA='''
CREATE TABLE IF NOT EXISTS indicators(id TEXT PRIMARY KEY,name TEXT NOT NULL,direction TEXT NOT NULL CHECK(direction IN ('higher','lower')),unit TEXT NOT NULL,category TEXT NOT NULL,kind TEXT NOT NULL,frequency_months INTEGER NOT NULL,source TEXT NOT NULL,base_year INTEGER);
CREATE TABLE IF NOT EXISTS indicator_values(id INTEGER PRIMARY KEY,indicator_id TEXT NOT NULL REFERENCES indicators(id),year INTEGER NOT NULL,value REAL,kind TEXT NOT NULL CHECK(kind IN ('actual','official','project')),source TEXT NOT NULL,locator TEXT NOT NULL DEFAULT '',verification TEXT NOT NULL DEFAULT 'unverified',UNIQUE(indicator_id,year,kind,source));
CREATE TABLE IF NOT EXISTS gggi_overall(year INTEGER PRIMARY KEY,rank INTEGER,score REAL,source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gggi_components(year INTEGER NOT NULL,component TEXT NOT NULL,score REAL,national_value REAL,source TEXT NOT NULL,PRIMARY KEY(year,component));
CREATE TABLE IF NOT EXISTS recommendations(id TEXT PRIMARY KEY,title TEXT NOT NULL,status TEXT NOT NULL,source TEXT NOT NULL,priority TEXT DEFAULT '',details TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,title TEXT NOT NULL,type TEXT DEFAULT '',organ TEXT DEFAULT '',number TEXT DEFAULT '',date TEXT DEFAULT '',revision TEXT DEFAULT '',url TEXT DEFAULT '',verification TEXT DEFAULT 'unverified',level INTEGER DEFAULT 4);
CREATE TABLE IF NOT EXISTS document_versions(id INTEGER PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),revision TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP,filename TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fragments(id INTEGER PRIMARY KEY,version_id INTEGER REFERENCES document_versions(id),locator TEXT NOT NULL,text TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS fragments_fts USING fts5(body,tokenize='unicode61');
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL,rule TEXT NOT NULL,indicator_id TEXT,description TEXT NOT NULL,calculation TEXT NOT NULL,active INTEGER DEFAULT 1,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS problems(id INTEGER PRIMARY KEY,signal_id INTEGER UNIQUE REFERENCES signals(id),indicator_id TEXT,title TEXT NOT NULL,description TEXT DEFAULT '',scale TEXT DEFAULT '',evidence TEXT DEFAULT 'сигнал',lead TEXT DEFAULT '',problem_status TEXT DEFAULT 'данных недостаточно',action_status TEXT DEFAULT 'не начато',links TEXT DEFAULT '',version INTEGER DEFAULT 1,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS commission_recommendations(id INTEGER PRIMARY KEY,problem_id INTEGER REFERENCES problems(id),token TEXT UNIQUE NOT NULL,text TEXT NOT NULL,recipient TEXT NOT NULL,deadline TEXT NOT NULL,response TEXT DEFAULT '',reason TEXT DEFAULT '',review_date TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS ai_analyses(id INTEGER PRIMARY KEY,problem_id INTEGER REFERENCES problems(id),task TEXT NOT NULL,context_hash TEXT NOT NULL,result TEXT NOT NULL,status TEXT DEFAULT 'draft',reviewed_text TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS action_log(id INTEGER PRIMARY KEY,actor TEXT NOT NULL,entity TEXT NOT NULL,entity_id TEXT NOT NULL,old_value TEXT,new_value TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
'''
@contextmanager
def db(path=None):
    path=path or DB_PATH
    from pathlib import Path
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path,timeout=30); c.row_factory=sqlite3.Row
    try:Path(path).chmod(0o600)
    except OSError:pass
    c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA busy_timeout=30000')
    try:
        yield c; c.commit()
    except Exception:
        c.rollback(); raise
    finally: c.close()
def init(c): c.executescript(SCHEMA)
def rows(c,sql,args=()): return [dict(x) for x in c.execute(sql,args)]
def one(c,sql,args=()):
    x=c.execute(sql,args).fetchone(); return dict(x) if x else None
def log(c,actor,entity,id,old,new):
    c.execute('INSERT INTO action_log(actor,entity,entity_id,old_value,new_value) VALUES(?,?,?,?,?)',(actor,entity,str(id),json.dumps(old,ensure_ascii=False),json.dumps(new,ensure_ascii=False)))
