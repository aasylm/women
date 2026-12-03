import re,json,os,io
import pytest
from starlette.testclient import TestClient
from app import create_app
from models import db,one,rows
from services import portal as p,security as sec,assistant as ai,providers,public_sources as online
from openpyxl import Workbook
SECRET='CANARY_INTERNAL_9b7f52'
PW='synthetic-password-2026'
class Reply:
    status_code=200;ok=True
    def json(self):return {'choices':[{'message':{'content':'Тест ответа'},'finish_reason':'stop'}]}
@pytest.fixture
def secured(tmp_path,monkeypatch):
    monkeypatch.delenv('CODESPACES',raising=False);monkeypatch.delenv('PORTAL_HTTPS_ONLY',raising=False);monkeypatch.delenv('PROTECTED_AI_ENABLED',raising=False);monkeypatch.setenv('PUBLIC_AI_ENABLED','1');monkeypatch.setenv('PUBLIC_FREE_TEXT_ENABLED','1');monkeypatch.setenv('GROQ_API_KEY','test-only')
    path=tmp_path/'secure.db';app=create_app(path)
    with db(path) as c:
        for user,territory in [('national',p.NATIONAL),('abay','Абай'),('abay2','Абай'),('akmola','Акмолинская')]:sec.add_user(c,user,territory,PW)
    return app,path

def login(app,user):
    c=TestClient(app);csrf=re.search('name="csrf" value="([^\"]+)"',c.get('/login').text)[1];r=c.post('/login',data={'csrf':csrf,'username':user,'password':PW},follow_redirects=False);assert r.status_code==303,r.text;return c

def post(c,op,data=None,files=None):
    csrf=re.search('name="csrf" value="([^\"]+)"',c.get('/').text)[1]
    return c.post('/do/'+op,data={'csrf':csrf,**(data or {})},files=files,follow_redirects=False)
def obj(r):assert r.status_code==303,r.text;return int(r.headers['location'].split('/')[-1])
def upload(c,title=SECRET):return obj(post(c,'upload',{'kind':'document','category':'Отчёт','title':title,'demo_only':'1','public':'on'}, {'file':('test.txt',SECRET.encode())}))

def test_auth_required_and_no_switch(secured):
    app,path=secured;c=TestClient(app)
    for url in ('/','/documents','/download/goals','/assistant','/online'):
        r=c.get(url,follow_redirects=False);assert r.status_code==303 and r.headers['location']=='/login'
    c=login(app,'abay');assert post(c,'scope',{'scope':p.NATIONAL}).status_code==403
    assert c.get('/goal-new').status_code==403
    assert 'no-store' in c.get('/documents').headers['cache-control']

def test_documents_no_national_or_cross_region_read(secured):
    app,path=secured;a=login(app,'abay');f=upload(a)
    assert SECRET in a.get('/document/'+str(f)).text and a.get('/download/file/'+str(f)).content==SECRET.encode()
    for user in ('national','akmola'):
        b=login(app,user);assert SECRET not in b.get('/documents').text
        for url in ('/document/','/download/file/','/download/preview/'):
            assert b.get(url+str(f)).status_code==403
    with db(path) as c:assert one(c,'SELECT public FROM p_files WHERE id=?',(f,))['public']==0

def test_requires_demo_confirmation(secured):
    app,path=secured;a=login(app,'abay');r=post(a,'upload',{'kind':'document','category':'Отчёт'}, {'file':('x.txt',SECRET.encode())});assert r.status_code==400
    with db(path) as c:assert not one(c,'SELECT id FROM p_files')

def test_public_payload_no_private_objects(secured,monkeypatch):
    app,path=secured;c=login(app,'abay');upload(c)
    plan=obj(post(c,'plan-create',{'title':SECRET,'year':2027}));calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    r=post(c,'plan-ai',{'id':plan,'question':'Проверь план'});assert r.status_code==303 and not calls
    # Closed context is not transmitted even if a client forges a public mode flag on contextual analysis.
    assert post(c,'plan-ai',{'id':plan,'question':'Проверь план','public_mode':'1','consent':'1'}).status_code==403
    assert not calls
    r=post(c,'chat',{'question':'Какие KPI по оплате труда?','public_mode':'1','consent':'1'});assert r.status_code==303
    assert len(calls)==1
    payload=json.dumps(calls[0],ensure_ascii=False);assert SECRET not in payload and 'Абай' not in payload and 'tools' not in calls[0]
    with db(path) as x:assert SECRET not in json.dumps(rows(x,'SELECT * FROM beta_audit'),ensure_ascii=False)

def test_closed_chat_and_thread_isolation(secured,monkeypatch):
    app,path=secured;c=login(app,'abay');upload(c);calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    r=post(c,'chat',{'question':SECRET});assert r.status_code==303 and not calls
    tid=r.headers['location'].split('=')[-1]
    assert SECRET in c.get('/assistant?thread='+tid).text
    assert post(c,'chat',{'question':'Открытый вопрос','thread':tid,'public_mode':'1','consent':'1'}).status_code==400 and not calls
    b=login(app,'abay2');assert b.get('/assistant?thread='+tid).status_code==403
    with db(path) as x:m=one(x,'SELECT id FROM p_messages WHERE thread=?',(tid,))['id']
    assert b.get('/download/brief/'+str(m)).status_code==403

def test_web_fixed_topic_does_not_send_context(secured,monkeypatch):
    app,path=secured;c=login(app,'national');upload(c);calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    assert post(c,'online-search',{'topic':SECRET}).status_code==400 and not calls
    assert post(c,'online-search',{'topic':'wages','question':SECRET}).status_code==303
    assert len(calls)==1 and calls[0]['tools']==[{'type':'browser_search'}] and SECRET not in json.dumps(calls[0],ensure_ascii=False)

def test_bns_index_only_connector_data(secured,monkeypatch):
    app,path=secured;c=login(app,'national');upload(c);w=Workbook();w.active.append(['Год','Гендерный разрыв в оплате труда']);w.active.append([2025,28.2]);b=io.BytesIO();w.save(b);name,url,fn=online.BNS['gap'];data=b.getvalue()
    monkeypatch.setattr(online,'fetch_bns',lambda d:(name,url,fn,data));calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    f=obj(post(c,'bns-fetch',{'dataset':'gap'}));assert url in c.get('/document/'+str(f)).text
    assert c.get('/download/file/'+str(f)).content==data
    assert post(c,'chat',{'question':'Что известно о разрыве в оплате труда?','public_mode':'1','consent':'1'}).status_code==303
    raw=json.dumps(calls[0],ensure_ascii=False);assert 'BNS:' in raw and '28.2' in raw and SECRET not in raw
    with db(path) as x:assert not one(x,'SELECT id FROM p_stats');assert one(x,'SELECT id FROM beta_public_releases')

def test_protected_provider_no_fallback(secured,monkeypatch):
    app,path=secured;c=login(app,'national');calls=[];monkeypatch.setenv('PROTECTED_AI_ENABLED','1');monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append('groq') or Reply()))
    class S:
        trust_env=True
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def post(self,url,**kw):
            calls.append(url);assert not self.trust_env and kw['allow_redirects']==False
            raise providers.requests.ConnectionError('mock')
    monkeypatch.setattr(providers.requests,'Session',S)
    r=post(c,'chat',{'question':'Закрытый вопрос '+SECRET});assert r.status_code==200 and 'Передача в Groq запрещена' in r.text
    assert calls==['http://127.0.0.1:11434/v1/chat/completions']

def test_strict_public_mode(secured,monkeypatch):
    app,path=secured;c=login(app,'national');monkeypatch.setenv('PUBLIC_FREE_TEXT_ENABLED','0');calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    assert post(c,'chat',{'question':SECRET,'public_mode':'1','consent':'1'}).status_code==403 and not calls
    assert post(c,'online-search',{'topic':'family'}).status_code==303 and len(calls)==1

def test_logout_revokes_cookie(secured):
    app,path=secured;c=login(app,'national');old=c.cookies.get('commission_v51');assert post(c,'logout').status_code==303
    b=TestClient(app);b.cookies.set('commission_v51',old);assert b.get('/documents',follow_redirects=False).status_code==303

def test_draft_plan_only_owner_then_shared_readonly(secured):
    app,path=secured;a=login(app,'abay');n=login(app,'national');plan=obj(post(a,'plan-create',{'title':SECRET,'year':2027}))
    assert SECRET not in n.get('/plans').text and n.get('/plan/'+str(plan)).status_code==403
    assert post(n,'action-add',{'plan':plan,'title':'Cannot edit'}).status_code==403
    assert post(a,'action-add',{'plan':plan,'title':'Учебное мероприятие','owner':'Учебный орган','deadline':'2027-12-31','metric':'Участницы','unit':'человек','target':10}).status_code==303
    assert post(a,'plan-activate',{'id':plan,'basis':'Учебный план'}).status_code==303
    assert n.get('/plan/'+str(plan)).status_code==200
    assert post(n,'action-add',{'plan':plan,'title':'Cannot edit'}).status_code==403
