"""Bounded HTTPS fetcher for allowlisted public organizations, plus conservative BNS ingestion."""
import hashlib, io, re, time, math, ipaddress, socket, zipfile
from urllib.parse import urlsplit,urljoin
from html.parser import HTMLParser
import requests
from openpyxl import load_workbook
from pypdf import PdfReader
from intelligence import store
from services.public_sources import BNS
CATALOGS={'bns_wages':'https://stat.gov.kz/ru/industries/labor-and-income/stat-wags/dynamic-tables/','bns_labor':'https://stat.gov.kz/ru/industries/labor-and-income/stat-empt-unempl/dynamic-tables/','kipd':'https://ru.kipd.kz/category/research','gov':'https://www.gov.kz/','wef':'https://www.weforum.org/publications/','undp':'https://hdr.undp.org/data-center','worldbank':'https://wbl.worldbank.org/','oecd':'https://www.oecd.org/','adilet':'https://adilet.zan.kz/rus'}
DOMAINS=('stat.gov.kz','kipd.kz','gov.kz','weforum.org','undp.org','worldbank.org','oecd.org','adilet.zan.kz','unicef.org','unfpa.org','ilo.org','unwomen.org','un.org')
def permitted(url):
    try:
        u=urlsplit(url);host=u.hostname or ''
        return u.scheme=='https' and u.port in (None,443) and not u.username and not u.password and not u.fragment and len(url)<2000 and any(host==d or host.endswith('.'+d) for d in DOMAINS)
    except ValueError:return False
def fetch(url,limit=12*1024*1024):
    with requests.Session() as s:
        s.trust_env=False
        for _ in range(4):
            if not permitted(url):raise ValueError('Адрес вне списка официальных источников.')
            host=urlsplit(url).hostname
            try:ips=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
            except OSError:raise ValueError('Источник недоступен (DNS).')
            if not ips or any(not ipaddress.ip_address(a[4][0]).is_global for a in ips):raise ValueError('Непубличный сетевой адрес заблокирован.')
            with s.get(url,timeout=(6,12),stream=True,allow_redirects=False,headers={'User-Agent':'CommissionPortal/6.0 Public Research'}) as r:
                if r.status_code in (301,302,303,307,308):url=urljoin(url,r.headers.get('Location',''));continue
                if r.status_code!=200:raise ValueError(f'Источник вернул HTTP {r.status_code}.')
                data=bytearray();start=time.monotonic()
                for block in r.iter_content(65536):
                    data.extend(block)
                    if len(data)>limit or time.monotonic()-start>25:raise ValueError('Лимит размера или времени получения источника.')
                return url,bytes(data),r.headers.get('Content-Type','')
        raise ValueError('Слишком много перенаправлений.')
class Page(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.skip=0;self.parts=[];self.links=[];self.title='';self.in_title=False
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','noscript','svg'):self.skip+=1
        if tag=='title':self.in_title=True
        if tag=='a':
            h=dict(attrs).get('href');
            if h:self.links.append(h)
        if tag in ('p','div','li','h1','h2','h3','br','tr'):self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style','noscript','svg'):self.skip=max(0,self.skip-1)
        if tag=='title':self.in_title=False
    def handle_data(self,data):
        if self.in_title:self.title+=data
        if not self.skip:self.parts.append(data)
def extract(raw,ctype):
    if raw.startswith(b'%PDF'):
        p=PdfReader(io.BytesIO(raw));out=[]
        for i,page in enumerate(p.pages[:150]):
            text=(page.extract_text() or '').strip()
            if text:out.append((f'Страница {i+1}',text[:12000]))
        if not out:raise ValueError('Нет текстового слоя PDF; требуется отдельная обработка.')
        return 'Документ PDF',out,[]
    if 'html' not in ctype.lower() and not raw.lstrip().startswith((b'<',b'<!')):raise ValueError('Неподдерживаемый формат документа.')
    parser=Page();parser.feed(raw.decode('utf-8',errors='replace'));text=' '.join(''.join(parser.parts).split())
    if len(text)<180:raise ValueError('Страница не содержит достаточного текста.')
    return parser.title.strip()[:220] or 'Публичная страница',[(f'Текст, символы {i+1}–{min(i+3500,len(text))}',text[i:i+3500]) for i in range(0,min(len(text),90000),3500)],parser.links

def ingest_document(path,url):
    final,raw,ctype=fetch(url);title,fragments,links=extract(raw,ctype);sha=hashlib.sha256(raw).hexdigest()
    with store.connect(path) as c:
        c.execute('INSERT OR IGNORE INTO documents(url,sha,title,acquired,raw) VALUES(?,?,?,?,?)',(final,sha,title,time.time(),raw));id=c.execute('SELECT id FROM documents WHERE url=? AND sha=?',(final,sha)).fetchone()[0]
        if not c.execute('SELECT 1 FROM fragments WHERE document_id=?',(id,)).fetchone():c.executemany('INSERT INTO fragments(document_id,locator,body) VALUES(?,?,?)',[(id,l,t) for l,t in fragments])
    return id,[urljoin(final,l).split('#')[0] for l in links if permitted(urljoin(final,l).split('#')[0])]
def norm(s):return re.sub(r'[^а-яёәғқңөұүһіa-z0-9]+',' ',str(s).casefold()).strip()
ALIASES={'республика казахстан':'РК','казахстан':'РК','рк':'РК','западно казахстанская':'ЗКО','восточно казахстанская':'ВКО','северо казахстанская':'СКО','жетысу':'Жетісу','улытау':'Ұлытау','абайская':'Абай','нур султан':'Астана'}
ALIASES.update({norm(r['name']):r['name'] for r in store.data()['regions']})
def region(v):
    x=norm(v);x=re.sub(r'^(область|город|г) ','',x);x=re.sub(r' (область|обл)$','',x);return ALIASES.get(x)
def parse_bns(dataset,raw):
    """Only recognized explicit annual regional layouts. Unknown units/layouts remain staged."""
    if not raw.startswith(b'PK'):raise ValueError('Ожидается XLSX.')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sum(i.file_size for i in z.infolist())>60*1024*1024:raise ValueError('Слишком большой распакованный XLSX.')
    w=load_workbook(io.BytesIO(raw),read_only=True,data_only=True);out=[]
    try:
        for ws in w:
            if ws.max_row>6000 or ws.max_column>200:continue
            lines=list(ws.iter_rows(values_only=True));header=' '.join(str(v) for row in lines[:12] for v in row if isinstance(v,str)).casefold()
            # Only publish for an explicitly labelled measure and units; no inference from endpoint alone.
            rules={'gap':('bns_gap','%',('гендерный разрыв','%')),'regional_wages':('bns_wage','тенге',('заработн','тенге')),'unemployment':('bns_unemployment','%',('уровень безработиц','%')),'workforce':('bns_workforce','тыс. человек',('рабочая сила','тыс. человек'))}
            key,unit,required=rules[dataset]
            if not all(x in header for x in required):continue
            # Multiple sex/age blocks are not supported by this parser.
            if any(x in header for x in ('женщины','мужчины','городская','сельская','по видам','квартал','почасов')):continue
            for i,row in enumerate(lines[:20]):
                years={j:int(v) for j,v in enumerate(row) if (isinstance(v,(int,float)) and not isinstance(v,bool) and int(v)==v and 1990<=v<=2100) or (isinstance(v,str) and re.fullmatch(r'20\d{2}|19\d{2}',v.strip()))}
                if len(years)<2 or len(set(years.values()))!=len(years):continue
                block=[];seen=set();bad=False
                for ri,r in enumerate(lines[i+1:],i+2):
                    t=next((region(v) for v in r[:min(years)] if isinstance(v,str) and region(v)),None)
                    if t is None:continue
                    if t in seen:bad=True;break
                    seen.add(t)
                    for col,yr in years.items():
                        v=r[col] if col<len(r) else None
                        if v in (None,'','-','—','…','...'):continue
                        if not isinstance(v,(int,float)) or isinstance(v,bool) or not math.isfinite(v) or (key=='bns_gap' and v>100) or (key=='bns_unemployment' and not 0<=v<=100) or (key not in ('bns_gap','bns_unemployment') and v<0):bad=True;break
                        from openpyxl.utils import get_column_letter
                        block.append((key,t,yr,float(v),unit,f'{ws.title}!{get_column_letter(col+1)}{ri}'))
                    if bad:break
                if not bad and len(seen)>=5 and block:out.extend(block);break
    finally:w.close()
    if not out or len({(r[0],r[1],r[2]) for r in out})!=len(out):raise ValueError('Структура или единицы таблицы не распознаны однозначно; оригинал сохранён, прежние данные не изменены.')
    return out
def ingest_bns(path,dataset,raw,url):
    sha=hashlib.sha256(raw).hexdigest()
    try:obs=parse_bns(dataset,raw);status='validated';detail=f'{len(obs)} наблюдений; структурная проверка, методология требует экспертной сверки.'
    except Exception as e:obs=[];status='staged';detail=str(e)[:300]
    with store.connect(path) as c:
        c.execute('INSERT OR IGNORE INTO releases(dataset,url,sha,acquired,status,detail,raw) VALUES(?,?,?,?,?,?,?)',(dataset,url,sha,time.time(),status,detail,raw));r=c.execute('SELECT id,status,detail FROM releases WHERE dataset=? AND sha=?',(dataset,sha)).fetchone()
        if r['status']=='validated':c.executemany('INSERT OR IGNORE INTO observations(release_id,indicator,territory,year,value,unit,locator) VALUES(?,?,?,?,?,?,?)',[(r['id'],*x) for x in obs])
    return r['status'],r['detail']
def record(path,key,url,status,detail):
    with store.connect(path) as c:c.execute('INSERT INTO source_state VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET url=excluded.url,checked=excluded.checked,status=excluded.status,detail=excluded.detail',(key,url,time.time(),status,detail[:500]))
