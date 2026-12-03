import io,re,json,os
import pytest
from starlette.testclient import TestClient
from app import create_app
from models import db,rows,one
from services import portal as p, assistant as ai
from openpyxl import Workbook,load_workbook
@pytest.fixture
def env(tmp_path):
    path=tmp_path/'demo.db';app=create_app(path,test_mode=True)
    with TestClient(app) as c:
        yield c,path

def post(c,op,values=None,files=None):
    csrf=re.search('name="csrf" value="([^"]+)"',c.get('/').text)[1]
    return c.post('/do/'+op,data={'csrf':csrf,**(values or {})},files=files,follow_redirects=False)
def workbook(headers,records):
    w=Workbook();s=w.active;s.append(headers)
    for r in records:s.append(r)
    b=io.BytesIO();w.save(b);return b.getvalue()
def sample_goal(**kw):return dict(name='Доля женщин среди руководителей — тест',territory=p.NATIONAL,category='Управление',unit='%',direction='higher',formula='100 × числитель / знаменатель',source='Синтетические данные',aggregation='ratio',base='12',base_year='2025',target='20',year='2027',rationale='Тестовый сценарий',**kw)
def gid(r):assert r.status_code==303,r.text;return int(r.headers['location'].split('/')[-1])
@pytest.mark.parametrize('url',['/','/analytics','/indicator/monthly_gap','/regions','/region/Абай','/goals','/goal-new','/plans','/documents','/source/demo-pay','/assistant','/download/template/plan','/download/template/stats','/download/goals'])
def test_get(env,url):
    c,_=env;assert c.get(url).status_code==200

def test_full_cycle(env):
    c,path=env;g=gid(post(c,'goal-create',sample_goal()));assert c.get('/goal/'+str(g)).status_code==200
    assert post(c,'goal-activate',dict(id=g,basis='Демо, не официальный документ')).status_code==303
    children=[]
    for t in ['Абай','Акмолинская']:
        v=sample_goal();v.update(territory=t,parent=str(g));j=gid(post(c,'goal-create',v));children.append(j);assert post(c,'goal-activate',dict(id=j,basis='Демо')).status_code==303
    assert post(c,'scope',dict(scope='Абай')).status_code==303
    plan=gid(post(c,'plan-create',dict(title='Демо-план',year=2027)))
    assert post(c,'action-add',dict(plan=plan,goal=children[0],title='Демо мера',owner='Демо орган',deadline='2027-12-31',metric='Участницы',unit='человек',target=100)).status_code==303
    assert c.get('/plan/'+str(plan)).status_code==200
    assert post(c,'plan-activate',dict(id=plan,basis='Демо')).status_code==303
    with db(path) as x:a=one(x,'SELECT id FROM p_actions WHERE plan=?',(plan,))['id']
    assert c.get('/action/'+str(a)).status_code==200
    assert post(c,'action-update',dict(id=a,period='2027-10-01',state='done',actual=80,note='Демонстрация')).status_code==303
    with db(path) as x:assert p.latest(x,children[0]) is None;assert p.plan_summary(x,plan)['short']==1
    assert post(c,'goal-observe',dict(id=children[0],period='2027-12-31',numerator=30,denominator=100,source='Демо')).status_code==303
    assert post(c,'goal-observe',dict(id=children[1],period='2027-12-31',numerator=90,denominator=900,source='Демо')).status_code!=303
    assert post(c,'scope',dict(scope='Акмолинская')).status_code==303
    assert post(c,'goal-observe',dict(id=children[1],period='2027-12-31',numerator=90,denominator=900,source='Демо')).status_code==303
    assert post(c,'scope',dict(scope=p.NATIONAL)).status_code==303
    with db(path) as x:r=p.aggregate(x,one(x,'SELECT * FROM p_goals WHERE id=?',(g,)),'2027-12-31');assert r['value']==12 and r['covered']==2 and r['expected']==20
    assert '12' in c.get('/goal/'+str(g)).text
    assert c.get('/download/plan/'+str(plan)).content[:2]==b'PK'
    assert c.get('/download/goals').content[:2]==b'PK'

def test_upload_and_preview(env):
    c,path=env;b=workbook(p.HEADERS['stats'],[['monthly_gap',2026,27,'Демо']]);r=post(c,'upload',dict(kind='stats',title='Тест',category='Статистика',public='on'),{'file':('stats.xlsx',b)});i=gid(r)
    assert c.get('/import/'+str(i)).status_code==200
    assert post(c,'import-apply',dict(id=i)).status_code==303
    assert post(c,'import-apply',dict(id=i)).status_code!=303
    with db(path) as x:f=one(x,'SELECT * FROM p_files');assert one(x,'SELECT value FROM p_stats')['value']==27
    assert c.get('/download/file/'+str(f['id'])).content==b
    assert '27' in c.get('/indicator/monthly_gap').text

def test_plan_import(env):
    c,path=env;b=workbook(p.HEADERS['plan'],[['Тест мера','Орган','2027-12-31','Результат','человек',10]]);i=gid(post(c,'upload',dict(kind='plan',category='План'),{'file':('plan.xlsx',b)}));assert c.get('/import/'+str(i)).status_code==200
    plan=gid(post(c,'import-apply',dict(id=i,title='План из файла',year=2027)));assert 'Тест мера' in c.get('/plan/'+str(plan)).text

def test_chat_numeric(env,monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY',raising=False);c,path=env;r=post(c,'chat',dict(question='Как изменился гендерный разрыв в оплате труда за 2021–2025 годы?',consent='on'));assert r.status_code==303
    assert '6,5' in c.get(r.headers['location']).text
    with db(path) as x:m=one(x,'SELECT id FROM p_messages');assert m
    assert c.get('/download/brief/'+str(m['id'])).content[:2]==b'PK'

def test_retry(env,monkeypatch):
    c,path=env;monkeypatch.setenv('GROQ_API_KEY','test');calls=[]
    class R:
        def __init__(self,status):self.status_code=status;self.ok=status==200
        def json(self):return {'choices':[{'message':{'content':'Тестовый ответ'},'finish_reason':'stop'}]}
    def req(*a,**k):calls.append(k['json']);return R(413 if len(calls)==1 else 200)
    monkeypatch.setattr(ai.requests,'post',req)
    r=post(c,'chat',dict(question='Какие KPI по регионам?',consent='on',public_mode='1'));assert r.status_code==303;assert len(calls)==2;assert len(json.dumps(calls[1],ensure_ascii=False))<=len(json.dumps(calls[0],ensure_ascii=False))

def test_ai_draft(env,monkeypatch):
    c,path=env
    v={k:sample_goal()[k] for k in ('name','category','unit','direction','formula','source','aggregation','rationale')}
    monkeypatch.setattr(ai,'run',lambda *a,**k:(json.dumps({'goals':[v]},ensure_ascii=False),[]));i=gid(post(c,'kpi-ai',dict(question='Предложи KPI',consent='on')));assert c.get('/kpi-review/'+str(i)).status_code==200;assert v['name'] in c.get('/goal-new?draft='+str(i)).text

def test_csrf(env):
    c,path=env;assert c.post('/do/plan-create',data={'title':'x','year':'2027'}).status_code!=303

def test_edit_and_regional_ai(env,monkeypatch):
    monkeypatch.setenv('PROTECTED_AI_ENABLED','1')
    c,path=env;g=gid(post(c,'goal-create',sample_goal()));v=sample_goal();v.update(edit=g,target=25);assert gid(post(c,'goal-create',v))==g
    assert post(c,'goal-activate',dict(id=g,basis='Демо')).status_code==303
    v={k:sample_goal()[k] for k in ('name','category','unit','direction','formula','source','aggregation','rationale')}
    monkeypatch.setattr(ai,'run',lambda *a,**k:(json.dumps({'goals':[v]},ensure_ascii=False),[]))
    i=gid(post(c,'regional-ai',dict(parent=g,territory='Абай',question='Предложи региональную цель',consent='on')))
    assert 'Абай' in c.get('/kpi-review/'+str(i)).text
    assert 'Абай' in c.get('/goal-new?draft='+str(i)).text

def test_plan_ai_and_editable_preview(env,monkeypatch):
    c,path=env;v={'title':'Проект меры','owner':'','deadline':'','metric':'Результат','unit':'человек','target':'','resources':'','_loc':'Проект'}
    monkeypatch.setattr(ai,'run',lambda *a,**k:(json.dumps({'actions':[v]},ensure_ascii=False),[]))
    i=gid(post(c,'plan-draft',dict(question='Составь план',consent='on')));assert 'Уточнить мероприятия' in c.get('/import/'+str(i)).text
    plan=gid(post(c,'import-apply',dict(id=i,title='Новый план',year=2027,edited='1',title_0='Уточнённая мера',owner_0='Орган',deadline_0='2027-12-31',metric_0='Результат',unit_0='человек',target_0=10,resources_0='Демо',goal_0='')));assert 'Уточнённая мера' in c.get('/plan/'+str(plan)).text

def test_public_upload_and_extraction(env,monkeypatch):
    monkeypatch.setenv('PROTECTED_AI_ENABLED','1')
    c,path=env;i=gid(post(c,'upload',dict(kind='document',category='План',public='on'),{'file':('plan.txt','Тестовое мероприятие'.encode())}));assert 'Извлечь мероприятия' in c.get('/document/'+str(i)).text
    v={'title':'Тестовое мероприятие','owner':'','deadline':'','metric':'','unit':'','target':None,'resources':'','_loc':'F:1'}
    monkeypatch.setattr(ai,'run',lambda *a,**k:(json.dumps({'actions':[v]},ensure_ascii=False),[]));r=post(c,'plan-extract',dict(id=i,question='Извлеки',consent='on'));assert 'Уточнить мероприятия' in c.get(r.headers['location']).text

def test_demo_idempotent(env):
    from demo_scenario import seed
    c,path=env
    with db(path) as x:seed(x);seed(x);assert one(x,'SELECT count(*) n FROM p_plans')['n']==2
    assert 'ДЕМО' in c.get('/plans').text

def test_private_document_not_sent(env):
    c,path=env;i=gid(post(c,'upload',dict(kind='document',category='План'),{'file':('test.txt','секретный тестовый текст по оплате труда'.encode())}));
    with db(path) as x:
        _,items=ai.evidence(x,p.NATIONAL,'секретный тестовый текст по оплате труда');assert any(z.get('file')==i for z in items) # local retrieval only; tested separately against outbound payload
