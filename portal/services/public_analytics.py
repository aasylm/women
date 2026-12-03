"""Independent static demo corpus, explicitly curated at build time.
No reads of runtime plans, goals, uploads, observations, users or private threads.
The project-derived excerpts are enabled for the requested demo only; disable via env.
"""
import json, os, re
from functools import lru_cache
from config import ROOT
from services.chat_service import words, ALIASES, norm

@lru_cache(maxsize=1)
def corpus():
    return json.loads((ROOT/'data/demo/public_corpus.json').read_text(encoding='utf-8'))

def public_focus(q,history):
    # Only the caller's public conversation history. No protected messages.
    return ' '.join([x['question'][:500] for x in history[-3:]]+[q])

REGION_ALIASES={
 'Абай':('абай','абайская'), 'Акмолинская':('акмолин','акмола'), 'Актюбинская':('актюбин','актобе'),
 'Алматинская':('алматинская','алматинской','алматинскую'), 'Атырауская':('атырау',),
 'ВКО':('вко','восточно-казахстан','восточно казахстан'), 'Жамбылская':('жамбыл',),
 'Жетісу':('жетісу','жетысу'), 'ЗКО':('зко','западно-казахстан','западно казахстан'),
 'Карагандинская':('караган',), 'Костанайская':('костан',), 'Кызылординская':('кызылорд',),
 'Мангистауская':('мангиста','мангыста'), 'Павлодарская':('павлодар',),
 'СКО':('ско','северо-казахстан','северо казахстан'), 'Туркестанская':('туркестан',),
 'Ұлытау':('ұлытау','улытау'), 'г. Астана':('астана','астане','астаны'),
 'г. Алматы':('город алматы','г. алматы','г алматы','алматы'), 'г. Шымкент':('шымкент',),
}

def region_names(focus):
    return [name for name,aliases in REGION_ALIASES.items() if any(re.search(r'(?<!\w)'+re.escape(a)+(r'(?!\w)' if len(a)<=3 else ''),focus) for a in aliases)]

def regional_profile(names):
    entries=[]
    for x in corpus():
        if x['id'] not in ('PUB:regional-wages','PUB:regional-context'):continue
        text=x['text'].split('Источник:')[0]
        for name in names:
            hit=re.search(r'(?<!\w)'+re.escape(name)+r':\s*([^;]+)',text)
            if hit:entries.append(name+' · '+x['name']+': '+hit.group(1).strip().rstrip('.'))
    if not entries:return None
    return dict(id='PUB:regional-profile',name='Выбранные регионы — агрегаты проекта за 2025 год',text='\n'.join(entries)+'\nИсточник: KPI 2.1, лист 17_Базы_регионов. Данные проекта; не независимая сверка. Различайте зарплатное соотношение и разрыв. Отдельные показатели с [?] требуют проверки. Не выводите причины из одного среза.',url='')

def select(q,history=()):
    if os.getenv('PUBLIC_PROJECT_CORPUS_ENABLED','1')!='1':return []
    focus=norm(public_focus(q,history));current=norm(q); qw=words(focus); cw=words(current)
    wage=any(t in focus for t in ('зарплат','оплат','заработ','почасов','wage'))
    why=any(t in current for t in ('почему','связано','причин','фактор','объясн','влия','чем обуслов'))
    names=region_names(current) or region_names(focus)
    regional=bool(names) or any(t in focus for t in ('регион','област','территори','аким','абай','жетісу','мангиста','акмол','алматы','астан','шымкент'))
    synthetic=any(t in focus for t in ('учебн','демо','условн','вымышлен'))
    global_topic=any(t in focus for t in ('gggi','индекс','рейтинг','wef','вэф','гендерным равен','гендерного равен'))
    kpi=any(t in current for t in ('kpi','кпи','показател','цел','методик'))
    matches={i for i,aa in ALIASES.items() if any(a in focus for a in aa)}
    scored=[]
    for x in corpus():
        id=x['id'][4:];tags=x['tags'];s=0
        if id.startswith('regional-') and not regional:continue
        if id=='synthetic-plan' and not synthetic:continue
        if id.endswith('-project') and not kpi:continue
        s+=2*len(cw & words(x['name']))+len(qw & words(x['name']+' '+' '.join(tags)))
        if any(i in tags for i in matches):s+=12
        if wage and id in ('monthly_gap-actual','monthly_gap-official','kpi_8-actual','excerpt-pay','excerpt-passport8'):s+=35
        if wage and why and id=='excerpt-pay':s+=75
        if wage and why and id in ('monthly_gap-actual','kpi_8-actual'):s+=10
        if wage and ('мер' in current or 'план' in current or 'рекомендац' in current) and id in ('excerpt-measures','excerpt-IR-11','excerpt-IR-12'):s+=40
        if global_topic and id in ('gggi','indices','excerpt-gggi'):s+=45
        if regional and id=='regional-wages':s+=80 if wage else 45
        if regional and id=='regional-context' and not wage:s+=45
        if synthetic and id=='synthetic-plan':s+=100
        if kpi and id.startswith('excerpt-passport'):s+=3
        if any(t in current for t in ('международ','опыт','бенчмарк')) and id.startswith('excerpt-country'):s+=15
        if s>0:scored.append((s,x))
    # Prioritize deterministic, compact arithmetic and a diagnosis for follow-ups.
    items=[]
    if names:
        profile=regional_profile(names)
        if profile:items.append(profile)
    if wage:
        years=[int(y) for y in re.findall(r'\b20\d\d\b',current)]
        if not years:years=[int(y) for y in re.findall(r'\b20\d\d\b',focus)]
        # Fixed known series, copied explicitly from reviewed aggregate seed; never runtime DB.
        m={2020:25.0,2021:21.7,2022:25.2,2023:25.7,2024:26.5,2025:28.2};h={2021:17.4,2022:17.5,2023:19.5,2024:18.9,2025:22.4}; t={2022:24,2023:23,2024:22.7,2025:22.4}
        if not years:years=[2021,2025]
        if len(set(years))>=2:
            a,b=min(years),max(years); lines=[]
            for name,series in [('Среднемесячный разрыв (1-Т)',m),('Среднепочасовой разрыв (2-Т)',h)]:
                if a in series and b in series:lines.append(f'{name}: {a} — {series[a]}%; {b} — {series[b]}%; изменение {series[b]-series[a]:+.1f} п.п.')
            if b in t and b in m:lines.append(f'Цель среднемесячного разрыва {b}: {t[b]}%; факт {m[b]}%; отклонение {m[b]-t[b]:+.1f} п.п.')
            if lines:items.append(dict(id='PUB:calc-wages',name='Расчёт по опубликованным в проекте агрегатам',text=' '.join(lines)+' Методики 1-Т и 2-Т различны. Источник: Отчёт_диагностика_2026-11-17, § 2; KPI 2.1, строка 8. Расчёт Python; причина динамики не установлена.',url=''))
    ranked=[{k:v for k,v in x.items() if k not in ('tags','kind')} for _,x in sorted(scored,key=lambda z:-z[0])[:9]]
    return items+ranked
