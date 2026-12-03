"""Parsing of real BNS workbooks (fixtures downloaded from stat.gov.kz on 03.12.2026)."""
import io
from pathlib import Path

import pytest
from openpyxl import load_workbook

from intelligence import bns, sources, store
from services.public_sources import _safe_download_url, redirect_target

FIXTURES = Path(__file__).parent / 'fixtures' / 'bns'


def raw(name: str) -> bytes:
    return (FIXTURES / f'{name}.xlsx').read_bytes()


def value(rows, indicator, territory, year):
    found = [r[3] for r in rows if r[0] == indicator and r[1] == territory and r[2] == year]
    return found[0] if found else None


def edited(name: str, sheet: str, cell: str, new_value) -> bytes:
    book = load_workbook(io.BytesIO(raw(name)))
    book[sheet][cell] = new_value
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.fixture
def ip(tmp_path):
    path = tmp_path / 'intel.sqlite'
    store.setup(path)
    return path


def test_wages_by_sex_and_recomputed_gap():
    result = bns.parse('gap', raw('gap'))
    rows = result.rows
    assert value(rows, 'bns_wage_m', 'РК', 2025) == 518259
    assert value(rows, 'bns_wage_f', 'РК', 2025) == 372232
    assert value(rows, 'bns_gap', 'РК', 2025) == pytest.approx(28.1765, abs=1e-4)
    assert value(rows, 'bns_gap', 'Мангистауская', 2025) == pytest.approx(52.4929, abs=1e-4)
    assert value(rows, 'bns_gap', 'Жетісу', 2025) == pytest.approx(7.4816, abs=1e-4)
    # Women earned more than men here; BNS printed a text note instead of a number.
    assert value(rows, 'bns_gap', 'Алматинская', 2021) < 0
    assert value(rows, 'bns_gap_published', 'Алматинская', 2021) is None
    assert any('на 3,5% >' in n for n in result.notes)
    assert any('сверен с колонкой БНС' in n for n in result.notes)


def test_regional_wages_annual_column_only():
    rows = bns.parse('regional_wages', raw('regional_wages')).rows
    assert value(rows, 'bns_wage', 'РК', 2025) == 443315
    assert value(rows, 'bns_wage', 'Жетісу', 2025) == 332203
    assert value(rows, 'bns_wage', 'РК', 2026) is None  # only partial periods for 2026


def test_workforce_with_methodology_note():
    result = bns.parse('workforce', raw('workforce'))
    assert value(result.rows, 'bns_workforce', 'РК', 2025) == pytest.approx(9769.536)
    assert value(result.rows, 'bns_workforce', 'ЗКО', 2025) == pytest.approx(357.116)
    assert any('2015' in n for n in result.notes)


def test_unemployment_by_sex_regions_only():
    result = bns.parse('unemployment', raw('unemployment'))
    rows = result.rows
    assert (value(rows, 'bns_unemployment', 'РК', 2025), value(rows, 'bns_unemployment_m', 'РК', 2025),
            value(rows, 'bns_unemployment_f', 'РК', 2025)) == (4.6, 4.2, 5.0)
    assert value(rows, 'bns_unemployment_f', 'Мангистауская', 2025) == 8.0
    assert value(rows, 'bns_unemployment', 'Шымкент', 2015) == 5.2  # row inside old South Kazakhstan
    assert value(rows, 'bns_unemployment', 'Шымкент', 2025) == 4.7  # separate city row since 2018
    assert {r[1] for r in rows} <= set(bns.REGIONS) | {bns.NATIONAL, bns.HISTORICAL_SOUTH}


@pytest.mark.parametrize('label,expected', [
    ('Костанaйская ', 'Костанайская'),           # Latin "a" inside a Cyrillic word
    ('Южно-Казахстанcкая ', bns.HISTORICAL_SOUTH),  # never mapped to Turkestan
    ('З-Казахстанская ', 'ЗКО'),
    ('Западно-Казахстанская область', 'ЗКО'),
    ('Область Абай3)', 'Абай'),
    ('Туркестанская область2)', 'Туркестанская'),
    ('г.Алматы', 'Алматы'),
    ('город Астана', 'Астана'),
    ('Алматинская область', 'Алматинская'),
    ('г.Шымкент2)', 'Шымкент'),
    ('Аtырауская', 'Атырауская'),                # Latin "t"
    ('г. Нур-Султан', 'Астана'),                  # city name in 2019-2022 releases
    ('Семей г.а.', None),
    ('Абайский район', None),
    ('Район Бәйтерек', None),
    ('г.Туркестан', None),
    ('1)Данные сформированы', None),
])
def test_territory_names(label, expected):
    assert bns.territory(label) == expected


@pytest.mark.parametrize('name,sheet,cell,bad', [
    ('gap', 'Лист1', 'AT2', 'доллар США'),        # unit changed
    ('gap', 'Лист1', 'AR5', 'ошибка'),            # text in a wage cell
    ('gap', 'Лист1', 'AR4', 'всего'),             # sub-header changed
    ('unemployment', 'Показатель', 'BV6', 140),   # percentage out of range
    ('workforce', 'Показатель', 'X2', 'человек'),  # unit changed from thousands
    ('gap', 'Лист1', 'AR5', 400000),               # men's wage no longer matches the BNS gap column
    ('gap', 'Лист1', 'A10', 'Неизвестная область'),  # a region label not recognised
])
def test_corrupted_copies_are_not_published(ip, name, sheet, cell, bad):
    url = sources.BNS[name][1]
    assert sources.ingest_bns(ip, name, raw(name), url)[0] == 'validated'
    with store.connect(ip) as c:
        before = c.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
    status, detail = sources.ingest_bns(ip, name, edited(name, sheet, cell, bad), url)
    with store.connect(ip) as c:
        after = c.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
    assert status == 'staged', detail
    assert after == before


def test_extra_column_after_last_year_is_ignored():
    # A numeric "for reference" column right of 2025 must not be stored as 2025.
    rows = bns.parse('workforce', edited('workforce', 'Показатель', 'AA4', 123.0)).rows
    assert value(rows, 'bns_workforce', 'РК', 2025) == pytest.approx(9769.536)
    assert all(r[3] != 123.0 for r in rows)


def test_repeat_ingest_is_idempotent(ip):
    url = sources.BNS['gap'][1]
    assert sources.ingest_bns(ip, 'gap', raw('gap'), url)[0] == 'validated'
    assert sources.ingest_bns(ip, 'gap', raw('gap'), url)[0] == 'validated'
    with store.connect(ip) as c:
        assert c.execute('SELECT COUNT(*) FROM releases').fetchone()[0] == 1


def test_utf8_redirect_location_is_redecoded():
    # requests exposes header bytes as latin-1; BNS sends UTF-8 Cyrillic file names.
    target = '/upload/iblock/f54/38njcj0awva932fb2bs3lr5oh5kkuq12/Рабочая сила.xlsx'
    garbled = target.encode('utf-8').decode('latin-1')

    class Response:
        headers = {'Location': 'https://stat.gov.kz:443' + garbled}

    url = redirect_target('https://stat.gov.kz/api/iblock/element/102800/file/ru/', Response())
    assert url == 'https://stat.gov.kz:443' + target
    assert _safe_download_url(url)


@pytest.mark.parametrize('url,ok', [
    ('https://stat.gov.kz/api/iblock/element/56385/file/ru/', True),
    ('https://stat.gov.kz:443/upload/iblock/856/5m676y7dc97vbawcdw8y64wb62ej0g1i/Гендерный разрыв в оплате труда.xlsx', True),
    ('https://stat.gov.kz:443/upload/iblock/77b/i2ptaikwu1utiyiobb1fsk9xzy5ag9m0/'
     'Среднемесячная заработная плата по регионам Республики Казахстан (2010-2026гг.).xlsx', True),
    ('https://stat.gov.kz/upload/iblock/f54/38njcj0awva932fb2bs3lr5oh5kkuq12/%D0%A0%D0%B0%D0%B1.xlsx', True),
    ('http://stat.gov.kz/api/iblock/element/56385/file/ru/', False),
    ('https://stat.gov.kz:8443/upload/iblock/856/abc/x.xlsx', False),
    ('https://stat.gov.kz.evil.com/upload/iblock/856/abc/x.xlsx', False),
    ('https://user@stat.gov.kz/upload/iblock/856/abc/x.xlsx', False),
    ('https://stat.gov.kz/upload/iblock/856/abc/../../x.xlsx', False),
    ('https://stat.gov.kz/upload/iblock/856/abc/x.xlsx?a=1', False),
    ('https://stat.gov.kz/upload/iblock/856/abc/x.exe', False),
])
def test_bns_download_url_check(url, ok):
    assert bool(_safe_download_url(url)) is ok
