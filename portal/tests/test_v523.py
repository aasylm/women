import io,json
from openpyxl import Workbook
from test_security import secured,login,post,obj,Reply,SECRET,upload
from services import public_sources as online,providers
from models import db,one

def test_connector_status_priority_and_failure(secured,monkeypatch):
    app,path=secured;c=login(app,'national');upload(c)
    page=c.get('/source/bns');assert page.status_code==200 and 'Получить данные' in page.text and 'Не загружен' in page.text
    w=Workbook();w.active.append(['Год','Гендерный разрыв в оплате труда']);w.active.append([2025,27.123]);b=io.BytesIO();w.save(b);data=b.getvalue()
    monkeypatch.setattr(online,'fetch_bns',lambda d:(*online.BNS[d][:2],online.BNS[d][2],data))
    f=obj(post(c,'bns-fetch',{'dataset':'gap'}));assert c.get('/download/file/'+str(f)).content==data
    assert 'строк в открытой базе ИИ' in c.get('/source/bns').text
    calls=[];monkeypatch.setattr(providers.requests,'post',lambda *a,**k:(calls.append(k['json']) or Reply()))
    assert post(c,'chat',{'question':'Что известно о разрыве в оплате труда?','public_mode':'1','consent':'1'}).status_code==303
    payload=json.loads(calls[0]['messages'][1]['content']);assert payload['sources'][0]['id'].startswith('BNS:') and '27.123' in payload['sources'][0]['text'] and SECRET not in json.dumps(payload,ensure_ascii=False)
    def fail(d):raise ValueError('БНС не ответил вовремя. Прежние данные сохранены.')
    monkeypatch.setattr(online,'fetch_bns',fail)
    r=post(c,'bns-fetch',{'dataset':'gap'});assert r.status_code==400 and 'БНС не ответил вовремя' in r.text and 'строк в открытой базе ИИ' in r.text
    with db(path) as x:assert one(x,'SELECT COUNT(*) AS n FROM beta_public_releases')['n']==1

def test_connector_fixed_endpoints():
    assert len(online.BNS)==4
    for _,url,_ in online.BNS.values():assert online._safe_download_url(url)
    for url in ('https://evil.example/a.xlsx','https://stat.gov.kz.evil.example/api/iblock/element/1/file/ru/','http://stat.gov.kz/api/iblock/element/1/file/ru/','https://stat.gov.kz/api/iblock/element/1/file/ru/?secret=1'):
        assert not online._safe_download_url(url)
