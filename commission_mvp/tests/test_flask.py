import pytest
pytest.importorskip('flask')
from app import create_app
from models import db,one
@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY',raising=False); a=create_app(tmp_path/'web.db'); a.config['TESTING']=True
    return a.test_client()
def token(c):
    c.get('/')
    with c.session_transaction() as s: return s['csrf']
def switch(c,role): return c.post('/role',data={'csrf':token(c),'role':role})
def test_boot(client):
    r=client.get('/'); assert r.status_code==200 and 'Demo Mode'.encode() in r.data
    assert client.post('/admin/sample',data={'csrf':token(client)}).status_code==403
    assert client.post('/role',data={'role':'Аналитик'}).status_code==400

def test_sample_flow(client):
    switch(client,'Администратор'); assert client.post('/admin/sample',data={'csrf':token(client)}).status_code==302
    with db(client.application.config['DATABASE']) as c: sid=one(c,"SELECT id FROM signals WHERE rule='R2'")['id']
    switch(client,'Аналитик'); r=client.post(f'/signals/{sid}/problem',data={'csrf':token(client)},follow_redirects=True); assert r.status_code==200 and 'Трекер'.encode() in r.data
    with db(client.application.config['DATABASE']) as c: pid=one(c,'SELECT id FROM problems')['id']
    assert client.post(f'/problems/{pid}/report',data={'csrf':token(client)}).data.startswith(b'PK')
    assert client.post('/api/ai/task',json={'problem_id':pid,'task':'explain_signal'},headers={'X-CSRF-Token':token(client)}).status_code==400
