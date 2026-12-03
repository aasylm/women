"""One portal: AI studies and official BNS data are visible in the cabinet with server-side rights."""
import re
from pathlib import Path

from intelligence import sources, store
from test_security import login, secured  # noqa: F401  (pytest fixture)

FIXTURES = Path(__file__).parent / 'fixtures' / 'bns'


def csrf(client, page='/assistant'):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(page).text)[1]


def start(client, question, back=None):
    data = {'csrf': csrf(client), 'kind': 'research', 'question': question, 'consent': '1'}
    if back:
        data['back'] = back
    return client.post('/intelligence/start', data=data, follow_redirects=False)


def study_id(response):
    return response.headers['location'].split('study=')[1].split('#')[0]


def test_national_sees_regional_studies_but_regions_stay_private(secured):
    app, _ = secured
    abay, akmola, national = login(app, 'abay'), login(app, 'akmola'), login(app, 'national')
    jid = study_id(start(abay, 'Положение женщин на рынке труда области Абай'))
    nat_jid = study_id(start(national, 'Разрыв в оплате труда по стране'))
    assert national.get('/api/intelligence/jobs/' + jid).status_code == 200
    assert any(j['id'] == jid and j['owner'] == 'abay' for j in national.get('/api/intelligence/jobs').json())
    assert akmola.get('/api/intelligence/jobs/' + jid).status_code == 403
    assert abay.get('/api/intelligence/jobs/' + nat_jid).status_code == 403
    assert all(j['owner'] == 'abay' for j in abay.get('/api/intelligence/jobs').json())


def test_only_author_cancels_national_approves(secured):
    app, path = secured
    abay, national = login(app, 'abay'), login(app, 'national')
    jid = study_id(start(abay, 'Безработица женщин в области Абай'))
    token = csrf(national, '/atlas')
    r = national.post(f'/intelligence/jobs/{jid}/action', data={'csrf': token, 'action': 'cancel'}, follow_redirects=False)
    assert r.status_code == 403
    intel = store.location(path)
    with store.connect(intel) as c:
        c.execute("UPDATE jobs SET state='ready' WHERE id=?", (jid,))
    r = national.post(f'/intelligence/jobs/{jid}/action', data={'csrf': token, 'action': 'approve'}, follow_redirects=False)
    assert r.status_code == 303
    assert store.job(intel, 'abay', jid)['state'] == 'approved'


def test_assistant_lists_studies_and_starts_research(secured):
    app, _ = secured
    abay = login(app, 'abay')
    r = start(abay, 'Почему в области Абай разрыв в оплате труда ниже?', back='assistant')
    assert r.status_code == 303 and r.headers['location'] == '/assistant'
    page = abay.get('/assistant').text
    assert 'Исследования ИИ' in page and 'Почему в области Абай разрыв' in page
    assert 'Вопрос передан ИИ-исследователю' in page
    assert 'Передать исследователю' in page


def test_research_from_assistant_needs_consent(secured):
    app, _ = secured
    abay = login(app, 'abay')
    r = abay.post('/intelligence/start', data={'csrf': csrf(abay), 'kind': 'research', 'question': 'Вопрос', 'back': 'assistant'},
                  follow_redirects=False)
    assert r.status_code == 400


def test_analytics_shows_official_bns_for_country_and_region(secured):
    app, path = secured
    intel = store.location(path)
    for key in ('gap', 'unemployment'):
        sources.ingest_bns(intel, key, (FIXTURES / f'{key}.xlsx').read_bytes(), sources.BNS[key][1])
    national_page = login(app, 'national').get('/analytics').text
    assert 'Официальная статистика БНС' in national_page and '28.2' in national_page
    regional_page = login(app, 'abay').get('/analytics').text
    assert '<th>Абай</th>' in regional_page
    assert 'Безработица женщин' in regional_page or 'безработицы женщин' in regional_page


def test_analytics_explains_missing_bns(secured):
    app, _ = secured
    assert 'Обновить официальные источники' in login(app, 'national').get('/analytics').text
    assert 'выполняет Национальная комиссия' in login(app, 'abay').get('/analytics').text
