from test_security import secured, login, post
from app import create_app
from starlette.testclient import TestClient

def test_session_survives_restart(secured, monkeypatch):
    app,path=secured
    monkeypatch.delenv('PORTAL_SESSION_KEY',raising=False)
    app=create_app(path)
    client=login(app,'national')
    old=client.cookies.get('commission_v51')
    other=TestClient(create_app(path));other.cookies.set('commission_v51',old)
    assert other.get('/assistant',follow_redirects=False).status_code==200
    assert post(other,'plan-create',{'title':'Synthetic','year':2027}).status_code==303
    assert path.with_name(path.name+'.session.key').stat().st_mode & 0o777 == 0o600

def test_codespaces_cookie_flags(secured,monkeypatch):
    _,path=secured;monkeypatch.setenv('CODESPACES','true')
    client=TestClient(create_app(path),base_url='https://test.app.github.dev')
    r=client.get('/login');cookie=r.headers['set-cookie'].lower()
    assert 'secure' in cookie and 'httponly' in cookie and 'samesite=lax' in cookie
    import re
    token=re.search('name="csrf" value="([^\"]+)"',r.text)[1]
    from test_security import PW
    assert client.post('/login',data={'username':'national','password':PW,'csrf':token},follow_redirects=False).status_code==303
    assert client.get('/assistant',follow_redirects=False).status_code==200
    assert client.post('/do/chat',data={'csrf':'wrong','question':'test'},follow_redirects=False).status_code==403

def test_old_anonymous_responses_cannot_overwrite_login(secured):
    from app import StableSessionMiddleware as S
    from test_security import PW
    import re
    app,path=secured;c=TestClient(app);fresh=c.get('/login')
    token=re.search('name="csrf" value="([^\"]+)"',fresh.text)[1]
    assert not c.get('/static/portal.css').headers.get('set-cookie')
    assert c.post('/login',data={'username':'national','password':PW,'csrf':token},follow_redirects=False).status_code==303
    identity=c.cookies.get(S.AUTH)
    stale=TestClient(app).get('/login')
    assert S.AUTH+'=' not in stale.headers.get('set-cookie','')
    c.cookies.set(S.LOGIN,stale.cookies.get(S.LOGIN),domain='testserver.local',path='/')
    assert c.get('/').status_code==200
    assert c.cookies.get(S.AUTH)==identity
    assert c.get('/login',follow_redirects=False).headers['location']=='/'
    assert post(c,'plan-create',{'title':'Synthetic','year':2027}).status_code==303
    assert c.get('/plans').status_code==200
    assert c.cookies.get(S.AUTH)==identity

def test_login_missing_cookie_and_wrong_csrf_fail_closed(secured):
    from test_security import PW
    from app import StableSessionMiddleware as S
    import re
    app,path=secured;c=TestClient(app)
    d={'username':'national','password':PW,'csrf':'bad'}
    r=c.post('/login',data=d,follow_redirects=False)
    assert r.status_code==400 and 'cookie' in r.text and not c.cookies.get(S.AUTH)
    assert c.post('/login',data=d,follow_redirects=False).status_code==400
    d['csrf']=re.search('name="csrf" value="([^\"]+)"',r.text)[1]
    assert c.post('/login',data=d,follow_redirects=False).status_code==303
    assert c.get('/').status_code==200
