def progress(actual,base,target):
    if None in (actual,base,target) or target==base: return None
    return (actual-base)/(target-base)*100

def dashboard(c):
    from models import rows
    out=[]
    for i in rows(c,'SELECT * FROM indicators ORDER BY category,name'):
        vals=rows(c,'SELECT * FROM indicator_values WHERE indicator_id=? ORDER BY year,kind,source',(i['id'],))
        actual=[v for v in vals if v['kind']=='actual' and v['value'] is not None]
        latest_year=max((v['year'] for v in actual),default=None)
        latest=[v for v in actual if v['year']==latest_year]
        base=[v for v in actual if v['year']==i['base_year']]
        targets=[v for v in vals if v['kind']!='actual' and v['value'] is not None]
        eligible=[v for v in targets if latest_year is not None and v['year']>=latest_year]
        target=min(eligible,key=lambda v:(v['year'],v['kind']!='official')) if eligible else None
        conflict=len({v['value'] for v in latest})>1
        if target and len({v['value'] for v in targets if (v['year'],v['kind'])==(target['year'],target['kind'])})>1: target=None
        i.update(values=vals,latest=latest,year=latest_year,target=target,conflict=conflict,progress=progress(latest[0]['value'],base[0]['value'],target['value']) if latest and base and len({v['value'] for v in base})==1 and target and not conflict else None)
        out.append(i)
    return out
