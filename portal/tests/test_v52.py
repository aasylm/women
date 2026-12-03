import json
from test_security import secured,login,post,upload,SECRET,Reply
from services import providers,public_analytics,assistant
from models import db
from app import answer_markup,readable_source

def test_analytical_followup_and_private_boundary(secured,monkeypatch):
    app,path=secured;c=login(app,'national');upload(c)
    with db(path) as x:
        x.execute('UPDATE fragments SET text=?',(SECRET,))
        x.execute('UPDATE indicator_values SET source=? WHERE indicator_id=?',(SECRET,'monthly_gap'))
    calls=[]
    class Answer(Reply):
        def json(self):return {'choices':[{'message':{'content':'**Анализ** [PUB:calc-wages] [PUB:invented]'},'finish_reason':'stop'}]}
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Answer()))
    q='Как изменился разрыв в оплате труда за 2021–2025 годы?'
    a=post(c,'chat',{'question':q,'public_mode':'1','consent':'1'});assert a.status_code==303
    tid=a.headers['location'].split('=')[-1]
    b=post(c,'chat',{'question':'С чем это связано?','thread':tid,'public_mode':'1','consent':'1'});assert b.status_code==303
    assert len(calls)==2
    for payload in calls:
        raw=json.dumps(payload,ensure_ascii=False);assert SECRET not in raw and 'tools' not in payload
    ctx=json.loads(calls[1]['messages'][1]['content']);assert ctx['history'][0]['question']==q
    text=' '.join(x['text'] for x in ctx['sources']);assert '45%' in text and '55%' in text and '6.5' in text and '5.0' in text
    page=c.get(b.headers['location']).text;assert '<strong>Анализ</strong>' in page and '[источник не подтверждён]' in page
    assert 'PUB:calc-wages' not in page

def test_combined_web_request_is_fixed_topic(secured,monkeypatch):
    app,path=secured;c=login(app,'national');upload(c);calls=[]
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    r=post(c,'chat',{'question':'Каков разрыв в оплате труда?','public_mode':'1','consent':'1','web_topic':'wages'});assert r.status_code==303
    assert len(calls)==2 and 'tools' in calls[0] and 'tools' not in calls[1]
    assert 'sources' not in calls[0]['messages'][1]['content']
    assert SECRET not in json.dumps(calls,ensure_ascii=False)
    assert 'WEB:topic' in calls[1]['messages'][1]['content']
    assert post(c,'chat',{'question':'Закрытый вопрос','web_topic':'wages'}).status_code==400

def test_corpus_disable_and_synthetic_separation(monkeypatch):
    assert any(x['id']=='PUB:synthetic-plan' for x in public_analytics.select('Оцени учебный план мероприятий'))
    assert not any(x['id']=='PUB:synthetic-plan' for x in public_analytics.select('Какие меры в сфере занятости?'))
    monkeypatch.setenv('PUBLIC_PROJECT_CORPUS_ENABLED','0');assert public_analytics.select('разрыв в оплате труда')==[]

def test_source_rendering_and_xss():
    html=str(answer_markup('**Вывод**\n<script>alert(1)</script>\n<img src=x onerror=alert(1)>'))
    assert '<strong>Вывод</strong>' in html and '<script>' not in html and '<img' not in html
    result=readable_source('{"id":1,"indicator_name":"Оплата труда","value":28.2,"year":2025,"kind":"actual"}')
    assert 'Оплата труда' in result and '28.2' in result and 'indicator_name' not in result

def test_limit_429_not_silently_local(secured,monkeypatch):
    app,path=secured;c=login(app,'national');calls=[]
    class Limit(Reply):
        status_code=429;ok=False;headers={'Retry-After':'20'}
    monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Limit()))
    r=post(c,'chat',{'question':'Каков разрыв в оплате труда?','public_mode':'1','consent':'1'});assert r.status_code==200 and 'HTTP 429' in r.text and '20 сек.' in r.text and len(calls)==1
    assert 'Локальный поиск (не ответ' not in r.text
