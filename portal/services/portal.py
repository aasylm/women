import json, math, hashlib, io, csv, zipfile, re
from datetime import date
from pathlib import Path
from config import ROOT
from models import init, rows, one, log
from services.demo_service import initialize, content
from services.retrieval_service import extract, stems
NATIONAL='Республика'
CATEGORIES=['Экономика','Управление','Образование','Здоровье','Семья','Безопасность']
SCHEMA='''
CREATE TABLE IF NOT EXISTS p_goals(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, indicator TEXT REFERENCES indicators(id), parent INTEGER REFERENCES p_goals(id), name TEXT NOT NULL, category TEXT NOT NULL, unit TEXT NOT NULL, direction TEXT NOT NULL, formula TEXT NOT NULL, source TEXT NOT NULL, aggregation TEXT NOT NULL, base REAL, base_year INTEGER, target REAL, year INTEGER NOT NULL, rationale TEXT NOT NULL, basis TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'draft', created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE UNIQUE INDEX IF NOT EXISTS p_active_goal ON p_goals(territory,name,year) WHERE status='active';
CREATE TABLE IF NOT EXISTS p_observations(id INTEGER PRIMARY KEY, goal INTEGER NOT NULL REFERENCES p_goals(id), period TEXT NOT NULL, value REAL NOT NULL, numerator REAL, denominator REAL, source TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS p_plans(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, title TEXT NOT NULL, year INTEGER NOT NULL, status TEXT DEFAULT 'draft', basis TEXT DEFAULT '', original INTEGER REFERENCES p_files(id), created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS p_actions(id INTEGER PRIMARY KEY, plan INTEGER NOT NULL REFERENCES p_plans(id), goal INTEGER REFERENCES p_goals(id), title TEXT NOT NULL, owner TEXT NOT NULL, deadline TEXT NOT NULL, metric TEXT NOT NULL, unit TEXT NOT NULL, target REAL, resources TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS p_updates(id INTEGER PRIMARY KEY, action INTEGER NOT NULL REFERENCES p_actions(id), period TEXT NOT NULL, state TEXT NOT NULL, actual REAL, note TEXT NOT NULL, file_id INTEGER REFERENCES p_files(id), created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS p_files(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, title TEXT NOT NULL, category TEXT NOT NULL, filename TEXT NOT NULL, sha TEXT NOT NULL, bytes BLOB NOT NULL, public INTEGER NOT NULL DEFAULT 0, created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(territory,sha));
CREATE TABLE IF NOT EXISTS p_fragments(id INTEGER PRIMARY KEY, file_id INTEGER REFERENCES p_files(id), locator TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS p_imports(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, file_id INTEGER REFERENCES p_files(id), kind TEXT NOT NULL, payload TEXT NOT NULL, applied INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS p_stats(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, indicator TEXT NOT NULL REFERENCES indicators(id), year INTEGER NOT NULL, value REAL NOT NULL, numerator REAL, denominator REAL, source TEXT NOT NULL, file_id INTEGER REFERENCES p_files(id), UNIQUE(territory,indicator,year,source));
CREATE TABLE IF NOT EXISTS p_threads(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, title TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS p_messages(id INTEGER PRIMARY KEY, thread INTEGER REFERENCES p_threads(id), question TEXT NOT NULL, answer TEXT NOT NULL, sources TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS p_ai_reviews(id INTEGER PRIMARY KEY, territory TEXT NOT NULL, plan INTEGER REFERENCES p_plans(id), answer TEXT NOT NULL, sources TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
'''
def setup(c):
    init(c); initialize(c); c.executescript(SCHEMA)
def regions(c):return [r['cells'][0] for r in content(c,'kpi')['17_Базы_регионов']['rows'] if r['cells'][0]!='РК']
def region_table(c):return content(c,'kpi')['17_Базы_регионов']
def visible(scope,territory):return scope==NATIONAL or scope==territory or territory==NATIONAL
def writable(scope,territory):return scope==NATIONAL or scope==territory
def plan_visible(scope,x):return x['territory']==scope or (x['status']!='draft' and visible(scope,x['territory']))
def scoped(c,table,id,scope,write=False):
    assert table in ('p_goals','p_plans','p_files','p_imports','p_threads','p_ai_reviews')
    x=one(c,f'SELECT * FROM {table} WHERE id=?',(id,))
    if not x or not (writable if write else visible)(scope,x['territory']):raise PermissionError('Нет доступа к этому материалу.')
    if table in ('p_files','p_imports','p_ai_reviews','p_threads') and x['territory']!=scope:raise PermissionError('Материал доступен только своей организации.')
    if table=='p_plans' and (not plan_visible(scope,x) or write and x['territory']!=scope):raise PermissionError('Черновик и изменение плана доступны только своей организации.')
    return x
def text(v,label,maxlen=4000):
    v=str(v or '').strip()
    if not v or len(v)>maxlen:raise ValueError(f'Заполните поле «{label}» (до {maxlen} знаков).')
    return v
def num(v,required=False):
    if v is None or str(v).strip()=='':
        if required:raise ValueError('Укажите числовое значение.')
        return None
    try:n=float(str(v).replace(',','.'))
    except ValueError:raise ValueError('Введите число, например 23,5.')
    if not math.isfinite(n):raise ValueError('Недопустимое число.')
    return n
def year(v):
    n=num(v,True)
    if n!=int(n) or not 1900<=n<=2100:raise ValueError('Укажите год от 1900 до 2100.')
    return int(n)
def day(v):
    try:return date.fromisoformat(str(v)).isoformat()
    except ValueError:raise ValueError('Укажите дату.')
def rangecheck(v,unit):
    if v is not None and unit=='%' and not 0<=v<=100:raise ValueError('Процент должен быть от 0 до 100.')
    return v
def audit(c,scope,kind,id,data):log(c,scope,kind,id,None,data)
def goal_create(c,scope,f,edit=None):
    if scope!=NATIONAL:raise PermissionError('Проекты целей регистрирует Национальная комиссия.')
    territory=f.get('territory',NATIONAL)
    if territory not in [NATIONAL]+regions(c):raise ValueError('Выберите территорию.')
    parent=int(f['parent']) if f.get('parent') else None
    p=scoped(c,'p_goals',parent,scope) if parent else None
    if territory!=NATIONAL and (not p or p['territory']!=NATIONAL):raise ValueError('Выберите связанный национальный показатель.')
    if territory==NATIONAL and parent:raise ValueError('Национальный показатель не имеет родительского KPI.')
    indicator=f.get('indicator') or None
    if indicator and not one(c,'SELECT id FROM indicators WHERE id=?',(indicator,)):raise ValueError('Неизвестный показатель.')
    if p and f.get('aggregation')=='ratio' and p['aggregation']!='ratio':raise ValueError('Методика не совпадает с национальной.')
    name=text(f.get('name'),'Название',250); unit=text(f.get('unit'),'Единица',40); direction=f.get('direction'); agg=f.get('aggregation'); category=f.get('category')
    if direction not in ('lower','higher') or agg not in ('ratio','sum','contribution','national','none') or category not in CATEGORIES:raise ValueError('Проверьте методику показателя.')
    if agg=='ratio' and unit!='%':raise ValueError('Агрегация долей доступна для процентов.')
    if territory!=NATIONAL and agg=='national':raise ValueError('Показатель только национального уровня.')
    if p and p['aggregation']=='national':raise ValueError('Для данного KPI регионализация не предусмотрена.')
    if p and territory!=NATIONAL and p['category']!=category:raise ValueError('Направление должно совпадать с национальной целью.')
    if p and agg in ('sum','ratio') and (p['aggregation']!=agg or p['unit']!=unit or p['direction']!=direction or p['formula']!=f.get('formula') or p['year']!=year(f.get('year'))):raise ValueError('Для прямой агрегации нужны одинаковые формула, единица, направление и год.')
    v=(territory,indicator,parent,name,category,unit,direction,text(f.get('formula'),'Методика'),text(f.get('source'),'Источник'),agg,rangecheck(num(f.get('base')),unit),year(f['base_year']) if f.get('base_year') else None,rangecheck(num(f.get('target')),unit),year(f.get('year')),text(f.get('rationale'),'Обоснование'))
    if v[10] is not None and v[11] is None:raise ValueError('Укажите год базового значения.')
    fields='territory,indicator,parent,name,category,unit,direction,formula,source,aggregation,base,base_year,target,year,rationale'
    if edit:
        old=scoped(c,'p_goals',edit,scope,True)
        if old['status']!='draft' or one(c,'SELECT id FROM p_goals WHERE parent=?',(edit,)):raise ValueError('Редактирование возможно для проекта без связанных региональных целей.')
        c.execute('UPDATE p_goals SET '+','.join(k+'=?' for k in fields.split(','))+' WHERE id=?',(*v,edit));id=edit
    else:id=c.execute('INSERT INTO p_goals('+fields+') VALUES('+','.join('?'*len(v))+')',v).lastrowid
    audit(c,scope,'goal',id,{'status':'draft'});return id
def activate_goal(c,scope,id,basis):
    g=scoped(c,'p_goals',id,scope,True)
    if scope!=NATIONAL or g['status']!='draft':raise ValueError('Регистрация доступна для проекта в национальном кабинете.')
    if g['parent'] and g['aggregation'] in ('sum','ratio') and one(c,'SELECT id FROM p_goals WHERE parent=? AND territory=? AND status="active" AND aggregation IN ("sum","ratio")',(g['parent'],g['territory'])):raise ValueError('Для этого региона уже действует сопоставимая цель.')
    if g['target'] is None:raise ValueError('Нельзя зарегистрировать цель без целевого значения.')
    if g['parent'] and scoped(c,'p_goals',g['parent'],scope)['status']!='active':raise ValueError('Сначала зарегистрируйте национальную цель.')
    c.execute('UPDATE p_goals SET status="active",basis=? WHERE id=?',(text(basis,'Основание'),id));audit(c,scope,'goal',id,{'status':'active','basis':basis})
def observe(c,scope,id,f):
    g=scoped(c,'p_goals',id,scope,True)
    if g['territory']!=scope:raise PermissionError('Факт вносит соответствующая комиссия.')
    if g['status']!='active':raise ValueError('Сначала зарегистрируйте цель.')
    period=day(f.get('period'));n=num(f.get('numerator'));d=num(f.get('denominator'))
    if g['aggregation']=='ratio':
        if n is None or d is None or d<=0 or not 0<=n<=d:raise ValueError('Укажите числитель и положительный знаменатель (числитель не больше знаменателя).')
        val=100*n/d
    else:val=rangecheck(num(f.get('value'),True),g['unit']);n=d=None
    src=text(f.get('source'),'Источник');c.execute('INSERT INTO p_observations(goal,period,value,numerator,denominator,source) VALUES(?,?,?,?,?,?)',(id,period,val,n,d,src));audit(c,scope,'observation',id,{'period':period,'value':val})
def latest(c,id,period=None):
    return one(c,'SELECT * FROM p_observations WHERE goal=? '+('AND period=? ' if period else '')+'ORDER BY period DESC,id DESC LIMIT 1',(id,period) if period else (id,))
def aggregate(c,g,period):
    children=rows(c,'SELECT * FROM p_goals WHERE parent=? AND status="active"',(g['id'],));eligible=[x for x in children if x['aggregation']==g['aggregation'] and x['unit']==g['unit'] and x['formula']==g['formula'] and x['year']==g['year']]; pairs=[(x,latest(c,x['id'],period)) for x in eligible]; used=[(x,o) for x,o in pairs if o]; result={'value':None,'covered':len({x['territory'] for x,o in used}),'expected':len(regions(c)),'period':period,'reason':''}
    if g['aggregation'] not in ('ratio','sum'):result['reason']='Прямое укрупнение не применяется.';return result
    if len(used)!=len({x['territory'] for x,o in used}):result['reason']='Несколько наблюдений для одной территории.';return result
    if not used:result['reason']='Нет сопоставимых наблюдений.';return result
    if g['aggregation']=='sum':result['value']=sum(o['value'] for x,o in used)
    elif all(o['denominator'] and o['numerator'] is not None for x,o in used):result['value']=100*sum(o['numerator'] for x,o in used)/sum(o['denominator'] for x,o in used)
    result['reason']='Расчёт по охваченным регионам, не официальное значение страны.';return result
def create_plan(c,scope,f,original=None):
    territory=f.get('territory',scope)
    if territory not in [NATIONAL]+regions(c) or territory!=scope:raise PermissionError('План создаётся только в кабинете своей организации.')
    if original:scoped(c,'p_files',original,scope)
    id=c.execute('INSERT INTO p_plans(territory,title,year,original) VALUES(?,?,?,?)',(territory,text(f.get('title'),'Название',250),year(f.get('year')),original)).lastrowid;return id
def add_action(c,scope,plan,f):
    p=scoped(c,'p_plans',plan,scope,True)
    if p['status']!='draft':raise ValueError('Для изменения действующего плана создайте новую редакцию.')
    goal=int(f['goal']) if f.get('goal') else None
    if goal:
        g=scoped(c,'p_goals',goal,scope)
        if g['territory'] not in (NATIONAL,p['territory']) or g['status']!='active':raise ValueError('Выберите действующую цель этого региона или страны.')
    unit=text(f.get('unit'),'Единица',40);target=rangecheck(num(f.get('target')),unit)
    if target is not None and target<0:raise ValueError('Плановое количество не может быть отрицательным.')
    vals=(plan,goal,text(f.get('title'),'Мероприятие',500),text(f.get('owner'),'Ответственный',250),day(f.get('deadline')),text(f.get('metric'),'Ожидаемый результат',500),unit,target,str(f.get('resources',''))[:1000]);return c.execute('INSERT INTO p_actions(plan,goal,title,owner,deadline,metric,unit,target,resources) VALUES(?,?,?,?,?,?,?,?,?)',vals).lastrowid
def activate_plan(c,scope,id,basis):
    p=scoped(c,'p_plans',id,scope,True)
    if p['status']!='draft' or not one(c,'SELECT id FROM p_actions WHERE plan=?',(id,)):raise ValueError('Добавьте мероприятия в проект плана.')
    c.execute('UPDATE p_plans SET status="active",basis=? WHERE id=?',(text(basis,'Основание'),id));audit(c,scope,'plan',id,{'status':'active'})
def update_action(c,scope,id,f,file_id=None):
    a=one(c,'SELECT * FROM p_actions WHERE id=?',(id,))
    if not a:raise ValueError('Мероприятие не найдено.')
    p=scoped(c,'p_plans',a['plan'],scope,True)
    if p['status']!='active':raise ValueError('Сначала зарегистрируйте план.')
    state=f.get('state');v=rangecheck(num(f.get('actual')),a['unit'])
    if state not in ('progress','done','issue'):raise ValueError('Выберите состояние.')
    if v is not None and v<0:raise ValueError('Количество не может быть отрицательным.')
    if state=='done' and a['target'] is not None and v is None:raise ValueError('Укажите полученный количественный результат.')
    if file_id:scoped(c,'p_files',file_id,scope)
    c.execute('INSERT INTO p_updates(action,period,state,actual,note,file_id) VALUES(?,?,?,?,?,?)',(id,day(f.get('period')),state,v,text(f.get('note'),'Комментарий'),file_id));return a['plan']
def actions(c,plan):
    result=rows(c,'SELECT a.*,g.name goal_name FROM p_actions a LEFT JOIN p_goals g ON g.id=a.goal WHERE a.plan=? ORDER BY a.deadline,a.id',(plan,))
    for a in result:
        a['last']=one(c,'SELECT * FROM p_updates WHERE action=? ORDER BY period DESC,id DESC LIMIT 1',(a['id'],));state=a['last']['state'] if a['last'] else 'pending';a['state']=state;a['overdue']=state!='done' and a['deadline']<date.today().isoformat();a['label']='Завершено' if state=='done' else 'Просрочено' if a['overdue'] else {'progress':'В работе','issue':'Есть трудности','pending':'Не начато'}[state]
    return result
def plan_summary(c,id):
    a=actions(c,id);return {'total':len(a),'done':sum(x['state']=='done' for x in a),'late':sum(x['overdue'] for x in a),'issues':sum(x['state']=='issue' for x in a),'short':sum(x['state']=='done' and x['target'] is not None and x['last']['actual'] is not None and x['last']['actual']<x['target'] for x in a)}
def file_save(c,scope,filename,data,title,category,public=False):
    filename=Path(filename).name; ext=Path(filename).suffix.lower()
    if len(data)>20*1024*1024 or not data:raise ValueError('Допустимый размер файла: от 1 байта до 20 МБ.')
    if ext not in ('.pdf','.docx','.xlsx','.csv','.txt'):raise ValueError('Поддерживаются PDF, Word DOCX, Excel XLSX, CSV и TXT.')
    if ext in ('.docx','.xlsx'):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if any('vbaproject' in n.lower() or '/embeddings/' in n.lower() or '/activex/' in n.lower() for n in z.namelist()):raise ValueError('Макросы и встроенные объекты не поддерживаются.')
            if sum(x.file_size for x in z.infolist())>80*1024*1024:raise ValueError('Слишком большой распакованный файл.')
            if ('word/document.xml' if ext=='.docx' else 'xl/workbook.xml') not in z.namelist():raise ValueError('Формат файла не соответствует расширению.')
    if ext=='.pdf' and not data.startswith(b'%PDF-'):raise ValueError('Неверный PDF.')
    sha=hashlib.sha256(data).hexdigest();old=one(c,'SELECT id FROM p_files WHERE territory=? AND sha=?',(scope,sha))
    if old:return old['id']
    id=c.execute('INSERT INTO p_files(territory,title,category,filename,sha,bytes,public) VALUES(?,?,?,?,?,?,?)',(scope,text(title or filename,'Название',250),text(category,'Категория',100),filename,sha,data,int(public))).lastrowid
    parts=[]
    if ext in ('.pdf','.docx','.txt'):parts=extract(data,filename)
    else:
        for loc,r in tabular(data,filename):parts.append((loc,' | '.join(str(x or '') for x in r)))
    for loc,t in parts[:5000]:
        for i in range(0,min(len(t),60000),1200):
            chunk=t[i:i+1400].strip()
            if chunk:c.execute('INSERT INTO p_fragments(file_id,locator,text) VALUES(?,?,?)',(id,loc,chunk))
    return id
def tabular(data,filename):
    ext=Path(filename).suffix.lower();out=[]
    if ext=='.xlsx':
        from openpyxl import load_workbook
        w=load_workbook(io.BytesIO(data),read_only=True,data_only=True)
        for s in w:
            for n,r in enumerate(s.values,1):
                if n>5000 or len(out)>=10000:raise ValueError('Таблица слишком большая для прототипа.')
                if any(x is not None for x in r):out.append((f'{s.title}, строка {n}',list(r)))
        w.close()
    elif ext=='.csv':out=[(f'Строка {n}',r) for n,r in enumerate(csv.reader(io.StringIO(data.decode('utf-8-sig'))),1) if any(r)]
    elif ext=='.docx':
        from docx import Document
        d=Document(io.BytesIO(data));out=[(f'Таблица {i}, строка {j}',[x.text for x in r.cells]) for i,t in enumerate(d.tables,1) for j,r in enumerate(t.rows,1)]
    else:raise ValueError('Для табличного импорта используйте XLSX, CSV или таблицу DOCX.')
    return out
HEADERS={'stats':['Показатель','Год','Значение','Источник'], 'plan':['Мероприятие','Ответственный','Срок','Ожидаемый результат','Единица','План']}
def parse_import(c,id,scope,kind):
    f=scoped(c,'p_files',id,scope);data=tabular(f['bytes'],f['filename']);expected=HEADERS[kind];header=None;out=[]
    for loc,r in data:
        h=[str(x or '').strip() for x in r]
        if set(expected)<=set(h):header=h;continue
        if not header:continue
        if len(r)<len(header):r=r+[None]*(len(header)-len(r))
        d=dict(zip(header,r));d['_loc']=loc
        if kind=='stats':
            name=str(d['Показатель']).strip();ind=one(c,'SELECT * FROM indicators WHERE id=? OR name=?',(name,name))
            if not ind:raise ValueError(f'{loc}: показатель не найден. Используйте название из шаблона.')
            d={'indicator':ind['id'],'name':ind['name'],'year':year(d['Год']),'value':rangecheck(num(d['Значение'],True),ind['unit']),'source':text(d['Источник'],'Источник'),'_loc':loc}
        else:
            d={'title':text(d['Мероприятие'],'Мероприятие',500),'owner':text(d['Ответственный'],'Ответственный',250),'deadline':day(str(d['Срок']).split(' ')[0]),'metric':text(d['Ожидаемый результат'],'Ожидаемый результат',500),'unit':text(d['Единица'],'Единица',40),'target':num(d['План']),'_loc':loc}
        out.append(d)
    if len(out)>100 and kind=='plan':raise ValueError('Импорт плана ограничен 100 строками. Разделите таблицу на части.')
    if not out:raise ValueError('Не найдена таблица с ожидаемыми заголовками. Используйте шаблон или внесите сведения вручную; оригинал сохранён.')
    return out
def apply_import(c,scope,id,f):
    i=scoped(c,'p_imports',id,scope,True)
    if i['applied']:raise ValueError('Этот импорт уже подтверждён.')
    data=json.loads(i['payload']);result=None
    if i['kind']=='stats':
        for r in data:
            prev=one(c,'SELECT value FROM p_stats WHERE territory=? AND indicator=? AND year=? AND source=?',(i['territory'],r['indicator'],r['year'],r['source']))
            if prev and prev['value']!=r['value']:raise ValueError('Конфликт значений одного источника. Уточните редакцию источника.')
            c.execute('INSERT OR IGNORE INTO p_stats(territory,indicator,year,value,source,file_id) VALUES(?,?,?,?,?,?)',(i['territory'],r['indicator'],r['year'],r['value'],r['source'],i['file_id']))
    else:
        result=create_plan(c,scope,{'territory':i['territory'],'title':f.get('title'),'year':f.get('year')},i['file_id'])
        for irow,r in enumerate(data):
            if f.get('edited'):
                r={k:f.get(f'{k}_{irow}','') for k in ('title','owner','deadline','metric','unit','target','resources','goal')}
            add_action(c,scope,result,r)
    c.execute('UPDATE p_imports SET applied=1 WHERE id=?',(id,));return result
