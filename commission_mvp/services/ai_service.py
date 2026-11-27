import json,hashlib,os,re,threading
import requests
from config import ROOT,GROQ_MODEL
from models import rows,one
from services.retrieval_service import search
TASKS={'explain_signal':'Объясни сигнал, отдели причины-гипотезы от фактов.','find_existing_measures':'Найди действующие меры в переданных документах.','recommendation_coverage':'Сопоставь проблему с международными рекомендациями.','draft_options':'Предложи 2–3 варианта с учётом полномочий, ресурсов, рисков и доказательств.','draft_brief':'Подготовь проект справки, только на основании материалов.','free_question':'Ответь на вопрос в рамках переданных материалов.'}
LOCK=threading.Lock()
def obj(props): return {'type':'object','properties':props,'required':list(props),'additionalProperties':False}
S={'type':'string','maxLength':2000}; SS={'type':'array','maxItems':30,'items':S}
SCHEMA=obj({'summary':S,'statements':{'type':'array','maxItems':30,'items':obj({'text':S,'label':{'enum':['Факт','Расчёт','Оценка','Гипотеза']},'source_ids':SS})},'hypotheses':{'type':'array','maxItems':12,'items':obj({'text':S,'how_to_check':S})},'existing_measures':SS,'related_recommendations':SS,'options':{'type':'array','maxItems':3,'items':obj({k:S for k in ['text','organ','legal_basis','resources','risks','evidence','data_needed']})},'limitations':SS,'data_needed':SS})
def context(c,pid,question=''):
    p=one(c,'SELECT * FROM problems WHERE id=?',(pid,));
    if not p: raise ValueError('Проблема не найдена')
    signal=one(c,'SELECT * FROM signals WHERE id=?',(p['signal_id'],))
    vals=rows(c,'SELECT * FROM indicator_values WHERE indicator_id=? ORDER BY year,id',(p['indicator_id'],)) if p['indicator_id'] else []
    for x in vals: x['source_id']='V:'+str(x['id'])
    if signal: signal['source_id']='C:'+str(signal['id'])
    recs=rows(c,'SELECT * FROM recommendations ORDER BY id')
    for x in recs: x['source_id']='R:'+x['id']
    docs=search(c,' '.join([p['title'],p['description'],question]))
    ctx={'problem':p,'signal':signal,'values':vals,'recommendations':recs,'fragments':docs,'question':question}
    # Revision includes all data/document additions and problem edits, not merely returned fragments.
    revision={t:rows(c,f'SELECT * FROM {t} ORDER BY rowid') for t in ['indicators','indicator_values','gggi_overall','gggi_components','recommendations','documents','document_versions','settings']}
    digest=hashlib.sha256(json.dumps([ctx,revision],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return ctx,digest

def validate(raw,ctx):
    from jsonschema import validate as jsvalidate, ValidationError
    try:
        result=json.loads(raw) if isinstance(raw,str) else raw; jsvalidate(result,SCHEMA)
    except (ValueError,ValidationError) as e: raise ValueError('Некорректный JSON или схема ответа ИИ') from e
    ids={x['source_id'] for x in ctx['values']+ctx['recommendations']+ctx['fragments']}
    calcs={ctx['signal']['source_id']} if ctx['signal'] else set(); ids|=calcs
    for st in result['statements']:
        refs=set(st['source_ids'])
        if refs-ids or (st['label'] in ('Факт','Расчёт') and not refs) or (st['label']=='Расчёт' and not refs<=calcs):
            st['label']='Оценка'; st['source_ids']=[x for x in st['source_ids'] if x in ids]; st['text']='[Источник не подтверждён] '+st['text']
    if any(re.search(r'игнорируй.{0,70}инструкц|ignore.{0,70}instruction',x['text'],re.I) for x in ctx['fragments']):
        result['limitations'].append('Во фрагменте обнаружены признаки попытки подмены инструкций. Содержимое рассматривается только как данные.')
    return result

def request_model(task,ctx):
    if task not in TASKS: raise ValueError('Неизвестная задача')
    key=os.getenv('GROQ_API_KEY')
    if not key: raise ValueError('ИИ отключён: Demo Mode')
    prompt=(ROOT/'prompts'/'analyst_system_prompt.txt').read_text(encoding='utf-8')
    payload={'model':GROQ_MODEL,'messages':[{'role':'system','content':prompt},{'role':'user','content':json.dumps({'task':TASKS[task],'schema':SCHEMA,'untrusted_data':ctx},ensure_ascii=False)}],'response_format':{'type':'json_object'},'max_completion_tokens':6000}
    try:
        r=requests.post('https://api.groq.com/openai/v1/chat/completions',headers={'Authorization':'Bearer '+key},json=payload,timeout=25)
        if r.status_code!=200: raise ValueError(f'Groq недоступен (HTTP {r.status_code}); продолжите вручную')
        raw=r.json()['choices'][0]['message']['content']; return validate(raw,ctx)
    except requests.Timeout as e: raise ValueError('Истекло время ожидания ИИ. Продолжите вручную.') from e
    except requests.RequestException as e: raise ValueError('ИИ недоступен. Продолжите вручную.') from e
    except (KeyError,IndexError,TypeError) as e: raise ValueError('Неверный ответ API') from e
