import re
import pytest
from starlette.testclient import TestClient
from app import create_app
from models import db, rows, one
from services import portal as p, kpi21


@pytest.fixture
def env(tmp_path):
    path = tmp_path / 'demo.db'
    app = create_app(path, test_mode=True)
    with TestClient(app) as c:
        yield c, path


def post(c, op, values=None):
    csrf = re.search('name="csrf" value="([^"]+)"', c.get('/').text)[1]
    return c.post('/do/' + op, data={'csrf': csrf, **(values or {})}, follow_redirects=False)


def goal(c, territory, code):
    return one(c, "SELECT * FROM p_goals WHERE territory=? AND name LIKE ?", (territory, code + ' · %'))


def test_national_core_keeps_workbook_bases_and_targets(tmp_path):
    with db(tmp_path / 'k.db') as c:
        p.setup(c)
        kpi21.load(c)
        e1 = goal(c, p.NATIONAL, 'Э1')
        assert (e1['base'], e1['base_year'], e1['target'], e1['year']) == (22.4, 2025, 22.4, 2027)
        assert e1['status'] == 'draft' and e1['indicator'] == 'kpi_8' and e1['direction'] == 'lower'
        assert e1['aggregation'] == 'national'
        b3 = goal(c, p.NATIONAL, 'В3')
        assert (b3['base_year'], b3['target'], b3['direction']) == (2026, 42.3, 'higher')
        z1 = goal(c, p.NATIONAL, 'З1')
        assert z1['base'] == 10.1 and z1['target'] is None, 'З1: цели нет до пересчёта трёхлетней базы'
        assert goal(c, p.NATIONAL, 'С2')['target'] is None
        companies = rows(c, "SELECT * FROM p_goals WHERE name LIKE 'В4 · %'")
        assert sorted(x['base'] for x in companies) == [10, 16, 17]
        for code in ('МНЭ-03', 'МП-01', 'МТСЗН-02', 'МВД-02', 'МЗ-01', 'М1', 'М2', 'М5', 'НК2'):
            assert goal(c, p.NATIONAL, code), code


def test_every_region_gets_type_kpis_and_commission_linked_to_national(tmp_path):
    with db(tmp_path / 'k.db') as c:
        p.setup(c)
        kpi21.load(c)
        for region in p.regions(c):
            mine = rows(c, 'SELECT * FROM p_goals WHERE territory=?', (region,))
            assert len(mine) == 3, region
            for g in mine:
                parent = one(c, 'SELECT * FROM p_goals WHERE id=?', (g['parent'],))
                assert parent['territory'] == p.NATIONAL and parent['category'] == g['category']
        codes = lambda t: sorted(x['name'].split(' · ')[0] for x in rows(c, 'SELECT name FROM p_goals WHERE territory=?', (t,)))
        assert codes('Мангистауская') == ['Р-01', 'Р-12', 'Р-15']
        assert codes('г. Астана') == ['Р-04', 'Р-12', 'Р-15']
        assert codes('Абай') == ['Р-03', 'Р-12', 'Р-15']
        assert goal(c, 'Абай', 'Р-15')['parent'] == goal(c, p.NATIONAL, 'В2')['id']


def test_second_load_creates_nothing(tmp_path):
    with db(tmp_path / 'k.db') as c:
        p.setup(c)
        first = kpi21.load(c)
        second = kpi21.load(c)
        assert first['created'] > 80 and second['created'] == 0
        assert second['skipped'] == first['created']
        assert kpi21.status(c) == {'loaded': first['created'], 'total': first['created']}


def test_commission_loads_from_goals_page_and_regions_cannot(env):
    c, path = env
    assert 'Загрузить как проекты целей' in c.get('/goals').text
    r = post(c, 'kpi21-load')
    assert r.status_code == 303 and r.headers['location'] == '/goals'
    page = c.get('/goals').text
    assert 'Э1 · Гендерный разрыв в средней почасовой оплате труда' in page
    assert 'Загрузить как проекты целей' not in page
    assert 'Р-15 ·' in c.get('/region/Абай').text
    regions = c.get('/regions').text
    assert 'Р-01 ·' in regions and 'Р-04 ·' in regions and 'Р-12 ·' in regions
    assert post(c, 'scope', dict(scope='Абай')).status_code == 303
    assert post(c, 'kpi21-load').status_code != 303


def test_loaded_core_goal_can_be_registered_but_one_without_target_cannot(env):
    c, path = env
    post(c, 'kpi21-load')
    with db(path) as x:
        e1, z1 = goal(x, p.NATIONAL, 'Э1')['id'], goal(x, p.NATIONAL, 'З1')['id']
    assert post(c, 'goal-activate', dict(id=e1, basis='Протокол — тест')).status_code == 303
    assert post(c, 'goal-activate', dict(id=z1, basis='Протокол — тест')).status_code != 303
    with db(path) as x:
        assert one(x, 'SELECT status FROM p_goals WHERE id=?', (e1,))['status'] == 'active'
