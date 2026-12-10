"""Guest view: open the portal by link without a password, read-only.

Enabled only by PORTAL_GUEST_VIEW=1. A guest sees every page of the national
cabinet and the atlas, but any form submission (all changes go through form())
is refused, and the normal login still works for the team.
"""
import re
import pytest
from starlette.testclient import TestClient
from app import create_app
from models import db, one
from services import portal as p, security as sec

PW = 'synthetic-password-2026'
CSRF = re.compile('name="csrf" value="([^"]+)"')


def make_app(tmp_path, monkeypatch, guest):
    for name in ('CODESPACES', 'PORTAL_HTTPS_ONLY', 'PROTECTED_AI_ENABLED', 'GROQ_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    if guest:
        monkeypatch.setenv('PORTAL_GUEST_VIEW', '1')
    else:
        monkeypatch.delenv('PORTAL_GUEST_VIEW', raising=False)
    path = tmp_path / 'guest.db'
    app = create_app(path)
    with db(path) as c:
        sec.add_user(c, 'national', p.NATIONAL, PW)
    return app, path


def count(path, table):
    with db(path) as c:
        return one(c, f'SELECT COUNT(*) AS n FROM {table}')['n']


def test_guest_view_is_off_by_default(tmp_path, monkeypatch):
    app, _ = make_app(tmp_path, monkeypatch, guest=False)
    c = TestClient(app)
    for url in ('/', '/atlas', '/goals'):
        r = c.get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers['location'] == '/login'


def test_guest_opens_pages_without_password(tmp_path, monkeypatch):
    app, _ = make_app(tmp_path, monkeypatch, guest=True)
    c = TestClient(app)
    for url in ('/atlas', '/', '/goals', '/plans', '/analytics', '/regions', '/documents'):
        r = c.get(url, follow_redirects=False)
        assert r.status_code == 200, url
    page = c.get('/atlas').text
    assert 'Просмотр без входа' in page and 'href="/login"' in page
    assert 'action="/do/logout"' not in page


def test_guest_cannot_change_anything(tmp_path, monkeypatch):
    app, path = make_app(tmp_path, monkeypatch, guest=True)
    c = TestClient(app)
    csrf = CSRF.search(c.get('/goals').text)[1]  # a page with a real form
    goals = count(path, 'p_goals')
    r = c.post('/do/kpi21-load', data={'csrf': csrf}, follow_redirects=False)
    assert r.status_code == 403 and 'Режим просмотра' in r.text
    assert count(path, 'p_goals') == goals
    r = c.post('/intelligence/start', data={'csrf': csrf, 'kind': 'research', 'question': 'тест', 'consent': '1'},
               follow_redirects=False)
    assert r.status_code == 403


def test_team_login_still_works_with_guest_view(tmp_path, monkeypatch):
    app, path = make_app(tmp_path, monkeypatch, guest=True)
    c = TestClient(app)
    form = c.get('/login')
    assert form.status_code == 200 and 'name="password"' in form.text
    r = c.post('/login', data={'csrf': CSRF.search(form.text)[1], 'username': 'national', 'password': PW},
               follow_redirects=False)
    assert r.status_code == 303
    page = c.get('/').text
    assert 'Просмотр без входа' not in page and 'action="/do/logout"' in page
    goals = count(path, 'p_goals')
    r = c.post('/do/kpi21-load', data={'csrf': CSRF.search(page)[1]}, follow_redirects=False)
    assert r.status_code == 303 and count(path, 'p_goals') > goals
