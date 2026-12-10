"""Authenticated routes wired into the existing portal middleware and CSRF checks."""
import os,json,time
from starlette.routing import Route
from starlette.responses import HTMLResponse,JSONResponse,RedirectResponse,Response
from starlette.concurrency import run_in_threadpool
from intelligence import store,sources,analytics

def build(path,env,actor,scope,national,form,shell=lambda:{}):
    async def atlas(r):
        import secrets
        # Same header as the cabinet: workspace, user and logout come from the shared partial;
        # shell() adds the test-mode workspace switcher (test_mode, regions).
        return HTMLResponse(env.get_template('atlas.html').render(csrf=r.session.setdefault('csrf',secrets.token_urlsafe(24)),username=actor(r),scope=scope(r),national=national,page='atlas',connected=bool(os.getenv('GROQ_API_KEY')) and os.getenv('PUBLIC_AI_ENABLED','1')=='1',**shell()))
    def snapshot_data():
        with store.connect(path) as c:
            obs=[dict(x) for x in c.execute("SELECT o.*,r.url,r.acquired FROM observations o JOIN releases r ON r.id=o.release_id WHERE r.id IN (SELECT MAX(id) FROM releases WHERE status='validated' GROUP BY dataset) ORDER BY o.year,o.territory")]
            status=[dict(x) for x in c.execute('SELECT * FROM source_state ORDER BY key')]
            docs=[dict(x) for x in c.execute('SELECT id,url,title,acquired FROM documents WHERE id IN (SELECT MAX(id) FROM documents GROUP BY url) ORDER BY acquired DESC LIMIT 250')]
            releases=[dict(x) for x in c.execute('SELECT id,dataset,url,acquired,status,detail FROM releases ORDER BY id DESC LIMIT 100')]
        # Current data snapshots never silently overwrite historical project data.
        d=store.data();d['corpus']=[] if os.getenv('PUBLIC_PROJECT_CORPUS_ENABLED','1')!='1' else [x for x in d['corpus'] if 'synthetic' not in x['id'] and x.get('kind')!='synthetic'];return dict(project=d,observations=obs,sources=status,documents=docs,releases=releases,catalogs=sources.CATALOGS,signals=analytics.signals(obs),available=bool(os.getenv('GROQ_API_KEY')) and os.getenv('PUBLIC_AI_ENABLED','1')=='1')
    async def data(r):return JSONResponse(await run_in_threadpool(snapshot_data))
    async def list_jobs(r):return JSONResponse(await run_in_threadpool(store.jobs,path,actor(r),scope(r)==national))
    async def detail(r):return JSONResponse(await run_in_threadpool(store.job,path,actor(r),r.path_params['id'],scope(r)==national))
    async def create(r):
        f=await form(r);kind=str(f.get('kind','research'));q=str(f.get('question',''))
        if kind=='sync':
            if scope(r)!=national:raise PermissionError('Обновление источников доступно Нацкомиссии.')
            q='Обновление официальных источников'
        elif kind=='research':
            if os.getenv('PUBLIC_FREE_TEXT_ENABLED','1')!='1' or os.getenv('PUBLIC_AI_ENABLED','1')!='1':raise PermissionError('Открытый исследовательский режим отключён.')
            if f.get('consent')!='1':raise ValueError('Подтвердите, что вопрос не содержит закрытой информации.')
        else:raise ValueError('Неизвестный вид задачи.')
        jid=await run_in_threadpool(store.enqueue,path,actor(r),kind,q)
        if f.get('back')=='assistant':
            # Started from the cabinet assistant: stay there; the study list shows its progress.
            r.session['message']='Вопрос передан ИИ-исследователю. Ход и результат — в блоке «Исследования ИИ».'
            return RedirectResponse('/assistant',303)
        return RedirectResponse('/atlas?study='+jid+'#research',303)
    async def change(r):
        f=await form(r);await run_in_threadpool(store.action,path,actor(r),r.path_params['id'],str(f.get('action')),scope(r)==national);return RedirectResponse('/atlas?study='+r.path_params['id']+'#research',303)
    async def document(r):
        id=r.path_params['id']
        with store.connect(path) as c:
            d=c.execute('SELECT id,title,url,acquired FROM documents WHERE id=?',(id,)).fetchone()
            if not d:raise ValueError('Документ не найден.')
            fs=[dict(x) for x in c.execute('SELECT id,locator,body FROM fragments WHERE document_id=? ORDER BY id LIMIT 150',(id,))]
        return JSONResponse({'document':dict(d),'fragments':fs})
    async def original(r):
        kind=r.path_params['kind'];ident=r.path_params['id']
        table={'document':'documents','release':'releases'}.get(kind)
        if table is None:raise ValueError('Файл не найден.')
        with store.connect(path) as c:
            row=c.execute(f'SELECT raw FROM {table} WHERE id=?',(ident,)).fetchone()
            if not row:raise ValueError('Файл не найден.')
            raw=bytes(row['raw'])
        ext='pdf' if raw.startswith(b'%PDF') else 'xlsx' if raw.startswith(b'PK') and kind=='release' else 'txt'
        return Response(raw,media_type='application/octet-stream',headers={'Content-Disposition':f'attachment; filename="public-{kind}-{ident}.{ext}"'})
    return [Route('/intelligence/original/{kind}/{id:int}',original),Route('/atlas',atlas),Route('/api/intelligence/data',data),Route('/api/intelligence/jobs',list_jobs),Route('/api/intelligence/jobs/{id}',detail),Route('/api/intelligence/documents/{id:int}',document),Route('/intelligence/start',create,methods=['POST']),Route('/intelligence/jobs/{id}/action',change,methods=['POST'])]
