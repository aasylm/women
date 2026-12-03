from datetime import date
import json, hashlib
from models import rows,one
from services.analytics_service import dashboard
from config import TRAJECTORY_TOLERANCE,STALE_GRACE_MONTHS

def evaluate(i,tolerance=TRAJECTORY_TOLERANCE,grace=STALE_GRACE_MONTHS,today=None):
    today=today or date.today(); result=[]; d=1 if i['direction']=='higher' else -1
    groups={}
    for v in i['values']:
        if v['kind']=='actual' and v['value'] is not None: groups.setdefault(v['year'],set()).add(v['value'])
    a={y:next(iter(v)) for y,v in groups.items() if len(v)==1}; years=sorted(a)
    def add(rule,desc,calc): result.append((rule,i['id'],desc,calc))
    if not years: return result
    y=years[-1]
    if y!=max(groups): return result  # latest conflicting data cannot support a trend
    if len(years)>=3 and years[-3:]==list(range(y-2,y+1)) and d*(a[y]-a[y-1])<0 and d*(a[y-1]-a[y-2])<0:
        add('R1','Ухудшение два годовых периода подряд',f'{y-2}: {a[y-2]}; {y-1}: {a[y-1]}; {y}: {a[y]}')
    targets={}
    for v in i['values']:
        if v['kind']!='actual' and v['value'] is not None: targets.setdefault((v['kind'],v['year']),set()).add(v['value'])
    official=targets.get(('official',y),set())
    if len(official)==1 and d*(a[y]-next(iter(official)))<0:
        t=next(iter(official)); add('R2','Официальная цель не достигнута',f'{y}: факт {a[y]}; цель {t}; отклонение {a[y]-t:.10g}')
    b=i.get('base_year')
    for (k,ty),vs in targets.items():
        if len(vs)!=1 or b not in a or not b<y<=ty: continue
        t=next(iter(vs)); span=abs(t-a[b]); expected=a[b]+(t-a[b])*(y-b)/(ty-b)
        if span and d*(expected-a[y])>tolerance*span:
            add('R3',f'Отставание от траектории ({k})',f'{b}–{ty}: ожидается {expected:.10g}; факт {a[y]}; допуск {tolerance*span:.10g}')
    months=(today.year-y)*12+today.month-12
    if months>i['frequency_months']+grace: add('R5','Возможная просрочка данных',f'Последний год {y}; от конца года {months} мес.; порог {i["frequency_months"]+grace} мес.')
    return result

def refresh(c):
    s=one(c,"SELECT value FROM settings WHERE key='rules'"); cfg=json.loads(s['value']) if s else {}
    found=[]
    for i in dashboard(c): found+=evaluate(i,cfg.get('tolerance',TRAJECTORY_TOLERANCE),cfg.get('grace',STALE_GRACE_MONTHS))
    for g in rows(c,'SELECT * FROM gggi_components ORDER BY year,component'):
        if g['score'] is not None: continue
        prior=one(c,'SELECT year,national_value FROM gggi_components WHERE component=? AND year<=? AND national_value IS NOT NULL ORDER BY year DESC LIMIT 1',(g['component'],g['year']))
        if prior: found.append(('R4',None,'Пробел данных: '+g['component'],f"GGGI {g['year']}: нет значения; национальный ряд {prior['year']}: {prior['national_value']}"))
    c.execute('UPDATE signals SET active=0')
    for rule,i,desc,calc in found:
        key=hashlib.sha256(json.dumps([rule,i,desc,calc],ensure_ascii=False).encode()).hexdigest()
        c.execute('INSERT INTO signals(fingerprint,rule,indicator_id,description,calculation) VALUES(?,?,?,?,?) ON CONFLICT(fingerprint) DO UPDATE SET active=1',(key,rule,i,desc,calc))
    return found
