"""Bounded HTTPS fetcher for allowlisted public organizations, plus conservative BNS ingestion."""
import hashlib, io, time, ipaddress, socket
from urllib.parse import urlsplit,urljoin
from html.parser import HTMLParser
import requests
from pypdf import PdfReader
from intelligence import store, bns
from services.public_sources import BNS, redirect_target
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
                if r.status_code in (301,302,303,307,308):url=redirect_target(url,r);continue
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
def parse_bns(dataset: str, raw: bytes) -> list[tuple]:
    """Registered layouts only (see intelligence/bns.py). Unknown layouts stay staged."""
    return bns.parse(dataset, raw).rows


def ingest_bns(path, dataset: str, raw: bytes, url: str):
    sha = hashlib.sha256(raw).hexdigest()
    try:
        parsed = bns.parse(dataset, raw)
        obs, status = parsed.rows, 'validated'
        detail = ' '.join([f'{len(obs)} наблюдений; структурная проверка пройдена, методология требует экспертной сверки.'] + parsed.notes)[:1500]
    except Exception as e:  # any parsing problem keeps the release staged; published data is untouched
        obs, status = [], 'staged'
        detail = ('Структура не распознана, оригинал сохранён, прежние данные не изменены. ' + str(e))[:600]
    with store.connect(path) as c:
        c.execute('INSERT OR IGNORE INTO releases(dataset,url,sha,acquired,status,detail,raw) VALUES(?,?,?,?,?,?,?)',(dataset,url,sha,time.time(),status,detail,raw));r=c.execute('SELECT id,status,detail FROM releases WHERE dataset=? AND sha=?',(dataset,sha)).fetchone()
        if r['status']=='validated':c.executemany('INSERT OR IGNORE INTO observations(release_id,indicator,territory,year,value,unit,locator) VALUES(?,?,?,?,?,?,?)',[(r['id'],*x) for x in obs])
    return r['status'],r['detail']
def record(path,key,url,status,detail):
    with store.connect(path) as c:c.execute('INSERT INTO source_state VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET url=excluded.url,checked=excluded.checked,status=excluded.status,detail=excluded.detail',(key,url,time.time(),status,detail[:500]))
