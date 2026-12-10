"""One portal shell: the atlas and the cabinet share header, navigation and footer."""
import re

from starlette.testclient import TestClient

from test_security import PW, login, post, secured  # noqa: F401  (pytest fixture)


def current_links(html):
    """Current space (aria-current="true") and current section (aria-current="page")."""
    return re.findall(r'<a [^>]*aria-current="(?:true|page)"[^>]*>([^<]+)</a>', html)


def test_login_lands_on_atlas(secured):
    app, _ = secured
    client = TestClient(app)
    token = re.search(r'name="csrf" value="([^"]+)"', client.get('/login').text)[1]
    r = client.post('/login', data={'csrf': token, 'username': 'abay', 'password': PW}, follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/atlas'


def test_atlas_and_cabinet_share_the_header(secured):
    app, _ = secured
    abay = login(app, 'abay')
    atlas, cabinet = abay.get('/atlas').text, abay.get('/goals').text
    for html in (atlas, cabinet):
        assert 'class="site-header"' in html and 'class="site-footer"' in html
        assert all(f'href="{url}"' in html for url in ('/atlas', '/', '/assistant'))
        assert '<strong>Абай</strong>' in html and 'action="/do/logout"' in html
        assert '/static/design.css' in html
    assert 'Рабочий кабинет ↗' not in atlas


def test_navigation_marks_the_current_space_and_section(secured):
    app, _ = secured
    national = login(app, 'national')
    assert current_links(national.get('/atlas').text) == ['Аналитика']
    assert current_links(national.get('/goals').text) == ['Рабочий кабинет', 'Цели и KPI']
    assert current_links(national.get('/indicator/monthly_gap').text) == ['Рабочий кабинет', 'Мониторинг']
    assert current_links(national.get('/assistant').text) == ['Помощник']


def test_cabinet_and_atlas_link_to_each_other(secured):
    app, _ = secured
    national = login(app, 'national')
    assert 'href="/atlas?region=%D0%90%D0%B1%D0%B0%D0%B9#regions"' in national.get('/region/Абай').text
    assert 'href="/atlas#regions"' in national.get('/regions').text
    assert 'href="/atlas?indicator=monthly_gap#themes"' in national.get('/indicator/monthly_gap').text
    assert 'href="/atlas#library"' in national.get('/documents').text
    home = national.get('/').text
    assert 'href="/atlas#regions"' in home and 'href="/atlas#world"' in home
    abay = login(app, 'abay').get('/').text
    assert 'href="/atlas?region=%D0%90%D0%B1%D0%B0%D0%B9#regions"' in abay
    atlas_js = TestClient(app).get('/static/atlas.js').text
    assert '/region/${encodeURIComponent(cabinetName(state.region))}' in atlas_js
    assert '/indicator/${encodeURIComponent(i.id)}' in atlas_js


def crawl(client, start='/', limit=150):
    """Visit every internal GET link reachable from start; return pages that failed."""
    seen, queue, failed = set(), [start], []
    while queue and len(seen) < limit:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        r = client.get(url)
        if r.status_code != 200 or 'class="site-header"' not in r.text:
            failed.append((url, r.status_code))
            continue
        for href in re.findall(r'href="(/[^"#]*)', r.text):
            href = href.replace('&amp;', '&')
            if not href.startswith(('/static', '/download', '/intelligence/original', '/atlas')) and href not in seen:
                queue.append(href)
    return seen, failed


def test_every_cabinet_page_opens_in_the_shared_shell(secured):
    import demo_scenario
    from models import db

    app, path = secured
    with db(path) as c:
        demo_scenario.seed(c)
    for user in ('national', 'abay'):
        seen, failed = crawl(login(app, user))
        assert len(seen) > 15 and failed == [], failed


def test_flash_message_is_a_closable_toast(secured):
    app, _ = secured
    national = login(app, 'national')
    r = post(national, 'plan-create', {'title': 'Учебный план', 'year': 2027})
    page = national.get(r.headers['location']).text
    assert 'data-toast' in page and 'data-toast-close' in page and 'Изменения сохранены.' in page
