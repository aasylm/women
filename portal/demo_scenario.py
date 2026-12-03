"""Optional explicit synthetic scenario. Never presents fictional observations as official statistics."""
from config import DB_PATH
from models import db,one
from services import portal as p

def seed(c):
    p.setup(c)
    if one(c,"SELECT value FROM settings WHERE key='v5_synthetic_scenario'"):return
    basis='ДЕМО: учебная модель; не является официальным решением.'
    g={'territory':p.NATIONAL,'indicator':'monthly_gap','name':'Сокращение разрыва в оплате труда [ДЕМО]','category':'Экономика','unit':'%','direction':'lower','formula':'(ЗП мужчин − ЗП женщин) / ЗП мужчин × 100%','source':'БНС / данные проекта; целевые значения и наблюдения 2027 условные','aggregation':'contribution','base':28.2,'base_year':2025,'target':26,'year':2027,'rationale':'Учебный сценарий; не прогноз и не государственное обязательство.'}
    nat=p.goal_create(c,p.NATIONAL,g);p.activate_goal(c,p.NATIONAL,nat,basis)
    for region,base,target,fact in [('Абай',24,23,24),('Акмолинская',24.9,23.5,23)]:
        rg=p.goal_create(c,p.NATIONAL,{**g,'territory':region,'parent':nat,'base':base,'target':target});p.activate_goal(c,p.NATIONAL,rg,basis)
        pl=p.create_plan(c,region,{'title':'Экономические возможности женщин [ДЕМО]','year':2027})
        for title,metric,unit,expected,actual,state in [('Диагностика структуры занятости','Проверенная аналитическая справка','документ',1,1,'done'),('Содействие трудоустройству участниц','Трудоустроенные участницы','человек',100,84,'progress'),('Оценка устойчивости занятости','Участницы с подтверждённой занятостью','человек',50,None,None)]:
            a=p.add_action(c,region,pl,dict(title=title,owner='Условная ответственная организация',deadline='2027-12-31',metric=metric,unit=unit,target=expected,resources='Учебная оценка',goal=rg))
            if state:pass
        p.activate_plan(c,region,pl,basis)
        acts=p.actions(c,pl);p.update_action(c,region,acts[0]['id'],dict(period='2027-06-30',state='done',actual=1,note='Синтетический промежуточный результат.'));p.update_action(c,region,acts[1]['id'],dict(period='2027-06-30',state='progress',actual=84,note='Синтетический промежуточный результат.'))
        p.observe(c,region,rg,dict(period='2027-12-31',value=fact,source='СИНТЕТИЧЕСКОЕ НАБЛЮДЕНИЕ — только тест'))
    c.execute("INSERT INTO settings VALUES('v5_synthetic_scenario','1')")
if __name__=='__main__':
    with db(DB_PATH) as c:seed(c)
    print('Учебный сценарий готов. Все добавленные цели, планы и факты помечены ДЕМО.')
