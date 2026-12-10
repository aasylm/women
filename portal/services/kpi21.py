"""Loads the KPI 2.1 project (Система_KPI_2_1_2026-11-23.xlsx, stored in the seed as 'kpi') into p_goals.

Every goal is created as a draft through portal.goal_create, so the usual validation applies and the
National Commission still has to register each goal. Bases and targets are taken only from the workbook;
where the workbook sets no number, the goal is left without one.
"""
import re
from models import rows, one
from services import portal as p
from services.demo_service import content

SOURCE = 'Система KPI 2.1 (проект, 23.11.2026)'
LAUNCH_YEAR = 2027
MINISTRIES = ('МНЭ-03', 'МП-03', 'МЗ-03', 'МП-01', 'МТСЗН-02', 'МВД-02', 'МЗ-01')
MECHANISM = ('М1', 'М2', 'М5', 'НК2')
MACRO = ('Э1', 'Э2')  # macroindicators of the Government: no regional children
CATEGORY_BY_LETTER = {'Э': 'Экономика', 'С': 'Семья', 'В': 'Управление', 'Н': 'Безопасность', 'З': 'Здоровье'}
# Regional KPI -> national goal it reports to (sheet 04, column «Связь»).
REGIONAL_PARENT = {'Р-01': 'С2', 'Р-03': 'С1', 'Р-04': 'Н1', 'Р-15': 'В2', 'Р-12': 'М2'}
COMPANIES = (('Самрук-Казына — совет директоров', 17), ('Самрук-Казына — правление', 10), ('Байтерек — органы управления (как в v1)', 16))


def _number(v):
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r'-?\d+(?:[.,]\d+)?', str(v or ''))
    return float(m[0].replace(',', '.')) if m else None


def _year(v):
    m = re.search(r'(?:19|20)\d{2}', str(v or ''))
    return int(m[0]) if m else None


def _sheet(c, name):
    s = content(c, 'kpi')[name]
    return [dict(zip(s['headers'], r['cells'])) for r in s['rows']]


def _join(*parts):
    return '. '.join(str(x).strip().rstrip('.') for x in parts if x not in (None, '', '—'))[:4000]


def _goal(**kw):
    return {'territory': p.NATIONAL, 'aggregation': 'contribution', 'year': str(LAUNCH_YEAR), **kw}


def _national(c):
    passports = {r['Код']: r for r in _sheet(c, '02_Паспорта')}
    targets = {r['Код']: r for r in _sheet(c, '19_Расчёт_целей')}
    indicators = {r['name']: r['id'] for r in rows(c, 'SELECT id,name FROM indicators')}
    out = []
    for r in _sheet(c, '01_Национальные'):
        code, rule = r['Код'], targets.get(r['Код'])
        target = _number(r['Проект 2027'])
        if rule and _number(rule['Цель 2027']) is None:
            target = None  # sheet 19 postpones the target (З1, В4)
        passport = passports.get(code, {})
        base = dict(
            indicator=indicators.get(r['Национальный KPI']), category=r['Направление'], unit=r['Ед.'],
            direction='lower' if r['Направ.'] == '↓' else 'higher',
            formula=passport.get('Расчёт') or r['Национальный KPI'] + ' (по публикации БНС)',
            source=_join(r['Основные данные'], r['Источник URL']),
            aggregation='national' if code in MACRO else 'contribution',
            rationale=_join(SOURCE, 'Ярус: ' + str(r['Ярус']), 'Цель 2030: ' + (f"{r['Проект 2030']:g}".replace('.', ',') if r['Проект 2030'] is not None else 'не установлена'),
                            'Статус целей: ' + str(r['Статус целей']), 'Ответственность: ' + str(r['Результат / ответственность']),
                            'Проверка базы: ' + str(r['Проверка базы']), 'Ограничения: ' + str(r['Особые ограничения']),
                            r['Тип индикатора по Методике МНЭ № 128'], rule and 'Ориентир: ' + _join(rule['Ориентир'], rule['Откуда ориентир'])))
        if code == 'В4':
            for organ, value in COMPANIES:
                out.append(_goal(**base, name=f'В4 · {organ}', base=value, base_year='2025', target=None))
            continue
        out.append(_goal(**base, name=f"{code} · {r['Национальный KPI']}", base=r['База (число)'],
                         base_year=_year(r['Год базы']) if r['База (число)'] is not None else None, target=target))
    for r in _sheet(c, '03_Ведомства'):
        if r['Код'] not in MINISTRIES:
            continue
        out.append(_goal(name=f"{r['Код']} · {r['Предлагаемый ведомственный KPI']}"[:250], indicator=None,
                         category=CATEGORY_BY_LETTER[r['Связь с национальным результатом'][0]], unit='%', direction='higher',
                         formula=r['Формула / подтверждение'], source=r['Источник данных'], aggregation='none', base=None, base_year=None, target=None,
                         rationale=_join(SOURCE, 'Орган: ' + r['Орган / участник'], 'Связь с национальным результатом: ' + r['Связь с национальным результатом'],
                                         'Инструмент: ' + r['Реальный инструмент воздействия'], 'База: ' + str(r['База']),
                                         'Проектная цель: ' + str(r['Проектная цель']), 'Готовность: ' + str(r['Готовность']),
                                         'Запрет на искажение: ' + str(r['Запрет на искажение']))))
    for r in _sheet(c, '05_Механизм'):
        if r['Код'] not in MECHANISM:
            continue
        out.append(_goal(name=f"{r['Код']} · {r['Контур / задача']}", indicator=None, category='Управление', unit='%', direction='higher',
                         formula=r['Формула KPI'], source=r['Подтверждение и качество'], base=None, base_year=None, target=None,
                         rationale=_join(SOURCE, 'Ответственный: ' + r['Ответственный в пределах функций'],
                                         f"Проектный норматив (гипотеза для пилота, не цель): {r['Проектный норматив']}",
                                         'Допуск: ' + r['Допуск'], 'Риск и защита: ' + r['Риск и защита'])))
    return out


def _regional(c, national_ids):
    menu = {r['Код']: r for r in _sheet(c, '04_Регионы')}
    out = []
    for r in _sheet(c, '17_Базы_регионов'):
        region = r['Регион']
        if region not in p.regions(c):
            continue
        codes = re.findall(r'Р-\d\d', r['Обязательные KPI по типу (+ Р-12 для всех)'] or '') + ['Р-12']
        for code in codes:
            k, parent = menu[code], national_ids[REGIONAL_PARENT[code]]
            out.append(_goal(territory=region, parent=str(parent['id']), name=f"{code} · {k['Показатель / KPI']}"[:250], indicator=None,
                             category=parent['category'], unit='%', direction='higher', formula=k['Формула'],
                             source='Владелец данных и действий: ' + k['Владелец данных / действия'], base=None, base_year=None, target=None,
                             rationale=_join(SOURCE, f"Тип региона: {r['Тип']}", 'Обязательный KPI по типу' if code != 'Р-12' else 'Обязателен для всех регионов',
                                             'Когда выбирать: ' + k['Когда выбирать'], 'Ограничения для оценки: ' + k['Ограничения для оценки'],
                                             'Статус: ' + k['Тип'], 'База и цель — от собственной базы региона после согласования методики',
                                             f"Справочно (2025): политические госслужащие Ж / М — {r['Политические госслужащие Ж / М']}" if code == 'Р-15' else None)))
    return out


def _exists(c, g):
    return one(c, "SELECT id FROM p_goals WHERE territory=? AND name=? AND year=? AND status!='archive'", (g['territory'], g['name'], int(g['year'])))


def _create(c, goals):
    created = skipped = 0
    for g in goals:
        if _exists(c, g):
            skipped += 1
            continue
        p.goal_create(c, p.NATIONAL, {k: v for k, v in g.items() if v is not None})
        created += 1
    return created, skipped


def load(c):
    """Create KPI 2.1 drafts that are not yet in the portal. Returns {'created': n, 'skipped': m}."""
    national = _national(c)
    created, skipped = _create(c, national)
    by_code = {g['name'].split(' · ')[0]: _exists(c, g)['id'] for g in national}
    ids = {code: one(c, 'SELECT * FROM p_goals WHERE id=?', (i,)) for code, i in by_code.items()}
    more, again = _create(c, _regional(c, ids))
    return {'created': created + more, 'skipped': skipped + again}


def status(c):
    national = _national(c)
    total = len(national)
    loaded = sum(1 for g in national if _exists(c, g))
    if loaded:
        by_code = {g['name'].split(' · ')[0]: one(c, 'SELECT * FROM p_goals WHERE id=?', (_exists(c, g)['id'],)) for g in national if _exists(c, g)}
        if all(code in by_code for code in REGIONAL_PARENT.values()):
            regional = _regional(c, by_code)
            total += len(regional)
            loaded += sum(1 for g in regional if _exists(c, g))
            return {'loaded': loaded, 'total': total}
    return {'loaded': loaded, 'total': total + 3 * len(p.regions(c))}
