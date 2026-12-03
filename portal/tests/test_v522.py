import json,re
from html.parser import HTMLParser
from test_security import secured,login,post,obj,upload,SECRET,Reply
from services import providers,public_analytics
from models import db,one

class Forms(HTMLParser):
    def __init__(self,text):
        super().__init__();self.forms={};self.current=None;self.feed(text)
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='form':self.current=a.get('action');self.forms[self.current]={}
        if tag=='input' and self.current and a.get('name'):self.forms[self.current][a['name']]=a
    def handle_endtag(self,tag):
        if tag=='form':self.current=None

def test_zko_public_profile_and_actual_followup_form(secured,monkeypatch):
    app,path=secured;c=login(app,'national');calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    for q in ('Проанализируй ЗКО','Анализ Западно-Казахстанской области'):
        sources=public_analytics.select(q);profile=next(x for x in sources if x['id']=='PUB:regional-profile');assert all(t in profile['text'] for t in ('25.6%','8.6 п.п.','31.3%','10.17 лет'))
    q='Проанализируй ситуацию в регионе ЗКО'
    r=post(c,'chat',{'question':q,'public_mode':'1','consent':'1'});assert r.status_code==303
    tid=r.headers['location'].split('=')[-1];page=c.get(r.headers['location']);f=Forms(page.text).forms['/do/chat']
    assert f['public_mode']['type']=='hidden' and 'required' in f['consent']
    r=post(c,'chat',{'question':'Почему?', 'thread':tid,'public_mode':'1'});assert r.status_code==403 and 'Подтвердите разрешение' in r.text and 'Почему?' in r.text and len(calls)==1
    r=post(c,'chat',{'question':'Почему?', 'thread':tid,'public_mode':'1','consent':'1'});assert r.status_code==303 and len(calls)==2
    payload=json.loads(calls[-1]['messages'][1]['content']);assert any(x['id']=='PUB:regional-profile' and '25.6%' in x['text'] for x in payload['sources'])

def test_public_plan_review_only_explicit_copy(secured,monkeypatch):
    app,path=secured;c=login(app,'abay');other=login(app,'akmola');upload(c);calls=[]
    plan=obj(post(c,'plan-create',{'title':SECRET,'year':2027}));post(c,'action-add',{'plan':plan,'title':SECRET,'owner':'Учебный орган','deadline':'2027-12-31','metric':'Участницы','unit':'человек','target':10})
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    d={'id':plan,'public_mode':'1','public_copy':'Синтетический пример: обучить 80 человек, факт 40.','question':'Оцени достаточность мер'}
    assert post(c,'plan-public-ai',d).status_code==403 and not calls
    assert post(other,'plan-public-ai',{**d,'consent':'1'}).status_code==403 and not calls
    r=post(c,'plan-public-ai',{**d,'consent':'1'});assert r.status_code==303 and len(calls)==1
    payload=json.dumps(calls[0],ensure_ascii=False);assert SECRET not in payload and 'обучить 80' in payload and 'Учебный орган' not in payload and 'PUB:synthetic-plan' not in payload
    assert 'Анализ Groq: только явно разрешённая открытая копия' in c.get(r.headers['location']).text
    with db(path) as x:assert one(x,'SELECT plan FROM p_ai_reviews WHERE plan=?',(plan,))
    assert post(c,'plan-ai',{'id':plan,'question':'Проверь план'}).status_code==303 and len(calls)==1

def test_strict_mode_blocks_plan_copy(secured,monkeypatch):
    app,path=secured;c=login(app,'abay');plan=obj(post(c,'plan-create',{'title':'Учебный','year':2027}));calls=[];monkeypatch.setenv('PUBLIC_FREE_TEXT_ENABLED','0');monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    assert post(c,'plan-public-ai',{'id':plan,'public_mode':'1','consent':'1','public_copy':'Учебный пример','question':'Оцени'}).status_code==403 and not calls
