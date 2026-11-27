import os,secrets,json,sqlite3
from pathlib import Path
from flask import Flask,render_template,request,redirect,url_for,session,abort,flash,jsonify,send_file
from config import ROOT,DB_PATH,MAX_UPLOAD
from models import db,init,rows,one,log
from services import validation as imp, ai_service as ai
from services.analytics_service import dashboard
from services.signals_service import refresh
from services.retrieval_service import search,add_document
from services.problem_service import *
from services.auth_service import allowed,ROLES
from services.report_service import export

def create_app(database=None):
    app=Flask(__name__); app.config.update(SECRET_KEY=os.getenv('FLASK_SECRET_KEY') or secrets.token_hex(32),MAX_CONTENT_LENGTH=MAX_UPLOAD+1024*1024,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',DATABASE=str(database or DB_PATH))
    def conn(): return db(app.config['DATABASE'])
    def role(): return session.get('role','Руководитель')
    def require(p):
        if not allowed(role(),p): abort(403)
    def load_seed(c,folder):
        for t in imp.TABLES:
            f=folder/(t+'.csv')
            if f.exists(): imp.insert(c,t,imp.parse(t,f.read_bytes(),f.name))
    with conn() as c:
        init(c)
        if not one(c,"SELECT value FROM settings WHERE key='initialized'"):
            load_seed(c,ROOT/'data'/'seed'); c.execute("INSERT INTO settings VALUES('initialized','1')"); refresh(c)
    @app.before_request
    def csrf():
        if 'csrf' not in session: session['csrf']=secrets.token_urlsafe(24)
        if request.method=='POST':
            token=request.headers.get('X-CSRF-Token') or request.form.get('csrf')
            if not token or not secrets.compare_digest(token,session['csrf']): abort(400,'CSRF')
    @app.context_processor
    def globals_(): return dict(role=role(),roles=ROLES,can=lambda p:allowed(role(),p),csrf=session.get('csrf'),demo=not bool(os.getenv('GROQ_API_KEY')))
    @app.errorhandler(ValueError)
    @app.errorhandler(sqlite3.IntegrityError)
    def invalid(e):
        if request.path.startswith('/api/'): return jsonify(error=str(e)),400
        flash(str(e),'error'); return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else url_for('home'))
    @app.post('/role')
    def switch():
        r=request.form['role'];
        if r not in ROLES: abort(400)
        session['role']=r; return redirect(url_for('home'))
    @app.get('/')
    def home():
        with conn() as c:
            items=dashboard(c); cat=request.args.get('category',''); kind=request.args.get('kind','');
            items=[i for i in items if (not cat or i['category']==cat) and (not kind or i['kind']==kind)]
            return render_template('home.html',items=items,signals=rows(c,'SELECT * FROM signals WHERE active=1 ORDER BY rule,id'),gggi=rows(c,'SELECT * FROM gggi_overall ORDER BY year'),components=rows(c,'SELECT * FROM gggi_components ORDER BY component,year'),sample=bool(one(c,"SELECT value FROM settings WHERE key='prompt_example'")),categories=rows(c,'SELECT DISTINCT category FROM indicators ORDER BY category'),cat=cat,kind=kind)
    @app.get('/problems')
    def problems():
        with conn() as c: return render_template('problems.html',problems=rows(c,'SELECT * FROM problems ORDER BY id DESC'))
    @app.post('/signals/<int:sid>/problem')
    def new_problem(sid):
        require('problem')
        with conn() as c: pid=create_problem(c,sid,role())
        return redirect(url_for('problem',pid=pid))
    @app.get('/problems/<int:pid>')
    def problem(pid):
        with conn() as c:
            p=one(c,'SELECT * FROM problems WHERE id=?',(pid,));
            if not p: abort(404)
            s=one(c,'SELECT * FROM signals WHERE id=?',(p['signal_id'],)); q=request.args.get('q',p['title']); docs=search(c,q); analyses=rows(c,'SELECT * FROM ai_analyses WHERE problem_id=? ORDER BY id DESC',(pid,));
            for a in analyses:
                payload=json.loads(a['result']); a['payload']=payload; a['stale']=ai.context(c,pid,payload.get('question',''))[1]!=a['context_hash']
            return render_template('problem.html',p=p,s=s,docs=docs,q=q,analyses=analyses,recs=rows(c,'SELECT * FROM commission_recommendations WHERE problem_id=?',(pid,)),log=rows(c,"SELECT * FROM action_log WHERE entity='problem' AND entity_id=? OR entity='commission_recommendation' AND entity_id IN (SELECT CAST(id AS TEXT) FROM commission_recommendations WHERE problem_id=?) ORDER BY id DESC",(str(pid),pid)),problem_states=PROBLEM,action_states=ACTION,evidence=EVIDENCE,responses=RESPONSES,tasks=ai.TASKS,token=secrets.token_urlsafe(24))
    @app.post('/problems/<int:pid>/edit')
    def edit(pid):
        require('problem')
        with conn() as c: update_problem(c,pid,request.form,role())
        return redirect(url_for('problem',pid=pid))
    @app.post('/problems/<int:pid>/recommendation')
    def recommend(pid):
        require('recommendation')
        with conn() as c: create_recommendation(c,pid,request.form.get('token',''),request.form.get('text',''),request.form.get('recipient',''),request.form.get('deadline',''),role())
        return redirect(url_for('problem',pid=pid))
    @app.post('/recommendations/<int:rid>/response')
    def response(rid):
        require('recommendation')
        with conn() as c: pid=respond(c,rid,request.form.get('response',''),request.form.get('reason',''),request.form.get('review_date',''),role())
        return redirect(url_for('problem',pid=pid))
    @app.get('/knowledge')
    def knowledge():
        with conn() as c: return render_template('knowledge.html',docs=rows(c,'SELECT * FROM documents ORDER BY title'),versions=rows(c,'SELECT * FROM document_versions ORDER BY id DESC'),hits=search(c,request.args.get('q','')),q=request.args.get('q',''))
    @app.get('/fragment/<int:fid>')
    def fragment(fid):
        with conn() as c:
            f=one(c,'SELECT f.*,d.title,d.url,v.revision FROM fragments f JOIN document_versions v ON f.version_id=v.id JOIN documents d ON v.document_id=d.id WHERE f.id=?',(fid,));
            if not f: abort(404)
            return render_template('fragment.html',f=f)
    @app.post('/knowledge/upload')
    def upload():
        require('documents'); f=request.files.get('file');
        if not f: raise ValueError('Выберите файл')
        content=f.read(MAX_UPLOAD+1)
        if len(content)>MAX_UPLOAD: raise ValueError('Максимум 20 МБ')
        d={k:request.form.get(k,'').strip() for k in ['id','title','type','organ','number','date','revision','url','verification','level']};
        if not request.form.get('public'): raise ValueError('Подтвердите открытый статус документа')
        with conn() as c:
            old=one(c,'SELECT * FROM documents WHERE id=?',(d['id'],))
            if not old: imp.insert(c,'documents',[d])
            vid=add_document(c,d['id'],d['revision'],Path(f.filename).name,content); log(c,role(),'document_version',vid,None,{'document':d['id'],'revision':d['revision']})
        flash('Документ добавлен'); return redirect(url_for('knowledge'))
    @app.get('/admin')
    def admin():
        require('import')
        with conn() as c: return render_template('admin.html',tables=imp.TABLES,rules=json.loads((one(c,"SELECT value FROM settings WHERE key='rules'") or {'value':'{}'})['value']))
    @app.post('/admin/preview')
    def preview():
        require('import'); f=request.files.get('file'); t=request.form.get('table','')
        if not f: raise ValueError('Выберите файл')
        content=f.read(MAX_UPLOAD+1)
        if len(content)>MAX_UPLOAD: raise ValueError('Максимум 20 МБ')
        data=imp.parse(t,content,f.filename); token=secrets.token_urlsafe(24)
        with conn() as c: c.execute('INSERT INTO settings VALUES(?,?)',('preview:'+token,json.dumps({'table':t,'rows':data},ensure_ascii=False)))
        return render_template('preview.html',table=t,data=data,token=token)
    @app.post('/admin/commit')
    def commit():
        require('import'); key='preview:'+request.form.get('token','')
        with conn() as c:
            p=one(c,'SELECT value FROM settings WHERE key=?',(key,));
            if not p: raise ValueError('Предпросмотр устарел')
            d=json.loads(p['value']);
            if one(c,"SELECT value FROM settings WHERE key='prompt_example'"): raise ValueError('Для оригинальных CSV используйте новую чистую базу (DB_PATH), не смешивайте с примером')
            imp.insert(c,d['table'],d['rows']); c.execute('DELETE FROM settings WHERE key=?',(key,)); refresh(c); log(c,role(),'import',d['table'],None,{'rows':len(d['rows'])})
        flash('Импорт завершён'); return redirect(url_for('home'))
    @app.post('/admin/sample')
    def sample():
        require('import')
        with conn() as c:
            if any(one(c,f'SELECT 1 AS present FROM {t} LIMIT 1') for t in imp.TABLES): raise ValueError('Пример можно загрузить только в пустую базу, чтобы не смешивать с проектными данными')
            load_seed(c,ROOT/'data'/'prompt_example'); c.execute("INSERT OR REPLACE INTO settings VALUES('prompt_example','1')"); refresh(c)
        return redirect(url_for('home'))
    @app.post('/admin/rules')
    def rules():
        require('rules'); tol=float(request.form['tolerance']); grace=int(request.form['grace'])
        if not 0<=tol<=1 or not 0<=grace<=60: raise ValueError('Неверные параметры правил')
        with conn() as c: c.execute("INSERT OR REPLACE INTO settings VALUES('rules',?)",(json.dumps(dict(tolerance=tol,grace=grace)),)); refresh(c)
        return redirect(url_for('home'))
    @app.get('/registry')
    def registry():
        with conn() as c: return render_template('registry.html',recs=rows(c,'SELECT * FROM recommendations ORDER BY id'))
    @app.post('/api/ai/task')
    def ai_task():
        require('ai'); data=request.get_json(silent=True) or {}; task=data.get('task'); pid=data.get('problem_id'); question=data.get('question','')
        if task not in ai.TASKS or not isinstance(pid,int) or not isinstance(question,str) or len(question)>1000: raise ValueError('Неверный запрос')
        if not ai.LOCK.acquire(blocking=False): return jsonify(error='Другая задача выполняется'),409
        try:
            with conn() as c: ctx,digest=ai.context(c,pid,question)
            result=ai.request_model(task,ctx)
            with conn() as c:
                if ai.context(c,pid,question)[1]!=digest: return jsonify(error='Входные данные изменились, ответ отброшен'),409
                aid=c.execute('INSERT INTO ai_analyses(problem_id,task,context_hash,result) VALUES(?,?,?,?)',(pid,task,digest,json.dumps({'question':question,'answer':result,'sources':ctx['fragments']+ctx['values']+ctx['recommendations']+([ctx['signal']] if ctx['signal'] else [])},ensure_ascii=False))).lastrowid
            return jsonify(id=aid,result=result)
        finally: ai.LOCK.release()
    @app.post('/analyses/<int:aid>/review')
    def review(aid):
        require('review'); decision=request.form.get('decision'); text=request.form.get('text','')
        if decision not in {'used','edited','rejected'} or len(text)>40000: raise ValueError('Неверное решение')
        with conn() as c:
            a=one(c,'SELECT * FROM ai_analyses WHERE id=?',(aid,));
            if not a: abort(404)
            if ai.context(c,a['problem_id'],json.loads(a['result'])['question'])[1]!=a['context_hash']: raise ValueError('Анализ устарел')
            c.execute('UPDATE ai_analyses SET status=?,reviewed_text=? WHERE id=?',(decision,text,aid)); log(c,role(),'ai_analysis',aid,{'status':a['status']},{'status':decision})
        return redirect(url_for('problem',pid=a['problem_id']))
    @app.post('/problems/<int:pid>/report')
    def report(pid):
        with conn() as c:
            p=one(c,'SELECT * FROM problems WHERE id=?',(pid,));
            if not p: abort(404)
            a=[x for x in rows(c,"SELECT * FROM ai_analyses WHERE problem_id=? AND status IN ('used','edited')",(pid,)) if ai.context(c,pid,json.loads(x['result'])['question'])[1]==x['context_hash']]
            text=request.form.get('edited','');
            if len(text)>40000: raise ValueError('Слишком длинный текст')
            b=export(p,one(c,'SELECT * FROM signals WHERE id=?',(p['signal_id'],)),a,rows(c,'SELECT * FROM commission_recommendations WHERE problem_id=?',(pid,)),text)
        return send_file(b,as_attachment=True,download_name='analytical_brief.docx',mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    @app.get('/about')
    def about(): return render_template('about.html')
    return app
if __name__=='__main__': create_app().run(host='0.0.0.0',port=int(os.getenv('PORT','5000')),debug=False)
