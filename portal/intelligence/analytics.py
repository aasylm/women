"""Reproducible numerical primitives; no language model arithmetic."""
import math, statistics

def gap(female,male):
    if female is None or male is None or not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in (female,male)) or female<0 or male<=0:return None
    return {'ratio':100*female/male,'gap':100*(1-female/male)}
def pearson(pairs):
    p=[(a,b) for a,b in pairs if a is not None and b is not None and math.isfinite(a) and math.isfinite(b)]
    if len(p)<5 or len(set(a for a,b in p))<2 or len(set(b for a,b in p))<2:return {'n':len(p),'r':None,'limitation':'Недостаточная вариация или количество наблюдений.'}
    return {'n':len(p),'r':statistics.correlation(*zip(*p)),'limitation':'Описательная связь; не доказательство причинности. Не переносить на отдельных людей.'}
def signals(obs):
    """Only comparable series in a single latest release; rules are project defaults, not official thresholds."""
    series={}
    for o in obs:series.setdefault((o['release_id'],o['indicator'],o['territory'],o['unit']),[]).append(o)
    out=[]
    for (rel,ind,territory,unit),rows in series.items():
        if ind not in ('bns_gap','bns_unemployment') or len(rows)<2:continue
        a,b=sorted(rows,key=lambda x:x['year'])[-2:]
        if b['year']-a['year']!=1 or a['value'] is None or b['value'] is None:continue
        delta=b['value']-a['value']
        if delta>=2:out.append({'indicator':ind,'territory':territory,'year':b['year'],'delta':round(delta,2),'ids':[a['id'],b['id']],'url':b['url'],'detail':'Изменение на 2 п.п. или более: технический порог для внимания, не оценка эффективности политики.'})
    return sorted(out,key=lambda x:x['delta'],reverse=True)[:5]
