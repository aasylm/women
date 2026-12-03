"""Versioned, non-destructive seed. Only aggregate project-derived extracts."""
import json
from config import ROOT
from models import rows,one
from services.validation import insert
from services.signals_service import refresh
from services.retrieval_service import stems
SEED=ROOT/'data/demo/seed.json'
def initialize(c):
    c.execute('CREATE TABLE IF NOT EXISTS demo_content(key TEXT PRIMARY KEY,payload TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS analyst_sessions(id INTEGER PRIMARY KEY,task TEXT,question TEXT,scope TEXT,context_hash TEXT,result TEXT,status TEXT DEFAULT "draft",reviewed TEXT DEFAULT "",created TEXT DEFAULT CURRENT_TIMESTAMP)')
    c.execute('CREATE TABLE IF NOT EXISTS case_links(code TEXT PRIMARY KEY,problem_id INTEGER UNIQUE REFERENCES problems(id))')
    if one(c,"SELECT value FROM settings WHERE key='demo_seed_v2'"): return
    d=json.loads(SEED.read_text(encoding='utf-8'))
    for t in ('indicators','indicator_values','gggi_overall','gggi_components'): insert(c,t,d[t])
    for k in ('registry','knowledge','kpi','metadata','monitor','source_status','subindices','indices'):
        c.execute('INSERT OR IGNORE INTO demo_content VALUES(?,?)',(k,json.dumps(d[k],ensure_ascii=False)))
    for x in d['registry']:
        c.execute('INSERT OR IGNORE INTO recommendations(id,title,status,source,priority,details) VALUES(?,?,?,?,?,?)',(x['id'],x['title'],x['status'],x['source']+' · '+x['locator'],'',x['details']+' '+x['action']))
    for x in d['knowledge']:
        id='demo-'+x['id']; c.execute('INSERT OR IGNORE INTO documents(id,title,type,organ,revision,url,verification,level) VALUES(?,?,?,?,?,?,?,?)',(id,x['title'],x['category'],'Материалы проекта','2026-11',x['url'],x['verification'],4))
        if not one(c,'SELECT id FROM document_versions WHERE document_id=?',(id,)):
            vid=c.execute('INSERT INTO document_versions(document_id,revision,filename) VALUES(?,?,?)',(id,'2026-11',x['source'])).lastrowid
            fid=c.execute('INSERT INTO fragments(version_id,locator,text) VALUES(?,?,?)',(vid,x['locator'],x['kind']+' · '+x['text'])).lastrowid
            c.execute('INSERT INTO fragments_fts(rowid,body) VALUES(?,?)',(fid,' '.join(stems(x['text']+' '+x['title']))))
    for x in d['metadata']:
        c.execute('INSERT OR IGNORE INTO documents(id,title,type,url,verification,level) VALUES(?,?,?,?,?,?)',(x['id'],x['title'],x['category'],x['url'],'Только ссылка; полный текст не загружен',1 if x['id']!='ilo' else 2))
    c.execute("INSERT INTO settings VALUES('demo_seed_v2','1')")
    refresh(c)
def content(c,key,default=None):
    x=one(c,'SELECT payload FROM demo_content WHERE key=?',(key,)); return json.loads(x['payload']) if x else default
