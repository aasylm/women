"""Tools the AI researcher may call. Code computes; the model only chooses and interprets.

Every tool result is written to the evidence ledger under a stable ID (S…, C…, D…,
P:…, W…). The model must cite these IDs; numbers it states are later checked
against the ledger text. Tool arguments come from the model and are untrusted.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
from dataclasses import dataclass, field

from intelligence import analytics, bns, sources, store
from intelligence.data import BREAKS, DataView, resolve_territory

MAX_RESULT_CHARS = 1500
MAX_SERIES_TERRITORIES = 6
MAX_YEARS = 16

LABELS = {
    'bns_gap': 'Разрыв в среднемесячной оплате труда женщин и мужчин (расчёт по БНС)',
    'bns_gap_published': 'Разрыв в оплате труда (опубликованная колонка БНС)',
    'bns_wage_f': 'Среднемесячная зарплата женщин',
    'bns_wage_m': 'Среднемесячная зарплата мужчин',
    'bns_wage': 'Среднемесячная номинальная заработная плата',
    'bns_workforce': 'Рабочая сила 15+',
    'bns_unemployment': 'Уровень безработицы',
    'bns_unemployment_f': 'Уровень безработицы женщин',
    'bns_unemployment_m': 'Уровень безработицы мужчин',
}


class ToolError(ValueError):
    """Returned to the model as a readable error; the loop continues."""


@dataclass
class Context:
    path: object
    ledger: dict
    deadline: float | None = None
    web_calls: int = 0      # restored from the checkpoint on resume
    fetches: int = 0
    max_web_calls: int = 3
    max_fetches: int = 6
    notes: set = field(default_factory=set)
    data: DataView = field(init=False)

    def __post_init__(self) -> None:
        self.data = DataView(self.path)


# ---------- formatting and ledger ----------

def fmt(value: float, unit: str = '') -> str:
    if value is None or not math.isfinite(value):
        return '—'
    if abs(value) >= 1000:
        return f'{value:,.0f}'.replace(',', ' ')
    return f'{value:.1f}' if unit in ('%', 'п.п.') else f'{value:.2f}'.rstrip('0').rstrip('.')


def calc_id(name: str, args: dict) -> str:
    digest = hashlib.sha1(json.dumps([name, args], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return 'C' + digest[:8]


def record(ctx: Context, entry_id: str, title: str, text: str, quality: str, url: str = '',
           locator: str = '', inputs: list | None = None) -> str:
    ctx.ledger[entry_id] = {'id': entry_id, 'title': title[:200], 'text': text[:2500], 'url': url,
                            'locator': locator[:300], 'quality': quality, 'inputs': inputs or []}
    return entry_id


def _indicator(ctx: Context, name) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ToolError('Укажите показатель (id из list_indicators).')
    name = name.strip()
    if name.startswith('project:') or name in ctx.data.indicators():
        return name
    raise ToolError(f'Показатель «{name[:60]}» не найден. Вызовите list_indicators.')


def _territories(names, default=('РК',)) -> list[str]:
    if isinstance(names, str) and names.strip():
        names = [names]
    names = names if isinstance(names, list) and names else list(default)
    out = []
    for n in names[:MAX_SERIES_TERRITORIES]:
        t = resolve_territory(str(n))
        if t is None:
            raise ToolError(f'Территория «{str(n)[:40]}» не распознана. Используйте названия областей или «РК».')
        out.append(t)
    return list(dict.fromkeys(out))


def _year(ctx: Context, indicator: str, year) -> int:
    if year in (None, '', 0):
        latest = ctx.data.latest_year(indicator, 'РК') or ctx.data.latest_year(indicator)
        if latest is None:
            raise ToolError('Нет данных по показателю.')
        return latest
    try:
        return int(year)
    except (TypeError, ValueError):
        raise ToolError('Год должен быть числом.')


def _break_note(ctx: Context, indicator: str, first: int, last: int) -> str:
    rule = BREAKS.get(indicator)
    if rule and first < rule[0] <= last:
        ctx.notes.add(rule[1])
        return ' Внимание: ' + rule[1] + ' Ряд до и после не сопоставим напрямую.'
    return ''


# ---------- data tools ----------

def list_indicators(ctx: Context, **_) -> str:
    lines = []
    for ind, info in sorted(ctx.data.indicators().items()):
        years = sorted(info['years'])
        lines.append(f"{ind} — {LABELS.get(ind, ind)} ({info['unit']}; {years[0]}–{years[-1]}; территорий: {len(info['territories'])})")
    for meta in ctx.data.project['indicators']:
        lines.append(f"project:{meta['id']} — {meta['name']} ({meta['unit']}; только РК; материалы проекта, не официальная статистика)")
    if not ctx.data.indicators():
        lines.insert(0, 'Официальные ряды БНС ещё не загружены: доступны только материалы проекта.')
    return '\n'.join(lines)


def get_series(ctx: Context, indicator=None, territories=None, year_from=None, year_to=None, **_) -> str:
    ind = _indicator(ctx, indicator)
    if ind.startswith('project:'):
        return _project_series(ctx, ind[8:])
    terrs = _territories(territories)
    years = [y for y in ctx.data.years(ind) if (year_from is None or y >= int(year_from)) and (year_to is None or y <= int(year_to))][-MAX_YEARS:]
    if not years:
        raise ToolError('Нет значений за указанные годы.')
    parts, inputs, locators = [], [], []
    for t in terrs:
        cells = []
        for y in years:
            o = ctx.data.get(ind, t, y)
            if o:
                cells.append(f'{y}: {fmt(o.value, o.unit)}')
                inputs.append(o.id)
                locators.append(o.locator)
        parts.append(f"{t} — " + ('; '.join(cells) if cells else 'нет данных'))
    unit = ctx.data.indicators()[ind]['unit']
    note = _break_note(ctx, ind, years[0], years[-1])
    text = f"{LABELS.get(ind, ind)}, {unit}. " + ' | '.join(parts) + '.' + note
    sid = 'S' + calc_id('series', {'i': ind, 't': terrs, 'y': years})[1:]
    url = next((o.url for o in ctx.data.observations.values() if o.indicator == ind), '')
    record(ctx, sid, LABELS.get(ind, ind) + ' — ряды БНС', text, 'structured_source', url, '; '.join(locators[:6]), inputs)
    return f'[{sid}] {text}'


def _project_series(ctx: Context, indicator_id: str) -> str:
    meta, values = ctx.data.project_series(indicator_id)
    if meta is None:
        raise ToolError('Проектный показатель не найден.')
    kinds = {'actual': 'факт', 'official': 'цель (по материалам проекта)', 'project': 'проектная цель'}
    cells = [f"{v['year']} {kinds.get(v['kind'], v['kind'])}: {fmt(v['value'], meta['unit'])}" for v in values]
    text = f"{meta['name']}, {meta['unit']}, РК. " + '; '.join(cells) + '. Материалы проекта, независимая сверка не выполнена.'
    pid = 'P:series-' + indicator_id
    record(ctx, pid, meta['name'] + ' — материалы проекта', text, 'project', '', meta.get('source', ''))
    return f'[{pid}] {text}'


def compare_regions(ctx: Context, indicator=None, year=None, **_) -> str:
    ind = _indicator(ctx, indicator)
    if ind.startswith('project:'):
        raise ToolError('Для проектных показателей региональных рядов нет.')
    y = _year(ctx, ind, year)
    regions = ctx.data.regions(ind, y)
    if len(regions) < 3:
        raise ToolError(f'Недостаточно региональных данных за {y} год.')
    unit = ctx.data.indicators()[ind]['unit']
    national = ctx.data.get(ind, 'РК', y)
    ranked = sorted(regions.items(), key=lambda kv: kv[1].value, reverse=True)
    diff_unit = 'п.п.' if unit == '%' else unit
    rows = [f"{t} {fmt(o.value, unit)}" + (f" ({'+' if o.value - national.value >= 0 else ''}{fmt(o.value - national.value, diff_unit)} к РК)" if national else '')
            for t, o in ranked]
    missing = [t for t in bns.REGIONS if t not in regions]
    median = statistics.median(o.value for o in regions.values())
    text = (f"{LABELS.get(ind, ind)}, {y}, {unit}. РК: {fmt(national.value, unit) if national else 'нет'}. "
            f"Регионов с данными: {len(regions)} из 20; медиана регионов {fmt(median, unit)}. "
            f"По убыванию: " + '; '.join(rows) + '.'
            + (f" Нет данных: {', '.join(missing)}." if missing else '')
            + ' Медиана и рейтинг описывают различия, а не их причины.')
    cid = calc_id('compare_regions', {'i': ind, 'y': y})
    record(ctx, cid, f'Сравнение регионов: {LABELS.get(ind, ind)}, {y}', text, 'calculation',
           national.url if national else '', 'сравнение по наблюдениям БНС',
           [o.id for o in regions.values()] + ([national.id] if national else []))
    return f'[{cid}] {text}'


def pay_gap(ctx: Context, territories=None, year=None, **_) -> str:
    terrs = _territories(territories)
    y = _year(ctx, 'bns_wage_f', year)
    women_rk = ctx.data.get('bns_wage_f', 'РК', y)
    parts, inputs = [], []
    for t in terrs:
        f, m = ctx.data.get('bns_wage_f', t, y), ctx.data.get('bns_wage_m', t, y)
        g = analytics.gap(f.value, m.value) if f and m else None
        if not g:
            parts.append(f'{t}: нет сопоставимых данных')
            continue
        level = (f'; зарплата женщин = {fmt(100 * f.value / women_rk.value, "%")}% от уровня женщин по РК'
                 if women_rk and women_rk.value > 0 and t != 'РК' else '')
        parts.append(f"{t}: женщины {fmt(f.value)} тенге, мужчины {fmt(m.value)} тенге, соотношение {fmt(g['ratio'], '%')}%, "
                     f"разрыв {fmt(g['gap'], '%')}%{level}")
        inputs += [f.id, m.id]
    text = (f'Оплата труда женщин и мужчин, {y} (среднемесячная, без малых предприятий). ' + ' | '.join(parts)
            + '. Разрыв = 100 × (1 − женщины / мужчины). Малый разрыв не означает высокого уровня доходов.')
    cid = calc_id('pay_gap', {'t': terrs, 'y': y})
    record(ctx, cid, f'Разрыв и уровень оплаты труда, {y}', text, 'calculation', '', 'расчёт по наблюдениям БНС', inputs)
    return f'[{cid}] {text}'


def trend(ctx: Context, indicator=None, territory=None, year_from=None, year_to=None, **_) -> str:
    ind = _indicator(ctx, indicator)
    t = _territories([territory] if territory else None)[0]
    years = [y for y in ctx.data.years(ind) if ctx.data.get(ind, t, y)
             and (year_from is None or y >= int(year_from)) and (year_to is None or y <= int(year_to))]
    if len(years) < 2:
        raise ToolError('Для динамики нужно минимум два года с данными.')
    a, b = ctx.data.get(ind, t, years[0]), ctx.data.get(ind, t, years[-1])
    unit = a.unit
    delta = b.value - a.value
    rel = f'; относительное изменение {fmt(100 * delta / a.value, "%")}%' if a.value else ''
    steps = [ctx.data.get(ind, t, y) for y in years]
    worst = max(zip(steps, steps[1:]), key=lambda p: abs(p[1].value - p[0].value))
    diff_unit = 'п.п.' if unit == '%' else unit
    text = (f"{LABELS.get(ind, ind)}, {t}, {years[0]}–{years[-1]}: {fmt(a.value, unit)} → {fmt(b.value, unit)} {unit}; "
            f"изменение {'+' if delta >= 0 else ''}{fmt(delta, diff_unit)} {diff_unit}{rel}. "
            f"Наибольшее изменение между соседними значениями ряда: {worst[0].year}→{worst[1].year} ({'+' if worst[1].value - worst[0].value >= 0 else ''}"
            f"{fmt(worst[1].value - worst[0].value, diff_unit)} {diff_unit}). Ряд: "
            + '; '.join(f'{o.year}: {fmt(o.value, unit)}' for o in steps[-MAX_YEARS:]) + '.'
            + _break_note(ctx, ind, years[0], years[-1]))
    cid = calc_id('trend', {'i': ind, 't': t, 'y': [years[0], years[-1]]})
    record(ctx, cid, f'Динамика: {LABELS.get(ind, ind)}, {t}', text, 'calculation', b.url, f'{a.locator}; {b.locator}', [o.id for o in steps])
    return f'[{cid}] {text}'


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def relate(ctx: Context, x=None, y=None, year=None, **_) -> str:
    ix, iy = _indicator(ctx, x), _indicator(ctx, y)
    if ix.startswith('project:') or iy.startswith('project:'):
        raise ToolError('Связь считается только по региональным рядам БНС.')
    yr = _year(ctx, ix, year)
    rx, ry = ctx.data.regions(ix, yr), ctx.data.regions(iy, yr)
    common = sorted(set(rx) & set(ry))
    pairs = [(rx[t].value, ry[t].value) for t in common]
    pear = analytics.pearson(pairs)
    if pear['r'] is None:
        raise ToolError(f'Недостаточно пар регионов за {yr} год (n={len(pairs)}).')
    spear = statistics.correlation(_ranks([p[0] for p in pairs]), _ranks([p[1] for p in pairs]))
    strength = 'сильная' if abs(pear['r']) >= 0.7 else 'умеренная' if abs(pear['r']) >= 0.4 else 'слабая'
    text = (f"Связь между «{LABELS.get(ix, ix)}» и «{LABELS.get(iy, iy)}» по регионам, {yr}: n={len(pairs)}, "
            f"Пирсон r={pear['r']:.2f}, Спирмен ρ={spear:.2f} ({strength}, {'прямая' if pear['r'] > 0 else 'обратная'}). "
            'Это описательная связь между регионами, не доказательство причины; при n=20 возможны случайные совпадения; '
            'нельзя переносить на отдельных людей.')
    cid = calc_id('relate', {'x': ix, 'y': iy, 'yr': yr})
    record(ctx, cid, f'Связь показателей по регионам, {yr}', text, 'calculation', '', 'корреляция по наблюдениям БНС',
           [rx[t].id for t in common] + [ry[t].id for t in common])
    return f'[{cid}] {text}'


# ---------- knowledge tools ----------

def _fts_query(text: str) -> str:
    words = [w for w in re.findall(r'[а-яёәғқңөұүһіa-z0-9]{4,}', text.casefold())][:12]
    return ' OR '.join(f'"{w[:6]}"*' for w in dict.fromkeys(words))


def search_library(ctx: Context, query=None, limit=5, **_) -> str:
    if not isinstance(query, str) or len(query.strip()) < 3:
        raise ToolError('Укажите поисковый запрос.')
    limit = max(1, min(8, int(limit or 5)))
    found = []
    match = _fts_query(query)
    if match:
        with store.connect(ctx.path) as c:
            rows = c.execute('SELECT f.id,f.locator,f.body,d.title,d.url FROM fragments_fts JOIN fragments f ON f.id=fragments_fts.rowid '
                             'JOIN documents d ON d.id=f.document_id WHERE fragments_fts MATCH ? ORDER BY bm25(fragments_fts) LIMIT ?',
                             (match, limit)).fetchall()
        for r in rows:
            fid = record(ctx, f'D{r[0]}', r[3], r[2][:2000], 'public_document', r[4], r[1])
            found.append(f'[{fid}] {r[3][:90]} · {r[1]}: {r[2][:260]}')
    words = set(re.findall(r'[а-яёәғқңөұүһіa-z0-9]{4,}', query.casefold()))
    corpus = []
    for x in ctx.data.project['corpus']:
        if x.get('kind') == 'synthetic' or 'synthetic' in x['id']:
            continue
        body = (x['name'] + ' ' + x['text']).casefold()
        score = sum(1 for w in words if w[:5] in body)
        if score:
            corpus.append((score, x))
    for _, x in sorted(corpus, key=lambda p: -p[0])[:max(1, limit // 2)]:
        pid = record(ctx, 'P:' + x['id'], x['name'], x['text'][:2000], 'project', x.get('url', ''), 'Проектный корпус')
        found.append(f'[{pid}] (материалы проекта) {x["name"][:90]}: {x["text"][:260]}')
    if not found:
        return 'Ничего не найдено в библиотеке. Можно поискать в интернете (web_search).'
    return '\n'.join(found)


def web_search(ctx: Context, query=None, **_) -> str:
    from intelligence import engine, llm

    if not isinstance(query, str) or len(query.strip()) < 5:
        raise ToolError('Укажите поисковый запрос.')
    if ctx.web_calls >= ctx.max_web_calls:
        raise ToolError('Лимит веб-поиска для этого исследования исчерпан; используйте найденное.')
    ctx.web_calls += 1
    try:
        answer = engine.ask('Найди первичные официальные публикации и данные. Дай полные HTTPS-ссылки на конкретные документы. '
                            'Не пересказывай как доказательство. Запрос: ' + query[:500],
                            web=True, max_tokens=engine.SEARCH_TOKENS, effort='low', deadline=ctx.deadline)
    except llm.TooLarge:
        raise ToolError('Результаты веб-поиска не поместились в лимит Groq; сузьте запрос.')
    urls = engine.links(answer)
    wid = 'W' + hashlib.sha1(query.encode()).hexdigest()[:8]
    record(ctx, wid, 'Кандидаты из веб-поиска: ' + query[:80], 'Найденные ссылки: ' + ', '.join(urls), 'search_candidate')
    if not urls:
        return f'[{wid}] Подходящих ссылок на разрешённых официальных сайтах не найдено.'
    return f'[{wid}] Кандидаты (это ещё не доказательства, прочитайте их через fetch_document): ' + '; '.join(urls)


def fetch_document(ctx: Context, url=None, **_) -> str:
    import time

    if not isinstance(url, str) or not sources.permitted(url):
        raise ToolError('Адрес не входит в список разрешённых официальных сайтов.')
    if ctx.fetches >= ctx.max_fetches:
        raise ToolError('Лимит получения документов для этого исследования исчерпан.')
    if ctx.deadline is not None and time.monotonic() > ctx.deadline:
        raise ToolError('Время исследования истекло.')
    ctx.fetches += 1
    try:
        doc_id, _ = sources.ingest_document(ctx.path, url)
    except Exception as e:  # network, format or size problems are reported to the model
        raise ToolError('Документ не получен: ' + str(e)[:200])
    with store.connect(ctx.path) as c:
        title = c.execute('SELECT title FROM documents WHERE id=?', (doc_id,)).fetchone()[0]
        rows = c.execute('SELECT id,locator,body FROM fragments WHERE document_id=? ORDER BY id LIMIT 3', (doc_id,)).fetchall()
        total = c.execute('SELECT COUNT(*) FROM fragments WHERE document_id=?', (doc_id,)).fetchone()[0]
    parts = []
    for r in rows:
        fid = record(ctx, f'D{r[0]}', title, r[2][:2000], 'public_document', url, r[1])
        parts.append(f'[{fid}] {r[1]}: {r[2][:350]}')
    return (f'Документ «{title[:120]}» сохранён ({total} фрагментов). Начало:\n' + '\n'.join(parts)
            + '\nДля поиска нужных мест в нём используйте search_library.')


TOOLS = {
    'list_indicators': (list_indicators, 'Какие показатели и годы есть в базе (официальные ряды БНС и материалы проекта).', {}),
    'get_series': (get_series, 'Значения показателя по годам для 1–6 территорий.', {
        'indicator': {'type': 'string', 'description': 'id показателя из list_indicators'},
        'territories': {'type': 'array', 'items': {'type': 'string'}, 'description': 'например ["РК","ЗКО"]'},
        'year_from': {'type': 'integer'}, 'year_to': {'type': 'integer'}}),
    'compare_regions': (compare_regions, 'Сравнить все 20 регионов по показателю за год: рейтинг, медиана, отклонение от РК.', {
        'indicator': {'type': 'string'}, 'year': {'type': 'integer', 'description': 'по умолчанию последний'}}),
    'pay_gap': (pay_gap, 'Зарплаты женщин и мужчин, соотношение и разрыв вместе с абсолютным уровнем оплаты.', {
        'territories': {'type': 'array', 'items': {'type': 'string'}}, 'year': {'type': 'integer'}}),
    'trend': (trend, 'Динамика показателя на территории: изменение, наибольший скачок, разрывы методики.', {
        'indicator': {'type': 'string'}, 'territory': {'type': 'string'},
        'year_from': {'type': 'integer'}, 'year_to': {'type': 'integer'}}),
    'relate': (relate, 'Связь двух показателей по регионам за год (Пирсон и Спирмен, n). Не доказывает причину.', {
        'x': {'type': 'string'}, 'y': {'type': 'string'}, 'year': {'type': 'integer'}}),
    'search_library': (search_library, 'Поиск в сохранённых документах (КИОР, gov.kz, отчёты) и материалах проекта.', {
        'query': {'type': 'string'}, 'limit': {'type': 'integer'}}),
    'web_search': (web_search, 'Поиск новых официальных публикаций в интернете. Возвращает только ссылки-кандидаты.', {
        'query': {'type': 'string'}}),
    'fetch_document': (fetch_document, 'Скачать и сохранить документ по ссылке с официального сайта.', {
        'url': {'type': 'string'}}),
}
REQUIRED = {'get_series': ['indicator'], 'compare_regions': ['indicator'], 'trend': ['indicator'],
            'relate': ['x', 'y'], 'search_library': ['query'], 'web_search': ['query'], 'fetch_document': ['url']}


def schemas() -> list[dict]:
    return [{'type': 'function', 'function': {'name': name, 'description': desc,
             'parameters': {'type': 'object', 'properties': props, 'required': REQUIRED.get(name, [])}}}
            for name, (_, desc, props) in TOOLS.items()]


def _reject_constant(name: str):
    raise ValueError(f'недопустимое значение {name}')


def parse_args(arguments: str) -> dict | None:
    """Model arguments as a JSON object; NaN/Infinity and non-objects are rejected (None)."""
    try:
        args = json.loads(arguments or '{}', parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return None
    return args if isinstance(args, dict) else None


def run(ctx: Context, name: str, arguments: str) -> str:
    """Execute a tool call from the model; errors become text for the model.

    Groq failures (key, rate limit) are not the model's fault: they propagate and
    interrupt the study, which keeps everything gathered so far for a later resume."""
    from intelligence import llm

    if name not in TOOLS:
        return f'Ошибка: инструмента «{name[:40]}» нет. Доступны: ' + ', '.join(TOOLS)
    args = parse_args(arguments)
    if args is None:
        return 'Ошибка: аргументы должны быть JSON-объектом без NaN/Infinity.'
    try:
        return TOOLS[name][0](ctx, **args)[:MAX_RESULT_CHARS]
    except llm.GroqError:
        raise
    except ToolError as e:
        return 'Ошибка: ' + str(e)
    except (TypeError, ValueError, ArithmeticError, statistics.StatisticsError) as e:
        return 'Ошибка в аргументах или данных: ' + str(e)[:200]
