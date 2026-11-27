from models import one,log
from datetime import date
PROBLEM=['ухудшается','без изменений','улучшается','данных недостаточно']
ACTION=['не начато','диагностика','решение подготовлено','рекомендация направлена','ответ получен','исполняется','исполнено','оценено по результату']
EVIDENCE=['сигнал','данные проверены','причина установлена','причина предполагается']
RESPONSES=['','принята','отклонена с обоснованием','требует доработки']
def create_problem(c,sid,actor):
    s=one(c,'SELECT * FROM signals WHERE id=?',(sid,));
    if not s: raise ValueError('Сигнал не найден')
    old=one(c,'SELECT id FROM problems WHERE signal_id=?',(sid,))
    if old:return old['id']
    pid=c.execute('INSERT INTO problems(signal_id,indicator_id,title,description) VALUES(?,?,?,?)',(sid,s['indicator_id'],s['description'],s['calculation'])).lastrowid
    log(c,actor,'problem',pid,None,one(c,'SELECT * FROM problems WHERE id=?',(pid,))); return pid

def update_problem(c,pid,data,actor):
    old=one(c,'SELECT * FROM problems WHERE id=?',(pid,))
    if not old: raise ValueError('Проблема не найдена')
    keys=['title','description','scale','evidence','lead','problem_status','action_status','links']
    d={k:str(data.get(k,old[k])).strip() for k in keys}
    if not d['title'] or any(len(v)>12000 for v in d.values()) or d['evidence'] not in EVIDENCE or d['problem_status'] not in PROBLEM or d['action_status'] not in ACTION: raise ValueError('Неверные поля карточки')
    c.execute('UPDATE problems SET '+','.join(k+'=?' for k in keys)+',version=version+1 WHERE id=?',(*d.values(),pid)); log(c,actor,'problem',pid,old,d)

def create_recommendation(c,pid,token,text,recipient,deadline,actor):
    if not all(isinstance(v,str) and v.strip() and len(v)<=12000 for v in [token,text,recipient,deadline]) or len(token)>100: raise ValueError('Заполните текст, адресат и срок')
    date.fromisoformat(deadline)
    prior=one(c,'SELECT * FROM commission_recommendations WHERE token=?',(token,))
    if prior:
        if prior['problem_id']!=pid: raise ValueError('Неверный токен')
        return prior['id']
    c.execute('INSERT INTO commission_recommendations(problem_id,token,text,recipient,deadline) VALUES(?,?,?,?,?) ON CONFLICT(token) DO NOTHING',(pid,token,text,recipient,deadline))
    rec=one(c,'SELECT * FROM commission_recommendations WHERE token=?',(token,)); log(c,actor,'commission_recommendation',rec['id'],None,rec); return rec['id']
def respond(c,rid,response,reason,review,actor):
    old=one(c,'SELECT * FROM commission_recommendations WHERE id=?',(rid,))
    if not old or response not in RESPONSES or (response in RESPONSES[2:] and not reason.strip()) or len(reason)>12000: raise ValueError('Нужен мотивированный ответ')
    if review: date.fromisoformat(review)
    c.execute('UPDATE commission_recommendations SET response=?,reason=?,review_date=? WHERE id=?',(response,reason,review,rid)); log(c,actor,'commission_recommendation',rid,old,one(c,'SELECT * FROM commission_recommendations WHERE id=?',(rid,))); return old['problem_id']
