import os,secrets,json,io,datetime,sqlite3,zipfile
from pathlib import Path
from starlette.applications import Starlette
from starlette.routing import Route,Mount
from starlette.responses import HTMLResponse,RedirectResponse,Response
from starlette.staticfiles import StaticFiles
from itsdangerous import URLSafeTimedSerializer, BadData
from starlette.requests import HTTPConnection
from starlette.datastructures import MutableHeaders
from http.cookies import SimpleCookie
import tempfile
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.concurrency import run_in_threadpool
from jinja2 import Environment,FileSystemLoader,select_autoescape
from markupsafe import Markup,escape
import re
from config import ROOT,DB_PATH
from models import db,rows,one
from services import portal as p,assistant as ai,security as sec,public_sources as online,kpi21
from services.demo_service import content
from services.analytics_service import dashboard
ENV=Environment(loader=FileSystemLoader(ROOT/'templates'),autoescape=select_autoescape(['html']))
ENV.filters['num']=lambda v:'—' if v is None else f'{v:,.2f}'.rstrip('0').rstrip('.').replace(',',' ').replace('.',',')
def readable_source(text):
    # Historic local results contain serialized rows; display only human-readable fields.
    try:d=json.loads(text)
    except (TypeError,ValueError):return text
    if not isinstance(d,dict):return text
    names={'title':'Показатель','indicator_name':'Показатель','name':'Название','territory':'Территория','year':'Год','value':'Значение','kind':'Тип','unit':'Единица','source':'Источник','locator':'Раздел','verification':'Проверка','start':'Начало','end':'Конец','start_value':'Начальное значение','end_value':'Конечное значение','delta_pp':'Изменение, п.п.','direction_text':'Динамика','formula':'Формула','target':'Цель','metric':'Результат','owner':'Ответственный','deadline':'Срок','resources':'Ресурсы'}
    kinds={'actual':'факт','official':'официальная цель','project':'проектная цель'}
    return '\n'.join(f"{label}: {kinds.get(str(d[k]),d[k])}" for k,label in names.items() if k in d and d[k] is not None) or 'Структурированная запись; подробности в соответствующем разделе портала.'
def answer_markup(value):
    # Small safe Markdown subset; escape ALL model text first, no remote images or generated HTML.
    blocks=[]
    for line in str(value).splitlines():
        t=str(escape(line));t=re.sub(r'\*\*(.+?)\*\*',r'<strong>\1</strong>',t)
        if re.match(r'^#{1,4} ',t):blocks.append('<h3>'+re.sub(r'^#{1,4} ','',t)+'</h3>')
        elif t.startswith(('- ','* ')):blocks.append('<div class="answer-bullet">• '+t[2:]+'</div>')
        elif t.strip():blocks.append('<div>'+t+'</div>')
        else:blocks.append('<div class="answer-space"></div>')
    return Markup(''.join(blocks))
ENV.filters['source_text']=readable_source
ENV.filters['answer_markup']=answer_markup
TODAY=lambda:datetime.date.today().isoformat()
# Guest view (PORTAL_GUEST_VIEW=1): open by link without a password, read-only.
# The name is Cyrillic, so it can never match a real login created by manage_users.
GUEST_NAME='Гость'
GUEST_DENIED='Режим просмотра: изменения не сохраняются. Чтобы работать с данными, войдите под своей учётной записью.'
ENV.globals['guest_name']=GUEST_NAME
STATUS={'draft':'Проект','active':'Действует','archive':'Архив'}

def session_key(path):
    # Persist the beta signing key outside static files, ignored by Git (*.key).
    configured=os.getenv('PORTAL_SESSION_KEY')
    if configured:return configured
    keyfile=path.with_name(path.name+'.session.key')
    # Publish only a complete key; concurrent starts cannot read an empty file.
    if not keyfile.exists():
        fd,tmp=tempfile.mkstemp(prefix='.session-',suffix='.key',dir=keyfile.parent)
        try:
            with os.fdopen(fd,'w') as f:
                f.write(secrets.token_hex(32));f.flush();os.fsync(f.fileno())
            try:os.link(tmp,keyfile)
            except FileExistsError:pass
        finally:os.unlink(tmp)
    key=keyfile.read_text(encoding='ascii').strip()
    if not re.fullmatch(r'[0-9a-f]{64}',key):raise RuntimeError('Invalid session key file; configure PORTAL_SESSION_KEY.')
    return key

class StableSessionMiddleware:
    """Separate anonymous login, authenticated identity, and transient notices.

    Static requests and normal reads never reissue an identity cookie. A late
    anonymous response cannot replace an authenticated session. Cookies contain
    only signed session metadata, not documents, credentials or AI content.
    """
    AUTH='commission_v51'  # stable name for existing operational tooling
    LOGIN='commission_v52_login'
    NOTICE='commission_v52_notice'
    AGE=8*3600
    LOGIN_AGE=3600
    def __init__(self,app,secret_key,force_secure=False):
        self.app=app;self.force_secure=force_secure
        self.auth=URLSafeTimedSerializer(secret_key,salt='commission-v52-auth-stable')
        self.login=URLSafeTimedSerializer(secret_key,salt='commission-v52-login-stable')
        self.notice=URLSafeTimedSerializer(secret_key,salt='commission-v52-notice-stable')
    @staticmethod
    def load(serializer,raw,age):
        if not raw:return {}
        try:
            value=serializer.loads(raw,max_age=age)
            return value if isinstance(value,dict) else {}
        except (BadData,ValueError,TypeError):return {}
    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or scope.get('path','').startswith('/static/'):
            await self.app(scope,receive,send);return
        conn=HTTPConnection(scope)
        auth=self.load(self.auth,conn.cookies.get(self.AUTH),self.AGE)
        if not all(isinstance(auth.get(k),str) and auth[k] for k in ('user','generation','csrf')):auth={}
        anonymous=self.load(self.login,conn.cookies.get(self.LOGIN),self.LOGIN_AGE)
        # Anonymous cookies can never establish a user identity.
        anonymous.pop('user',None);anonymous.pop('generation',None)
        initial=dict(auth or anonymous)
        flash=self.load(self.notice,conn.cookies.get(self.NOTICE),self.LOGIN_AGE)
        if initial.get('csrf') and flash.get('csrf')==initial['csrf'] and isinstance(flash.get('message'),str):initial['message']=flash['message']
        scope['session']=dict(initial)
        secure=self.force_secure or scope.get('scheme')=='https'
        def emit(headers,name,value,age):
            cookie=SimpleCookie();cookie[name]=value;m=cookie[name]
            m['path']='/';m['httponly']=True;m['samesite']='Lax';m['max-age']=age
            if secure:m['secure']=True
            if age==0:m['expires']='Thu, 01 Jan 1970 00:00:00 GMT'
            headers.append('Set-Cookie',m.OutputString())
        async def send_wrapper(message):
            if message['type']=='http.response.start':
                current=dict(scope['session']);notice=current.pop('message',None)
                before=dict(initial);old_notice=before.pop('message',None)
                headers=MutableHeaders(scope=message)
                if current.get('user'):
                    if not auth or current!=auth:
                        emit(headers,self.AUTH,self.auth.dumps(current),self.AGE)
                    # Do not clear anonymous cookies on every read: separate names prevent races.
                elif auth:
                    # Explicit logout or server-side invalidation. An anonymous response
                    # with an invalid/old signature cannot erase a newer authenticated cookie.
                    emit(headers,self.AUTH,'',0)
                if not current.get('user') and current and (auth or current!=before):
                    emit(headers,self.LOGIN,self.login.dumps(current),self.LOGIN_AGE)
                if notice and notice!=old_notice:
                    emit(headers,self.NOTICE,self.notice.dumps({'csrf':current.get('csrf'),'message':notice}),self.LOGIN_AGE)
                elif old_notice and not notice:
                    emit(headers,self.NOTICE,'',0)
            await send(message)
        await self.app(scope,receive,send_wrapper)

def create_app(database=None, *, test_mode=False):
    path=Path(database or DB_PATH)
    guest_view=not test_mode and os.getenv('PORTAL_GUEST_VIEW')=='1'
    with db(path) as c:p.setup(c);sec.setup(c)
    from intelligence import store as intel_store
    from intelligence.routes import build as intel_routes
    intel_path=Path(os.environ['INTEL_DB_PATH']) if database is None and 'INTEL_DB_PATH' in os.environ else intel_store.location(path)
    intel_store.setup(intel_path)
    from intelligence.data import DataView, resolve_territory
    from intelligence.tools import LABELS as INTEL_LABELS, fmt as intel_fmt
    # The cabinet shows the same AI studies and official BNS data as the atlas (one portal, not two).
    OFFICIAL=('bns_gap','bns_wage_f','bns_wage_m','bns_wage','bns_unemployment_f','bns_unemployment_m','bns_workforce')
    def studies(r,limit=8):
        return [j for j in intel_store.jobs(intel_path,actor(r),scope(r)==p.NATIONAL,limit=40) if j['kind']=='research'][:limit]
    def official(r):
        data=DataView(intel_path);region=None if scope(r)==p.NATIONAL else resolve_territory(scope(r));out=[]
        for ind in OFFICIAL:
            year=data.latest_year(ind,'РК')
            if year is None:continue
            rk=data.get(ind,'РК',year);own=data.get(ind,region,year) if region else None
            out.append(dict(id=ind,name=INTEL_LABELS[ind],year=year,unit=rk.unit,rk=intel_fmt(rk.value,rk.unit),region=intel_fmt(own.value,own.unit) if own else None,url=rk.url))
        return out
    def scope(r):return r.session.get('scope',p.NATIONAL) if test_mode else r.state.user['territory']
    def actor(r):return r.session.get('user','test') if test_mode else r.state.user['username']
    def thread_for(c,r,id):
        x=p.scoped(c,'p_threads',id,scope(r))
        if x['owner']!=actor(r):raise PermissionError('Нет доступа к разговору.')
        return x
    def threads_for(c,r):return rows(c,'SELECT * FROM p_threads WHERE territory=? AND owner=? ORDER BY id DESC',(scope(r),actor(r)))
    async def login(r):
        # Check the pre-existing token BEFORE generating a new one.
        if r.method=='POST':
            expected=r.session.get('csrf');f=await r.form(max_files=0,max_fields=8,max_part_size=8192)
            received=str(f.get('csrf',''))
            if not expected or not secrets.compare_digest(received.encode(),expected.encode()):
                token=r.session.setdefault('csrf',secrets.token_urlsafe(24))
                error=('Браузер не передал cookie входа. Откройте портал в отдельной HTTPS-вкладке и разрешите cookie. Затем повторите вход.' if not expected else 'Форма входа устарела. Новая форма готова, повторите вход.')
                return HTMLResponse(ENV.get_template('login.html').render(csrf=token,error=error),status_code=400)
            with db(path) as c:u=sec.authenticate(c,str(f.get('username',''))[:64],str(f.get('password','')))
            if u:
                # Land on the analytics overview (atlas): the portal's front page.
                r.session.clear();r.session.update(user=u['username'],generation=u['generation'],csrf=secrets.token_urlsafe(24));return redirect('/atlas')
            error='Неверные данные для входа или временная блокировка. Проверьте логин и пароль.'
        else:error=''
        token=r.session.setdefault('csrf',secrets.token_urlsafe(24))
        return HTMLResponse(ENV.get_template('login.html').render(csrf=token,error=error),status_code=401 if error else 200)
    async def guard(r,call_next):
        size=r.headers.get('content-length','0')
        if size.isdigit() and int(size)>22*1024*1024:return Response('Request too large',status_code=413)
        if test_mode or r.url.path.startswith('/static/'):
            response=await call_next(r)
        else:
            with db(path) as c:u=one(c,'SELECT username,territory,enabled,generation FROM beta_users WHERE username=?',(r.session.get('user',''),))
            valid=bool(u and u['enabled'] and u['generation']==r.session.get('generation'))
            if valid:
                r.state.user=u
                response=redirect('/') if r.url.path=='/login' else await call_next(r)
            else:
                if r.session.get('user'):r.session.clear()
                if guest_view and r.url.path!='/login':
                    # Read-only national view; every change is refused in form().
                    r.state.user=dict(username=GUEST_NAME,territory=p.NATIONAL,enabled=1,generation='');r.state.guest=True
                    response=await call_next(r)
                else:response=await call_next(r) if r.url.path=='/login' else redirect('/login')
        response.headers['Cache-Control']='no-store'
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response
    def redirect(url):return RedirectResponse(url,303)
    def render(r,c,page,title,**kw):
        token=r.session.setdefault('csrf',secrets.token_urlsafe(24));msg=r.session.pop('message','')
        return HTMLResponse(ENV.get_template('portal.html').render(page=page,title=title,scope=scope(r),national=p.NATIONAL,regions=p.regions(c),csrf=token,message=msg,connected=bool(os.getenv('GROQ_API_KEY')) and os.getenv('PUBLIC_AI_ENABLED','1')=='1',protected_connected=os.getenv('PROTECTED_AI_ENABLED')=='1',test_mode=test_mode,username=actor(r),today=TODAY(),categories=p.CATEGORIES,status=STATUS,public_free=os.getenv('PUBLIC_FREE_TEXT_ENABLED','1')=='1',project_corpus=os.getenv('PUBLIC_PROJECT_CORPUS_ENABLED','1')=='1',web_topics=online.TOPICS,**kw))
    def vis(c,table,r):return [x for x in rows(c,f'SELECT * FROM {table} ORDER BY id DESC') if (p.plan_visible(scope(r),x) if table=='p_plans' else p.visible(scope(r),x['territory']))]
    def goal_list(c,r):
        out=vis(c,'p_goals',r)
        if scope(r)!=p.NATIONAL:out=[x for x in out if x['status']=='active']
        for g in out:g['latest']=p.latest(c,g['id']);g['deviation']=None if not g['latest'] or g['target'] is None else round(g['latest']['value']-g['target'],4)
        return out
    async def form(r):
        if getattr(r.state,'guest',False):raise PermissionError(GUEST_DENIED)
        f=await r.form(max_files=2,max_fields=1200,max_part_size=21*1024*1024)
        if not secrets.compare_digest(str(f.get('csrf','')).encode(),str(r.session.get('csrf','!')).encode()):raise PermissionError('Форма устарела или сессия изменилась. Откройте нужный раздел заново и повторите действие.')
        return f
    async def upload(c,r,f,category):
        obj=f.get('file');
        if not obj or not getattr(obj,'filename',None):raise ValueError('Выберите файл.')
        if not test_mode and not f.get('demo_only'):raise ValueError('Подтвердите, что файл содержит только открытые или учебные данные.')
        data=await obj.read(20*1024*1024+1);return p.file_save(c,scope(r),obj.filename,data,f.get('title') or obj.filename,category,False)
    def render_plan(r,c,id,**kw):
        s=scope(r);x=p.scoped(c,'p_plans',int(id),s)
        goals=[g for g in goal_list(c,r) if g['status']=='active' and g['territory'] in (p.NATIONAL,x['territory'])]
        a=p.actions(c,x['id'])
        return render(r,c,'plan',x['title'],plan=x,actions=a,goals=goals,linked_goals=[g for g in goals if g['id'] in {y['goal'] for y in a}],summary=p.plan_summary(c,x['id']),reviews=[dict(v,refs=json.loads(v['sources'])) for v in rows(c,'SELECT * FROM p_ai_reviews WHERE plan=? AND territory=? ORDER BY id DESC',(id,s))],canwrite=s==x['territory'],**kw)
    async def get(r):
        page=r.path_params.get('page','home');id=r.path_params.get('id');s=scope(r)
        with db(path) as c:
            if page=='home':
                plans=[x for x in vis(c,'p_plans',r) if x['status']=='active' and (s==p.NATIONAL or x['territory']==s)]
                sums=[p.plan_summary(c,x['id']) for x in plans]; g=goal_list(c,r);local=next((x for x in p.region_table(c)['rows'] if x['cells'][0]==s),None)
                wage=next(x for x in dashboard(c) if x['id']=='monthly_gap');return render(r,c,page,'Сводка',plans=plans,counts={k:sum(x[k] for x in sums) for k in ('total','done','late')},goals=g,wage=wage,local=local,gggi=rows(c,'SELECT * FROM gggi_overall ORDER BY year DESC LIMIT 1')[0])
            if page=='analytics':
                cat=r.query_params.get('category','');items=[x for x in dashboard(c) if not cat or x['category']==cat];return render(r,c,page,'Мониторинг',items=items,category=cat,official=official(r),uploaded=[x for x in rows(c,'SELECT s.*,i.name,i.unit FROM p_stats s JOIN indicators i ON i.id=s.indicator ORDER BY year DESC') if x['territory']==s],indices=content(c,'indices'),gggi=rows(c,'SELECT * FROM gggi_overall ORDER BY year'),registry=content(c,'registry'))
            if page=='indicator':
                iid=str(id); item=next((x for x in dashboard(c) if x['id']==iid),None)
                if not item:raise ValueError('Показатель не найден.')
                extra=[x for x in rows(c,'SELECT * FROM p_stats WHERE indicator=? ORDER BY year',(iid,)) if x['territory']==s]
                return render(r,c,page,item['name'],item=item,extra=extra)
            if page=='regions':
                return render(r,c,page,'Регионы',table=p.region_table(c),goals=goal_list(c,r))
            if page=='region':
                territory=str(id)
                if territory not in p.regions(c):raise ValueError('Регион не найден.')
                row=next(x for x in p.region_table(c)['rows'] if x['cells'][0]==territory);goals=[g for g in goal_list(c,r) if g['territory']==territory];plans=[x for x in vis(c,'p_plans',r) if x['territory']==territory];return render(r,c,page,territory,row=row,headers=p.region_table(c)['headers'],goals=goals,plans=plans,territory=territory)
            if page=='goals':return render(r,c,page,'Цели и показатели',goals=goal_list(c,r),catalog=content(c,'kpi')['01_Национальные'],proposal=content(c,'kpi')['04_Регионы'],kpi21=kpi21.status(c) if s==p.NATIONAL else None)
            if page=='goal-new':
                if s!=p.NATIONAL:raise PermissionError('Проекты регистрирует Национальная комиссия.')
                parent=one(c,'SELECT * FROM p_goals WHERE id=?',(r.query_params.get('parent',''),));ind=one(c,'SELECT * FROM indicators WHERE id=?',(r.query_params.get('indicator',''),));territory=r.query_params.get('territory',p.NATIONAL);draft={};edit=None;regional_base=None
                if r.query_params.get('draft'):
                    review=p.scoped(c,'p_ai_reviews',int(r.query_params['draft']),s); idx=int(r.query_params.get('index','0'));proposal=json.loads(review['answer']);draft=proposal['goals'][idx]
                    if proposal.get('parent'):parent=one(c,'SELECT * FROM p_goals WHERE id=?',(proposal['parent'],));territory=proposal['territory']
                if r.query_params.get('edit'):
                    edit=p.scoped(c,'p_goals',int(r.query_params['edit']),s,True)
                    if edit['status']!='draft':raise ValueError('Редактировать можно только проект.')
                    draft=edit;territory=edit['territory'];parent=one(c,'SELECT * FROM p_goals WHERE id=?',(edit['parent'],));ind=one(c,'SELECT * FROM indicators WHERE id=?',(edit['indicator'],))
                if not edit and parent and parent['indicator']=='monthly_gap' and territory!=p.NATIONAL:
                    rr=next((x for x in p.region_table(c)['rows'] if x['cells'][0]==territory),None)
                    if rr and isinstance(rr['cells'][2],(int,float)):regional_base=round(100-rr['cells'][2],4)
                return render(r,c,page,'Новый показатель',parent=parent,ind=ind,territory=territory,draft=draft,edit=edit,regional_base=regional_base,parents=[x for x in goal_list(c,r) if x['territory']==p.NATIONAL],indicators=rows(c,'SELECT * FROM indicators ORDER BY name'))
            if page=='goal':
                g=p.scoped(c,'p_goals',int(id),s)
                if s!=p.NATIONAL and g['status']!='active':raise PermissionError('Проект пока не зарегистрирован.')
                period=r.query_params.get('period',str(g['year'])+'-12-31');p.day(period);children=[x for x in goal_list(c,r) if x['parent']==g['id']];obs=rows(c,'SELECT * FROM p_observations WHERE goal=? ORDER BY period DESC,id DESC',(g['id'],));return render(r,c,page,g['name'],g=g,children=children,observations=obs,aggregate=p.aggregate(c,g,period) if g['territory']==p.NATIONAL and s==p.NATIONAL else None,period=period,plans=[x for x in rows(c,'SELECT DISTINCT p.* FROM p_plans p JOIN p_actions a ON a.plan=p.id WHERE a.goal=?',(id,)) if p.plan_visible(s,x)])
            if page=='plans':
                plans=vis(c,'p_plans',r);[x.update(p.plan_summary(c,x['id'])) for x in plans];return render(r,c,page,'Планы и результаты',plans=plans)
            if page=='plan':return render_plan(r,c,int(id))
            if page=='action':
                a=one(c,'SELECT * FROM p_actions WHERE id=?',(id,));
                if not a:raise ValueError('Мероприятие не найдено.')
                x=p.scoped(c,'p_plans',a['plan'],s);return render(r,c,page,a['title'],action=a,plan=x,goals=[g for g in goal_list(c,r) if g['status']=='active' and g['territory'] in (p.NATIONAL,x['territory'])],updates=rows(c,'SELECT * FROM p_updates WHERE action=? ORDER BY period DESC,id DESC',(id,)),canwrite=s==x['territory'])
            if page=='documents':
                q=r.query_params.get('q','').casefold();files=[x for x in rows(c,'SELECT id,territory,title,category,filename,public,created FROM p_files ORDER BY id DESC') if x['territory']==s and q in x['title'].casefold()];docs=[x for x in rows(c,'SELECT * FROM documents ORDER BY title') if q in x['title'].casefold()];return render(r,c,page,'Документы и данные',files=files,docs=docs,q=q)
            if page=='document':
                f=p.scoped(c,'p_files',int(id),s);return render(r,c,page,f['title'],file=f,fetch=one(c,'SELECT * FROM beta_fetches WHERE file_id=? ORDER BY id DESC LIMIT 1',(id,)),fragments=rows(c,'SELECT * FROM p_fragments WHERE file_id=? LIMIT 80',(id,)))
            if page=='source':
                d=one(c,'SELECT * FROM documents WHERE id=?',(id,));
                if not d:raise ValueError('Источник не найден.')
                return render(r,c,page,d['title'],doc=d,bns_status=online.dataset_status(c,s) if d['id']=='bns' else [],fragments=rows(c,'SELECT f.* FROM fragments f JOIN document_versions v ON v.id=f.version_id WHERE v.document_id=?',(id,)))
            if page=='import':
                x=p.scoped(c,'p_imports',int(id),s,True);return render(r,c,page,'Проверка извлечённых данных',item=x,records=json.loads(x['payload']),goals=[g for g in goal_list(c,r) if g['status']=='active' and g['territory'] in (p.NATIONAL,x['territory'])])
            if page=='assistant':
                threads=threads_for(c,r);tid=r.query_params.get('thread');thread=thread_for(c,r,int(tid)) if tid else None;messages=rows(c,'SELECT * FROM p_messages WHERE thread=? ORDER BY id',(thread['id'],)) if thread else [];[m.update(refs=json.loads(m['sources'])) for m in messages];return render(r,c,page,'Помощник',threads=threads,thread=thread,messages=messages,question=r.query_params.get('q',''),studies=studies(r))
            if page=='online':return render(r,c,page,'Открытые источники',topics=online.TOPICS,datasets=online.BNS,bns_status=online.dataset_status(c,s),catalog_url=online.CATALOG,employment_catalog=online.EMPLOYMENT_CATALOG)
            if page=='kpi-review':
                x=p.scoped(c,'p_ai_reviews',int(id),s);return render(r,c,page,'Предложения по показателям',review=x,drafts=json.loads(x['answer'])['goals'],proposal_data=json.loads(x['answer']),refs=json.loads(x['sources']))
            raise ValueError('Страница не найдена.')
    async def post(r):
        f=await form(r);op=r.path_params['op'];s=scope(r);dest='/';message='Изменения сохранены.'
        with db(path) as c:
            if op=='logout':
                if not test_mode:c.execute('UPDATE beta_users SET generation=? WHERE username=?',(secrets.token_hex(16),actor(r)))
                r.session.clear();return redirect('/login')
            if op=='scope':
                if not test_mode:raise PermissionError('Кабинет определяется учётной записью.')
                t=f.get('scope');
                if t not in [p.NATIONAL]+p.regions(c):raise ValueError('Выберите кабинет.')
                r.session['scope']=t;return redirect('/')
            if op=='goal-create':dest='/goal/'+str(p.goal_create(c,s,f,int(f['edit']) if f.get('edit') else None))
            elif op=='kpi21-load':
                if s!=p.NATIONAL:raise PermissionError('Проекты целей загружает Национальная комиссия.')
                res=kpi21.load(c);dest='/goals';message=f'Загружено проектов целей: {res["created"]}. Уже были в портале: {res["skipped"]}. Каждую цель регистрируют отдельно, после проверки базы и целевого значения.'
            elif op=='goal-activate':p.activate_goal(c,s,int(f['id']),f.get('basis'));dest='/goal/'+f['id']
            elif op=='goal-observe':p.observe(c,s,int(f['id']),f);dest='/goal/'+f['id']
            elif op=='goal-archive':
                x=p.scoped(c,'p_goals',int(f['id']),s,True)
                if s!=p.NATIONAL:raise PermissionError('Нет доступа.')
                if one(c,'SELECT id FROM p_goals WHERE parent=? AND status="active"',(x['id'],)):raise ValueError('Сначала архивируйте действующие региональные цели.')
                c.execute('UPDATE p_goals SET status="archive" WHERE id=?',(x['id'],));dest='/goals'
            elif op=='plan-create':dest='/plan/'+str(p.create_plan(c,s,f))
            elif op=='action-add':p.add_action(c,s,int(f['plan']),f);dest='/plan/'+f['plan']
            elif op=='plan-activate':p.activate_plan(c,s,int(f['id']),f.get('basis'));dest='/plan/'+f['id']
            elif op=='action-edit':
                a=one(c,'SELECT * FROM p_actions WHERE id=?',(int(f['id']),));x=p.scoped(c,'p_plans',a['plan'],s,True)
                if x['status']!='draft':raise ValueError('План уже действует.')
                new=p.add_action(c,s,x['id'],f);c.execute('DELETE FROM p_actions WHERE id=?',(a['id'],));dest='/plan/'+str(x['id'])
            elif op=='action-update':
                file_id=await upload(c,r,f,'Подтверждение результата') if getattr(f.get('file'),'filename',None) else None;p.update_action(c,s,int(f['id']),f,file_id);dest='/action/'+f['id']
            elif op=='upload':
                kind=f.get('kind','document');file_id=await upload(c,r,f,f.get('category','Документ'));dest='/document/'+str(file_id)
                if kind in ('stats','plan'):
                    try:parsed=p.parse_import(c,file_id,s,kind)
                    except ValueError as e:message=str(e)
                    else:
                        iid=c.execute('INSERT INTO p_imports(territory,file_id,kind,payload) VALUES(?,?,?,?)',(s,file_id,kind,json.dumps(parsed,ensure_ascii=False))).lastrowid;dest='/import/'+str(iid);message='Проверьте таблицу перед сохранением.'
            elif op=='import-apply':
                result=p.apply_import(c,s,int(f['id']),f);dest='/plan/'+str(result) if result else '/analytics'
            elif op=='online-search':
                topic=f.get('topic','')
                if topic not in online.TOPICS:raise ValueError('Выберите открытую тему.')
                sec.audit(c,actor(r),'web_search','requested');c.commit()
                try:answer=await run_in_threadpool(online.search,topic)
                except ValueError:
                    sec.audit(c,actor(r),'web_search','failed');c.commit();raise
                sec.audit(c,actor(r),'web_search','ok')
                tid=c.execute('INSERT INTO p_threads(territory,title,owner,mode) VALUES(?,?,?,?)',(s,online.TOPICS[topic][:100],actor(r),'web')).lastrowid
                c.execute('INSERT INTO p_messages(thread,question,answer,sources) VALUES(?,?,?,?)',(tid,online.TOPICS[topic],answer,'[]'));dest='/assistant?thread='+str(tid)
            elif op=='bns-fetch':
                sec.audit(c,actor(r),'bns_fetch','requested');c.commit()
                try:
                    title,url,name,data=await run_in_threadpool(online.fetch_bns,f.get('dataset',''));file_id=p.file_save(c,s,name,data,'БНС: '+title,'Официальная статистика',True);online.index_bns(c,f.get('dataset',''),data)
                except (ValueError,zipfile.BadZipFile) as e:
                    c.rollback();sec.audit(c,actor(r),'bns_fetch','failed');c.commit();response=render(r,c,'online','Открытые источники',topics=online.TOPICS,datasets=online.BNS,bns_status=online.dataset_status(c,s),catalog_url=online.CATALOG,employment_catalog=online.EMPLOYMENT_CATALOG,bns_error=str(e) if isinstance(e,ValueError) else 'БНС вернул повреждённый XLSX. Прежние данные сохранены.');response.status_code=400;return response
                c.execute('INSERT INTO beta_fetches(file_id,url) VALUES(?,?)',(file_id,url));sec.audit(c,actor(r),'bns_fetch','ok');dest='/document/'+str(file_id);message='Оригинал БНС сохранён. Проверьте таблицу: значения KPI не заменены автоматически.'
            elif op=='plan-public-ai':
                # Plan ID is used exclusively for local authorization and attaching the review.
                # No plan object, original document, goal or observation enters the public request.
                plan=p.scoped(c,'p_plans',int(f['id']),s)
                copy=str(f.get('public_copy',''));question=str(f.get('question',''))
                try:
                    if f.get('public_mode')!='1' or f.get('consent')!='1' or os.getenv('PUBLIC_FREE_TEXT_ENABLED','1')!='1':
                        raise PermissionError('Для отправки открытой копии подтвердите разрешение на передачу Groq.')
                    copy=p.text(copy,'Открытая копия',3500);question=p.text(question,'Вопрос',1000)
                except (ValueError,PermissionError) as e:
                    sec.audit(c,actor(r),'ai_public_plan','blocked');c.commit()
                    result=render_plan(r,c,plan['id'],public_plan_error=str(e),public_copy=copy[:3500],public_question=question[:1000]);result.status_code=403 if isinstance(e,PermissionError) else 400;return result
                q='Задача пользователя: '+question+'\nОткрытая копия, предоставленная и разрешённая пользователем для внешней обработки:\n'+copy
                sec.audit(c,actor(r),'ai_public_plan','requested');c.commit()
                def ask_public_copy():
                    with db(path) as read:return ai.run(read,p.NATIONAL,q,mode='public-plan',public=True)
                try:answer,refs=await run_in_threadpool(ask_public_copy)
                except ValueError as e:
                    sec.audit(c,actor(r),'ai_public_plan','failed');c.commit()
                    return render_plan(r,c,plan['id'],public_plan_error=str(e),public_copy=copy,public_question=question)
                sec.audit(c,actor(r),'ai_public_plan','ok')
                c.execute('INSERT INTO p_ai_reviews(territory,plan,answer,sources) VALUES(?,?,?,?)',(s,plan['id'],'Анализ Groq: только явно разрешённая открытая копия, не оригинал плана.\n\n'+answer,json.dumps(refs,ensure_ascii=False)))
                dest='/plan/'+str(plan['id']);message='Анализ открытой копии сохранён. Оригинал не передавался.'
            elif op in ('chat','kpi-ai','plan-ai','regional-ai','plan-draft','plan-extract'):
                public=f.get('public_mode')=='1'
                if public and (op not in ('chat','kpi-ai','plan-draft') or not f.get('consent') or os.getenv('PUBLIC_FREE_TEXT_ENABLED','1')!='1'):
                    sec.audit(c,actor(r),'ai_public','blocked');c.commit()
                    if op=='chat':
                        thread=thread_for(c,r,int(f['thread'])) if f.get('thread') else None
                        messages=[dict(x,refs=json.loads(x['sources'])) for x in rows(c,'SELECT * FROM p_messages WHERE thread=? ORDER BY id',(thread['id'],))] if thread else []
                        result=render(r,c,'assistant','Помощник',threads=threads_for(c,r),thread=thread,messages=messages,question=str(f.get('question',''))[:3000],error='Подтвердите разрешение на передачу открытого вопроса Groq или выберите внутренний режим. Запрос не отправлен.');result.status_code=403;return result
                    raise PermissionError('Внешнему ИИ можно передавать только явно разрешённый открытый вопрос, без рабочих материалов.')
                q=p.text(f.get('question'),'Вопрос',3000);history=[];plan=None;tid=None
                web_topic=f.get('web_topic') or None
                if web_topic and (not public or op!='chat' or web_topic not in online.TOPICS):raise ValueError('Поиск доступен только в открытом разговоре по разрешённой теме.')
                if op=='chat' and f.get('thread'):
                    tid=int(f['thread']);thread=thread_for(c,r,tid);
                    if thread['mode']!=('public' if public else 'protected'):raise ValueError('Для смены режима начните новый разговор.')
                    history=[{'question':x['question'],'summary':x['answer']} for x in rows(c,'SELECT * FROM p_messages WHERE thread=? ORDER BY id',(tid,))][-5:]
                if op=='plan-ai':plan=p.scoped(c,'p_plans',int(f['id']),s)
                if op in ('kpi-ai','regional-ai') and s!=p.NATIONAL:raise PermissionError('Проекты KPI формируются национальным кабинетом.')
                parent=None;territory=None;file=None
                if op=='plan-extract':file=p.scoped(c,'p_files',int(f['id']),s,True)
                if op=='plan-extract' and os.getenv('PROTECTED_AI_ENABLED')!='1':
                    parsed=p.parse_import(c,file['id'],s,'plan')
                    iid=c.execute('INSERT INTO p_imports(territory,file_id,kind,payload) VALUES(?,?,?,?)',(s,file['id'],'plan',json.dumps(parsed,ensure_ascii=False))).lastrowid
                    sec.audit(c,actor(r),'local_plan_import','ok');return redirect('/import/'+str(iid))
                if op=='regional-ai':
                    parent=p.scoped(c,'p_goals',int(f['parent']),s);territory=f.get('territory')
                    if parent['territory']!=p.NATIONAL or parent['aggregation']=='national' or territory not in p.regions(c):raise ValueError('Выберите применимый национальный KPI и регион.')
                    q='Регион '+territory+'. Национальный KPI: '+json.dumps({k:parent[k] for k in ('name','category','unit','formula','aggregation','target','year','source')},ensure_ascii=False)+'. Предложи региональный KPI для вклада в национальную цель. Если прямая агрегация применима, сохрани формулу, единицу и направление. '+q
                # Use a separate read-only connection in a worker thread; no event-loop blocking during API calls.
                def ask():
                    if op=='regional-ai' and os.getenv('PROTECTED_AI_ENABLED')!='1' and parent['aggregation'] in ('ratio','sum'):
                        draft={k:parent[k] for k in ('name','category','unit','direction','formula','source','aggregation')};draft['rationale']='Локальное формирование проекта по правилу прямой агрегации, не вывод ИИ. Проверьте сопоставимость данных, базу, охват и реалистичность региональной цели; числовая цель не предложена.'
                        return json.dumps({'goals':[draft]},ensure_ascii=False),[]
                    with db(path) as read: return ai.run(read,s,q,history,plan,'kpi' if op in ('kpi-ai','regional-ai') else op if op in ('plan-draft','plan-extract') else 'plan' if plan else 'chat',file=file,public=public,public_history=history if public else (),web_topic=web_topic)
                event='ai_public' if public else 'ai_protected_or_local'
                sec.audit(c,actor(r),event,'requested');c.commit()
                try:answer,refs=await run_in_threadpool(ask)
                except ValueError as e:
                    sec.audit(c,actor(r),event,'failed');c.commit()
                    if op=='chat':return render(r,c,'assistant','Помощник',threads=threads_for(c,r),thread=thread_for(c,r,tid) if tid else None,messages=[dict(x,refs=json.loads(x['sources'])) for x in rows(c,'SELECT * FROM p_messages WHERE thread=? ORDER BY id',(tid,))] if tid else [],question=q,error=str(e))
                    raise
                sec.audit(c,actor(r),event,'ok')
                if op=='chat':
                    if not tid:tid=c.execute('INSERT INTO p_threads(territory,title,owner,mode) VALUES(?,?,?,?)',(s,q[:100],actor(r),'public' if public else 'protected')).lastrowid
                    c.execute('INSERT INTO p_messages(thread,question,answer,sources) VALUES(?,?,?,?)',(tid,q,answer,json.dumps(refs,ensure_ascii=False)));dest='/assistant?thread='+str(tid)
                elif op in ('plan-draft','plan-extract'):
                    try:
                        result=json.loads(answer)['actions'];assert isinstance(result,list) and 0<len(result)<=8
                        result=[{k:(x.get(k) if x.get(k) is not None else '') for k in ('title','owner','deadline','metric','unit','target','resources','_loc')} for x in result]
                        assert all(all(isinstance(v,(str,int,float)) and len(str(v))<=4000 for v in x.values()) for x in result)
                    except (KeyError,TypeError,ValueError,AssertionError):raise ValueError('Не удалось извлечь структурированные мероприятия. Попробуйте более короткий документ или внесите их вручную.')
                    iid=c.execute('INSERT INTO p_imports(territory,file_id,kind,payload) VALUES(?,?,?,?)',(s,file['id'] if file else None,'plan',json.dumps(result,ensure_ascii=False))).lastrowid
                    c.execute('INSERT INTO p_ai_reviews(territory,answer,sources) VALUES(?,?,?)',(s,answer,json.dumps(refs,ensure_ascii=False)))
                    dest='/import/'+str(iid);message='Проект ИИ: проверьте каждую строку. Передана выборка, не весь документ; дополните пропущенные мероприятия вручную.'
                else:
                    if op in ('kpi-ai','regional-ai'):
                        try:
                            d=json.loads(answer);gs=d['goals'];assert isinstance(gs,list) and 0<len(gs)<=4
                            assert all(isinstance(g,dict) and all(isinstance(g.get(k),str) and len(g[k])<=4000 for k in ('name','category','unit','direction','formula','source','aggregation','rationale')) for g in gs)
                        except (ValueError,KeyError,TypeError,AssertionError):raise ValueError('ИИ не сформировал корректный проект. Попробуйте одно направление.')
                        if parent:d.update(parent=parent['id'],territory=territory);answer=json.dumps(d,ensure_ascii=False)
                    rid=c.execute('INSERT INTO p_ai_reviews(territory,plan,answer,sources) VALUES(?,?,?,?)',(s,plan['id'] if plan else None,answer,json.dumps(refs,ensure_ascii=False))).lastrowid;dest='/plan/'+str(plan['id']) if plan else '/kpi-review/'+str(rid)
            else:raise ValueError('Неизвестное действие.')
        r.session['message']=message;return redirect(dest)
    async def download(r):
        kind=r.path_params['kind'];id=r.path_params.get('id');s=scope(r)
        with db(path) as c:
            if kind in ('file','preview'):
                f=p.scoped(c,'p_files',int(id),s);from urllib.parse import quote
                inline=False;return Response(f['bytes'],media_type='application/pdf' if inline else 'application/octet-stream',headers={'Content-Disposition':('inline' if inline else 'attachment')+"; filename*=UTF-8''"+quote(f['filename']),'X-Content-Type-Options':'nosniff'})
            if kind=='template':
                from openpyxl import Workbook
                w=Workbook();ws=w.active;ws.append(p.HEADERS[id]);
                if id=='stats':ws.append(['Разрыв в среднемесячной оплате труда (1-Т)',2025,None,'Укажите источник'])
                return xlsx(w,'template-'+id+'.xlsx')
            if kind=='goals':
                from openpyxl import Workbook
                w=Workbook();ws=w.active;ws.append(['Территория','Показатель','Статус','Единица','База','Год базы','Цель','Год','Формула','Источник','Обоснование','Основание']);
                for g in goal_list(c,r):ws.append([g[k] for k in ('territory','name','status','unit','base','base_year','target','year','formula','source','rationale','basis')])
                return xlsx(w,'goals.xlsx')
            if kind=='plan':
                from openpyxl import Workbook
                x=p.scoped(c,'p_plans',int(id),s);w=Workbook();ws=w.active;ws.append(['Территория','Мероприятие','Ответственный','Срок','Результат','Единица','План','Факт','Статус','Дата','Комментарий']);
                for a in p.actions(c,x['id']):ws.append([x['territory'],a['title'],a['owner'],a['deadline'],a['metric'],a['unit'],a['target'],a['last']['actual'] if a['last'] else None,a['label'],a['last']['period'] if a['last'] else None,a['last']['note'] if a['last'] else None])
                return xlsx(w,'plan-report.xlsx')
            if kind=='brief':
                m=one(c,'SELECT * FROM p_messages WHERE id=?',(id,));
                if not m:raise ValueError('Ответ не найден.')
                thread_for(c,r,m['thread'])
                from docx import Document
                d=Document();d.add_heading('Проект аналитической справки',0);d.add_paragraph('Требует проверки. Демонстрационный портал.');d.add_heading(m['question'],1);d.add_paragraph(m['answer']);d.add_heading('Переданные источники',1)
                for i,x in enumerate(json.loads(m['sources']),1):d.add_paragraph(f"[{i}] {x['name']}"+(' · '+x['url'] if x.get('url') else ''))
                b=io.BytesIO();d.save(b);return Response(b.getvalue(),media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers={'Content-Disposition':'attachment; filename=brief.docx'})
        raise ValueError('Файл не найден.')
    def xlsx(w,name):
        # Prevent spreadsheet formula injection from user text.
        from openpyxl.styles import Font,PatternFill
        for ws in w:
            ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
            for row in ws:
                for cell in row:
                    if isinstance(cell.value,str) and cell.value.startswith(('=','+','-','@')):cell.data_type='s'
            for cell in ws[1]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='174663')
            for col in ws.columns:ws.column_dimensions[col[0].column_letter].width=min(48,max(15,len(str(col[0].value))+4))
        b=io.BytesIO();w.save(b);return Response(b.getvalue(),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename='+name})
    async def err(r,e):
        if r.url.path=='/login':
            token=r.session.setdefault('csrf',secrets.token_urlsafe(24))
            return HTMLResponse(ENV.get_template('login.html').render(csrf=token,error='Страница входа устарела. Повторите вход.'),status_code=400)
        with db(path) as c:
            if isinstance(e,PermissionError):sec.audit(c,actor(r),'access','denied')
            response=render(r,c,'error','Не удалось выполнить действие',error=str(e) if not isinstance(e,sqlite3.IntegrityError) else 'Такая запись уже существует или нарушена связь данных.');response.status_code=403 if isinstance(e,PermissionError) else 400;return response
    def shell():
        if not test_mode:return {}
        with db(path) as c:return dict(test_mode=True,regions=p.regions(c))
    app=Starlette(routes=intel_routes(intel_path,ENV,actor,scope,p.NATIONAL,form,shell)+[Route('/login',login,methods=['GET','POST']),Route('/',get),Route('/do/{op}',post,methods=['POST']),Route('/download/{kind}/{id}',download),Route('/download/{kind}',download),Mount('/static',StaticFiles(directory=ROOT/'static')),Route('/{page}/{id}',get),Route('/{page}',get)],exception_handlers={ValueError:err,PermissionError:err,sqlite3.IntegrityError:err,zipfile.BadZipFile:err})
    app.add_middleware(BaseHTTPMiddleware,dispatch=guard)
    app.add_middleware(StableSessionMiddleware,secret_key=session_key(path),force_secure=(not test_mode and os.getenv('CODESPACES','').lower()=='true') or os.getenv('PORTAL_HTTPS_ONLY')=='1')
    return app
if __name__=='__main__':
    import uvicorn
    print('Commission Portal 6.0 | Intelligence',flush=True)
    uvicorn.run(create_app(),host='0.0.0.0',port=int(os.getenv('PORT','5000')),access_log=False)
