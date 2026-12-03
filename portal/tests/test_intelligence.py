import io,json,time
import pytest
from openpyxl import Workbook
from intelligence import store,sources,engine,analytics
from test_security import secured,login,upload,SECRET
import re

def workbook(title='Гендерный разрыв в оплате труда, %',bad=False):
    w=Workbook();s=w.active;s.append([title]);s.append(['Регион',2024,2025]);
    for i,n in enumerate(['Абай','Акмолинская','Актюбинская','Алматинская','Атырауская','Республика Казахстан']):s.append([n,20+i,('bad' if bad else 24+i)])
    b=io.BytesIO();w.save(b);return b.getvalue()
@pytest.fixture
def ip(tmp_path):
    p=tmp_path/'intel.sqlite';store.setup(p);return p

def test_unregistered_layout_is_staged_not_guessed(ip):
    # Real BNS layouts are covered in test_bns_real.py. A simplified table without
    # the registered men/women sub-columns and unit must never be published.
    url=sources.BNS['gap'][1]
    assert sources.ingest_bns(ip,'gap',workbook(),url)[0]=='staged'
    assert sources.ingest_bns(ip,'gap',workbook(bad=True),url)[0]=='staged'
    with store.connect(ip) as c:
        assert c.execute('SELECT COUNT(*) FROM observations').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM releases').fetchone()[0]==2

def test_missing_and_arithmetic():
    assert analytics.gap(80,100)==pytest.approx({'ratio':80,'gap':20})
    assert analytics.gap(80,0) is None and analytics.gap(None,100) is None
    assert analytics.pearson([(1,2),(2,3)])['r'] is None
    assert analytics.pearson([(i,2*i) for i in range(10)])['r']==pytest.approx(1)

def test_lease_dedup_cancel_resume(ip):
    j=store.enqueue(ip,'alice','research','Вопрос');assert store.enqueue(ip,'alice','research','Вопрос')==j
    a=store.acquire(ip);assert a['id']==j and store.acquire(ip) is None
    store.save(ip,a,'planning',{'plan':'x'})
    with store.connect(ip) as c:c.execute('UPDATE jobs SET lease=? WHERE id=?',(time.time()-1,j))
    b=store.acquire(ip);assert json.loads(b['checkpoint'])['plan']=='x';assert b['token']!=a['token']
    with pytest.raises(InterruptedError):store.save(ip,a,'old',{})
    store.action(ip,'alice',j,'cancel')
    with pytest.raises(InterruptedError):store.save(ip,b,'old',{})
    store.action(ip,'alice',j,'resume');assert store.acquire(ip)['id']==j
    with pytest.raises(PermissionError):store.job(ip,'bob',j)

def test_document_and_provenance(ip,monkeypatch):
    url='https://ru.kipd.kz/example';body='Исследование: обследование показало значение 20 процентов. '+('Методология, ограничение выборки. '*20)
    monkeypatch.setattr(sources,'fetch',lambda u:(u,('<html><title>Исследование</title><p>'+body+'</p></html>').encode(),'text/html'))
    a,_=sources.ingest_document(ip,url);b,_=sources.ingest_document(ip,url);assert a==b
    ev=engine.collect(ip,'исследование', [a]);doc=next(x for x in ev if x['quality']=='public_document')
    quote='обследование показало значение 20 процентов.'
    data={'title':'test','claims':[{'type':'fact','text':'Значение 20 процентов.','evidence':[{'id':doc['id'],'quote':quote}]},{'type':'fact','text':'Значение 99 процентов.','evidence':[{'id':doc['id'],'quote':quote}]},{'type':'fact','text':'Факт','evidence':[{'id':'fake','quote':quote}]},{'type':'hypothesis','text':'Возможная причина','evidence':[]}],'options':[],'limitations':[]}
    result=engine.validate(data,ev);assert result['removed']==2 and len(result['claims'])==2
    assert not sources.permitted('http://stat.gov.kz') and not sources.permitted('https://stat.gov.kz.evil.com/') and not sources.permitted('https://127.0.0.1/') and not sources.permitted('https://user@stat.gov.kz/')

def test_web_search_then_document_as_evidence(ip,monkeypatch):
    # The researcher finds a link with web search, reads it, and cites the saved fragment.
    from intelligence import llm
    url='https://ru.kipd.kz/example';quote='Обследование показало значение 20 процентов.'
    text=quote+' '+('Описание выборки и ограничения. '*20)
    monkeypatch.setattr(sources,'fetch',lambda u:(u,('<html><title>Источник</title><p>'+text+'</p></html>').encode(),'text/html'))
    turns=[('web_search',{'query':'исследования КИОР о занятости женщин'}),('fetch_document',{'url':url})]
    def chat(messages,tools,max_tokens,effort='low',deadline=None):
        if not turns:return llm.Turn('Достаточно.',(),False)
        name,args=turns.pop(0);return llm.Turn('',(llm.ToolCall('c'+name,name,json.dumps(args,ensure_ascii=False)),),False)
    asked=[]
    def ask(q,web=False,**kw):
        asked.append(web)
        if web:return 'Найдено: '+url
        if 'Верни только JSON:' in q[:200]:return json.dumps({'kind':'deep','hypotheses':[]})
        if q.startswith(engine.AUDIT_HEAD[:30]):return 'Не утверждать причинность.'
        return json.dumps({'title':'Исследование','summary':{'what':'Значение 20 процентов.'},'claims':[{'type':'fact','text':'Значение 20 процентов.','evidence':[{'id':'D1','quote':quote}]}],'options':[],'limitations':[]},ensure_ascii=False)
    monkeypatch.setattr(llm,'chat',chat);monkeypatch.setattr(engine,'ask',ask)
    jid=store.enqueue(ip,'alice','research','Новый вопрос');assert engine.run_one(ip)
    j=store.job(ip,'alice',jid);assert j['state']=='ready',j['result']['limitations']
    assert asked.count(True)==1 and j['result']['audit']
    assert j['result']['claims'][0]['evidence'][0]['id']=='D1'
    assert j['result']['summary']['what']=='Значение 20 процентов.'
    assert [s['tool'] for s in j['result']['journal']]==['web_search','fetch_document']

def test_groq_unavailable(ip,monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY',raising=False);jid=store.enqueue(ip,'alice','research','Новый вопрос');engine.run_one(ip);j=store.job(ip,'alice',jid);assert j['state']=='partial' and 'Groq' in j['error']

def test_sync_repeat_and_failed_sources(ip,monkeypatch):
    def fail(u):raise ValueError('offline')
    monkeypatch.setattr(sources,'fetch',fail);j=store.enqueue(ip,'alice','sync','Обновление');engine.run_one(ip);assert store.job(ip,'alice',j)['state']=='partial'
    assert store.enqueue(ip,'alice','sync','Обновление')!=j

def test_portal_auth_csrf_and_owner(secured):
    app,path=secured;a=login(app,'abay');b=login(app,'akmola');upload(a)
    html=a.get('/atlas');assert html.status_code==200 and 'Атлас семьи' in html.text
    token=re.search(r'name="csrf" value="([^"]+)"',html.text)[1]
    assert a.post('/intelligence/start',data={'kind':'research','question':'Тест','consent':'1'},follow_redirects=False).status_code==403
    assert a.post('/intelligence/start',data={'csrf':token,'kind':'sync'},follow_redirects=False).status_code==403
    r=a.post('/intelligence/start',data={'csrf':token,'kind':'research','question':'Тест','consent':'1'},follow_redirects=False);assert r.status_code==303
    j=r.headers['location'].split('study=')[1].split('#')[0]
    assert a.get('/api/intelligence/jobs/'+j).status_code==200 and b.get('/api/intelligence/jobs/'+j).status_code==403
    assert SECRET not in a.get('/api/intelligence/data').text
