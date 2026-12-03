"""Beta access control. No credentials or user content in security audit."""
import hashlib,hmac,secrets,time,re
from models import one
SCHEMA='''CREATE TABLE IF NOT EXISTS beta_users(username TEXT PRIMARY KEY, territory TEXT NOT NULL, salt TEXT NOT NULL, digest TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, failures INTEGER DEFAULT 0, locked_until INTEGER DEFAULT 0, generation TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS beta_audit(id INTEGER PRIMARY KEY, actor TEXT NOT NULL, event TEXT NOT NULL, outcome TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS beta_fetches(id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES p_files(id), url TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS beta_public_releases(id INTEGER PRIMARY KEY,dataset TEXT NOT NULL,sha TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(dataset,sha));
CREATE TABLE IF NOT EXISTS beta_public_chunks(id INTEGER PRIMARY KEY,release INTEGER NOT NULL REFERENCES beta_public_releases(id),position INTEGER NOT NULL,locator TEXT NOT NULL,body TEXT NOT NULL);'''
def setup(c):
    c.executescript(SCHEMA)
    if 'owner' not in [r[1] for r in c.execute('PRAGMA table_info(p_threads)')]:c.execute("ALTER TABLE p_threads ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
    if 'mode' not in [r[1] for r in c.execute('PRAGMA table_info(p_threads)')]:c.execute("ALTER TABLE p_threads ADD COLUMN mode TEXT NOT NULL DEFAULT 'protected'")
def digest(password,salt):return hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),600000).hex()
def add_user(c,username,territory,password):
    if not re.fullmatch(r'[a-zA-Z0-9_.-]{3,64}',username):raise ValueError('Login: 3-64 Latin letters, numbers or ._-')
    if len(password)<12 or len(password)>200:raise ValueError('Password: 12-200 characters')
    salt=secrets.token_hex(16)
    c.execute('INSERT INTO beta_users(username,territory,salt,digest,generation) VALUES(?,?,?,?,?) ON CONFLICT(username) DO UPDATE SET territory=excluded.territory,salt=excluded.salt,digest=excluded.digest,generation=excluded.generation,enabled=1,failures=0,locked_until=0',(username,territory,salt,digest(password,salt),secrets.token_hex(16)))
def authenticate(c,username,password):
    u=one(c,'SELECT * FROM beta_users WHERE username=?',(username,));now=int(time.time())
    candidate=digest(password[:200],u['salt'] if u else '0'*32)
    if not u or not u['enabled'] or u['locked_until']>now or not hmac.compare_digest(candidate,u['digest']) or len(password)>200:
        if u and u['locked_until']<=now:
            n=u['failures']+1;c.execute('UPDATE beta_users SET failures=?,locked_until=? WHERE username=?',(0 if n>=5 else n,now+300 if n>=5 else 0,username))
        audit(c,username if u else '-', 'login','denied');return None
    c.execute('UPDATE beta_users SET failures=0,locked_until=0 WHERE username=?',(username,));audit(c,username,'login','ok');return u
def audit(c,actor,event,outcome):c.execute('INSERT INTO beta_audit(actor,event,outcome) VALUES(?,?,?)',(actor,event,outcome))
