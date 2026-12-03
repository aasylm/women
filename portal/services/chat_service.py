"""Public demo assistant: bounded retrieval, conversation context and deterministic wage facts."""
import json, re, hashlib
from models import rows
from services.demo_service import content
from services.retrieval_service import stems
from config import ROOT

ALIASES={
 'monthly_gap':('зарплат','заработ','оплат','разрыв в доход'), 'kpi_8':('почасов','часов','оплат','зарплат'),
 'kpi_5':('бедност','прожиточ'), 'kpi_6':('детсад','дошколь','ясл'), 'kpi_7':('уход за дет','детсад','ясл'),
 'kpi_9':('рабочей сил','безработ','занятост'), 'kpi_10':('занятост','материнств'), 'kpi_11':('госслуж','политическ','власт','руководител'),
 'kpi_12':('госслуж','руководител'), 'kpi_13':('нацкомпан','директор','правлени'), 'kpi_14':('насил','побо'), 'kpi_15':('насил','убийств','фемицид'),
 'kpi_16':('материнск','смертност'), 'kpi_17':('рождаем','подрост'), 'kpi_18':('бедност',), 'life_gap':('продолжительност','опж'), 'divorce_ratio':('развод','брак'), 'abortion_rate':('аборт',)}
STOP=set('что как какой какие почему когда где за по из на для это мне надо еще теперь подробнее покажи расскажи скажи пожалуйста сколько ли в и о а'.split())

def norm(t):return t.casefold().replace('ё','е')
def words(t):return {s for s in stems(t) if len(s)>2 and s not in STOP and not s.isdigit()}
def context_for(c,question,history=()):
    seed=json.loads((ROOT/'data/demo/seed.json').read_text(encoding='utf-8'))
    def safe(row, key):return any(all(row.get(k)==v for k,v in original.items()) for original in seed[key])
    history=list(history)[-5:]
    current=norm(question); prior=norm(' '.join(x['question'] for x in history)); all_inds=[i for i in rows(c,'SELECT * FROM indicators ORDER BY id') if safe(i,'indicators')]
    def matches(q):
        return [i for i in all_inds if any(a in q for a in ALIASES.get(i['id'],())) or len(words(i['name']) & words(q))>=3]
    selected=matches(current) or matches(prior)
    focus=current if matches(current) else current+' '+prior
    ids={i['id'] for i in selected}; vals=[]
    for i in selected[:8]:
        for v in rows(c,'SELECT * FROM indicator_values WHERE indicator_id=? ORDER BY year,kind,id',(i['id'],)):
            if not safe(v,'indicator_values'):continue
            vals.append({**v,'source_id':'V:'+str(v['id']),'indicator_name':i['name'],'unit':i['unit']})
    if any(a in focus for a in ('gggi','индекс','рейтинг','вэф','wef')):
        for g in rows(c,'SELECT * FROM gggi_overall ORDER BY year'):
            if not safe(g,'gggi_overall'):continue
            vals.append({**g,'source_id':'G:'+str(g['year']),'indicator_name':'Global Gender Gap Index','verification':'Факт по материалам проекта'})
        for g in rows(c,'SELECT * FROM gggi_components ORDER BY year,component'):
            if not safe(g,'gggi_components'):continue
            vals.append({**g,'source_id':'GC:'+str(g['year'])+':'+g['component'],'indicator_name':'Компонент GGGI','verification':'Факт по материалам проекта'})
    # Regional rows are explicitly labeled; do not treat the RK ratio as a national time series.
    t=seed['kpi'].get('17_Базы_регионов',{})
    regional=[r for r in t.get('rows',[]) if r['cells'][0]!='РК' and norm(str(r['cells'][0])) in focus]
    if any(a in focus for a in ('регионам','областям','всех регион','сравни регион','по регионам')):regional=[r for r in t.get('rows',[]) if r['cells'][0]!='РК']
    for r in regional:
        vals.append({'source_id':'REG:'+str(r['row']),'source':'KPI 2.1 / региональная база','locator':'строка '+str(r['row']),'year':2025,'territory':r['cells'][0],'values':dict(zip(t['headers'],r['cells'])),'verification':'Материалы проекта'})
    # Only the original curated excerpt IDs are eligible. No uploaded user documents or workflow objects.
    allow={'demo-'+x['id']:x for x in seed['knowledge']}
    docs=rows(c,"""SELECT f.id fragment_id,'D:'||d.id||':'||f.id source_id,f.locator,f.text,d.title,d.url,d.level,v.revision,d.id docid FROM fragments f JOIN document_versions v ON f.version_id=v.id JOIN documents d ON d.id=v.document_id WHERE v.revision='2026-11' ORDER BY f.id""")
    docs=[d for d in docs if d['docid'] in allow and d['text']==allow[d['docid']]['kind']+' · '+allow[d['docid']]['text'] and d['title']==allow[d['docid']]['title'] and d['locator']==allow[d['docid']]['locator'] and d['url']==allow[d['docid']]['url']]
    qw=words(focus); preferred=set()
    if ids & {'monthly_gap','kpi_8'}:preferred.add('demo-pay')
    if any(a in focus for a in ('мер','план','решени','сократ','улучш')):preferred.update(('demo-measures','demo-plans'))
    if any(a in focus for a in ('gggi','индекс','рейтинг','вэф')):preferred.add('demo-gggi')
    if any(a in focus for a in ('рекомендац','cedaw','международ')) and 'monthly_gap' in ids:preferred.update(('demo-IR-11','demo-IR-12'))
    def rank(d):return len(qw & words(d['title']+' '+d['text']))+ (12 if d['docid'] in preferred else 0)
    docs=sorted((d for d in docs if rank(d)>0),key=rank,reverse=True)[:8]
    calculated=[]
    for iid in ('monthly_gap','kpi_8'):
        actual=[v for v in vals if v.get('indicator_id')==iid and v.get('kind')=='actual']
        by={v['year']:v for v in actual}
        if len(by)!=len(actual):continue # conflicting/duplicate observation: no derived result
        yrs=[int(y) for y in re.findall(r'\b20\d\d\b',current)]
        if not yrs and history and not matches(current):yrs=[int(y) for y in re.findall(r'\b20\d\d\b',history[-1]['question'])]
        if len(set(yrs))==1:continue
        use=sorted(by) if not yrs else [min(yrs),max(yrs)]
        if len(use)>=2 and use[0] in by and use[-1] in by:
            a,b=by[use[0]],by[use[-1]]; delta=round(b['value']-a['value'],4)
            calculated.append({'source_id':'CALC:'+iid,'indicator_id':iid,'title':b['indicator_name'],'start':a['year'],'end':b['year'],'start_value':a['value'],'end_value':b['value'],'delta_pp':delta,'direction_text':'разрыв увеличился' if delta>0 else 'разрыв уменьшился' if delta<0 else 'разрыв не изменился','source_ids':[a['source_id'],b['source_id']],'verification':'Расчёт Python по ряду проекта'})
    return {'problem':None,'signal':None,'values':vals,'recommendations':[],'fragments':docs,'question':question,'conversation':[{'question':x['question'],'summary':x.get('summary','')[:700]} for x in history],'calculated':calculated,'scope_note':'Только материалы демонстрационной базы. Национальный разрыв в оплате = 100 минус отношение зарплаты женщин к мужчинам; увеличение разрыва означает ухудшение. Региональные строки за 2025 год не заменяют национальный временной ряд. История диалога не является источником фактов.'}

def digest(ctx):return hashlib.sha256(json.dumps(ctx,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def numeric_answer(ctx):
    """For narrow national wage trend questions, use verified table arithmetic instead of LLM inference."""
    q=norm(ctx['question']); wage=any(a in q for a in ALIASES['monthly_gap'])
    if not wage or 'разрыв' not in q or not any(a in q for a in ('измен','динамик','вырос','сократ','увелич','уменьш')) or any(a in q for a in ('почему','причин','мер','решени','регион','област','район','сельск','почасов','прогноз','рекомендац','сравни','предлож','объясн','фактор','причин','меропр','влия','прогноз','справк','соотношен','отношен','доля','росси','норвег','испан','чили','армени','молдов','мексик','узбеки')) or any(v.get('territory') for v in ctx['values']):return None
    calc=next((x for x in ctx['calculated'] if x['indicator_id']=='monthly_gap'),None)
    if not calc:return None
    years={int(y) for y in re.findall(r'\b20\d\d\b',q)}
    if years and not years.issubset({v['year'] for v in ctx['values'] if v.get('indicator_id')=='monthly_gap' and v.get('kind')=='actual'}):return None
    if len(years)==1:return None
    def n(x):return f'{x:g}'.replace('.',',')
    ans={k:[] for k in ('statements','hypotheses','existing_measures','related_recommendations','options','limitations','data_needed')}
    ans['summary']=f"С {calc['start']} по {calc['end']} год {calc['direction_text']}: с {n(calc['start_value'])}% до {n(calc['end_value'])}% (изменение {n(calc['delta_pp'])} п.п.). Это среднемесячный разрыв, форма 1-Т."
    ans['statements']=[{'text':ans['summary'],'label':'Расчёт','source_ids':calc['source_ids']}]
    target=next((v for v in ctx['values'] if v.get('indicator_id')=='monthly_gap' and v['year']==calc['end'] and v['kind']=='official'),None)
    if target:
        ans['statements'].append({'text':f"Цель {calc['end']} года — {n(target['value'])}%, факт — {n(calc['end_value'])}%; отклонение факт минус цель: {n(round(calc['end_value']-target['value'],4))} п.п.",'label':'Расчёт','source_ids':[target['source_id'],calc['source_ids'][1]]})
    ans['limitations']=['Расчёт по данным проекта, не независимая сверка БНС. Причины изменения из динамики не следуют.']
    return ans
