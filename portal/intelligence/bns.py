"""Parsers for official BNS (stat.gov.kz) dynamic-table workbooks.

Each supported dataset has an explicit specification: worksheet, unit phrase,
sub-column labels and the indicator each sub-column becomes. Anything that does
not match the specification raises ``LayoutError`` so the release stays staged
and previously published data is never replaced by a guess.

Rules that come from the real files (checked on releases downloaded 03.12.2026):
* years sit in merged header cells and may carry footnote markers ("20152)");
* several values per year (men / women / total, quarters, "за год");
* territory labels mix Cyrillic and look-alike Latin letters ("Костанaйская"),
  abbreviations ("З-Казахстанская"), prefixes ("г.", "Область") and footnotes;
* district rows are mixed with regions; a region may appear twice, once as an
  empty historical row;
* "-" means "phenomenon absent", "..." "no data", "x" "confidential" - none of
  them is zero, so they are not stored as values.
"""
from __future__ import annotations

import io
import math
import re
import zipfile
from dataclasses import dataclass, field

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

MAX_UNPACKED_BYTES = 60 * 1024 * 1024
MAX_ROWS = 6000
MAX_COLUMNS = 400
GAP_TOLERANCE_PP = 0.15

# Canonical names match the atlas map (static/atlas_geo.json).
REGIONS = (
    'Абай', 'Акмолинская', 'Актюбинская', 'Алматинская', 'Атырауская', 'ВКО',
    'Жамбылская', 'Жетісу', 'ЗКО', 'Карагандинская', 'Костанайская',
    'Кызылординская', 'Мангистауская', 'Павлодарская', 'СКО', 'Туркестанская',
    'Ұлытау', 'Астана', 'Алматы', 'Шымкент',
)
NATIONAL = 'РК'
HISTORICAL_SOUTH = 'Южно-Казахстанская (до 2018)'

_LATIN_LOOKALIKES = str.maketrans('aceopxykmtiABCEHKMOPTX', 'асеорхукмтіАВСЕНКМОРТХ')
_ALIASES = {
    'республика казахстан': NATIONAL,
    'западно казахстанская': 'ЗКО', 'з казахстанская': 'ЗКО',
    'восточно казахстанская': 'ВКО', 'в казахстанская': 'ВКО',
    'северо казахстанская': 'СКО', 'с казахстанская': 'СКО',
    'южно казахстанская': HISTORICAL_SOUTH, 'ю казахстанская': HISTORICAL_SOUTH,
    'жетысу': 'Жетісу', 'улытау': 'Ұлытау', 'абайская': 'Абай',
}
_CITY_NAMES = {'астана': 'Астана', 'нур султан': 'Астана', 'алматы': 'Алматы', 'шымкент': 'Шымкент'}

MISSING_MARKS = {'-': 'absent', '—': 'absent', '...': 'not_available', '…': 'not_available',
                 'x': 'confidential', 'х': 'confidential'}


class LayoutError(ValueError):
    """The workbook does not match the registered specification."""


@dataclass(frozen=True)
class Column:
    label: str | None  # sub-header prefix; None when there is one value per year
    indicator: str
    unit: str
    low: float | None = None
    high: float | None = None
    # Text annotations such as "на 3,5% >" are kept as notes instead of values.
    # Only for columns whose value is recomputed elsewhere.
    text_note: bool = False


@dataclass(frozen=True)
class Spec:
    sheet: str
    unit_phrase: str
    columns: tuple[Column, ...]
    note: str = ''


SPECS = {
    'gap': Spec('Лист1', 'теңге', (
        Column('мужчин', 'bns_wage_m', 'тенге', low=0),
        Column('женщин', 'bns_wage_f', 'тенге', low=0),
        Column('соотношение', 'bns_gap_published', '%', low=-100, high=100, text_note=True),
    ), note='Без учёта малых предприятий. Колонка БНС подписана «соотношение…», но содержит разрыв; разрыв пересчитан из зарплат.'),
    'regional_wages': Spec('период', 'теңге', (
        Column('за год', 'bns_wage', 'тенге', low=0),
    )),
    'workforce': Spec('Показатель', 'тысяч человек', (
        Column(None, 'bns_workforce', 'тыс. человек', low=0),
    ), note='С 2015 года данные по новым стандартам занятости (19-я МКСТ МОТ); ряды до и после 2015 года не сопоставимы напрямую.'),
    'unemployment': Spec('Показатель', 'в процентах', (
        Column('всего', 'bns_unemployment', '%', low=0, high=100),
        Column('мужчины', 'bns_unemployment_m', '%', low=0, high=100),
        Column('женщины', 'bns_unemployment_f', '%', low=0, high=100),
    )),
}


@dataclass
class Result:
    rows: list[tuple] = field(default_factory=list)  # (indicator, territory, year, value, unit, locator)
    notes: list[str] = field(default_factory=list)


def _clean(text: str) -> str:
    text = str(text).translate(_LATIN_LOOKALIKES).casefold().replace('ё', 'е')
    text = re.sub(r'\d\)|\*', ' ', text)  # footnote markers such as "3)" or "*"
    return ' '.join(re.sub(r'[^0-9a-zа-яәғқңөұүһі]+', ' ', text).split())


def territory(label) -> str | None:
    """Map a BNS row label to a canonical territory, or None for districts and notes."""
    if not isinstance(label, str):
        return None
    raw = label.strip()
    if re.search(r'\bрайон\b|г\.\s?а\.|^\d\)', raw, re.I):
        return None
    name = _clean(raw)
    city = re.fullmatch(r'(?:г|город)\s+(.+)', name)
    if city:
        return _CITY_NAMES.get(city.group(1))
    name = re.sub(r'^область\s+|\s+(?:область|обл)$', '', name)
    if name in _ALIASES:
        return _ALIASES[name]
    if name in _CITY_NAMES:
        return _CITY_NAMES[name]
    for region in REGIONS:
        if _clean(region) == name:
            return region
    return None


def _year(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and float(value).is_integer() and 1990 <= value <= 2100:
        return int(value)
    if isinstance(value, str):
        match = re.fullmatch(r'\s*((?:19|20)\d{2})(?:\s*\d\)|\*)?\s*', value)
        if match:
            return int(match.group(1))
    return None


def _header(lines):
    """Return (year row index, {column: year}) with merged year cells forward-filled.

    A year covers the columns up to the next year; the last year covers the usual
    block width only, so extra columns to the right are never assigned to it."""
    for index, row in enumerate(lines[:15]):
        years = {col: _year(v) for col, v in enumerate(row) if _year(v)}
        if len(set(years.values())) >= 3:
            starts = sorted(years)
            width = min(b - a for a, b in zip(starts, starts[1:]))
            ends = starts[1:] + [starts[-1] + width]
            filled = {col: years[start] for start, end in zip(starts, ends) for col in range(start, end)}
            return index, filled
    raise LayoutError('Не найдена строка с годами.')


class TextNote(Exception):
    """A permitted text annotation in place of a number."""


def _value(cell, column: Column, locator: str):
    if cell is None:
        return None
    if isinstance(cell, str):
        if cell.strip() in MISSING_MARKS or not cell.strip():
            return None
        if column.text_note:
            raise TextNote(f'{locator}: «{cell.strip()[:40]}»')
        raise LayoutError(f'Нечисловое значение «{cell.strip()[:20]}» в {locator}.')
    if isinstance(cell, bool) or not isinstance(cell, (int, float)) or not math.isfinite(cell):
        raise LayoutError(f'Некорректное значение в {locator}.')
    if (column.low is not None and cell < column.low) or (column.high is not None and cell > column.high):
        raise LayoutError(f'Значение вне допустимого диапазона в {locator}.')
    return float(cell)


def _columns(lines, year_index, years, spec: Spec):
    """Map worksheet columns to (Column, year)."""
    if spec.columns[0].label is None:
        return {col: (spec.columns[0], year) for col, year in years.items()}
    labels = lines[year_index + 1] if year_index + 1 < len(lines) else ()
    mapping = {}
    for col, year in years.items():
        text = _clean(labels[col]) if col < len(labels) and isinstance(labels[col], str) else ''
        for column in spec.columns:
            if text.startswith(column.label):
                mapping[col] = (column, year)
                break
    # Every year that has any registered sub-column must have all of them; a renamed
    # sub-header must not silently drop one year. Years with none of them (e.g. only
    # quarterly periods of the current year) are simply not used.
    per_year: dict[int, set[str]] = {}
    for column, year in mapping.values():
        per_year.setdefault(year, set()).add(column.indicator)
    expected = {c.indicator for c in spec.columns}
    if not per_year:
        raise LayoutError('Не найдены подколонки: ' + ', '.join(c.label for c in spec.columns) + '.')
    for year, found in sorted(per_year.items()):
        if found != expected:
            missing = [c.label for c in spec.columns if c.indicator not in found]
            raise LayoutError(f'{year} год: не найдены подколонки ' + ', '.join(missing) + '.')
    return mapping


def _unit_present(lines, spec: Spec) -> bool:
    head = ' '.join(str(v) for row in lines[:8] for v in row if isinstance(v, str)).casefold()
    return spec.unit_phrase in head


def parse(dataset: str, raw: bytes) -> Result:
    spec = SPECS.get(dataset)
    if spec is None:
        raise LayoutError('Для набора нет зарегистрированного разборщика.')
    if not raw.startswith(b'PK'):
        raise LayoutError('Ожидается XLSX.')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise LayoutError('Слишком большой распакованный XLSX.')
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        if spec.sheet not in book.sheetnames:
            raise LayoutError(f'Нет листа «{spec.sheet}».')
        sheet = book[spec.sheet]
        if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
            raise LayoutError('Лист больше допустимого размера.')
        lines = [tuple(r) for r in sheet.iter_rows(values_only=True)]
    finally:
        book.close()
    if not _unit_present(lines, spec):
        raise LayoutError(f'Не найдена единица измерения «{spec.unit_phrase}».')
    year_index, years = _header(lines)
    mapping = _columns(lines, year_index, years, spec)
    return _collect(lines, year_index, mapping, spec)


def _row_values(row, row_number, mapping, spec: Spec, name: str, notes: list[str]) -> list[tuple]:
    values = []
    for col, (column, year) in mapping.items():
        locator = f'{spec.sheet}!{get_column_letter(col + 1)}{row_number}'
        try:
            value = _value(row[col] if col < len(row) else None, column, locator)
        except TextNote as note:
            notes.append(f'Текстовая пометка БНС вместо числа ({name}, {year}) {note}.')
            continue
        if value is not None:
            values.append((column.indicator, name, year, value, column.unit, locator))
    return values


def _collect(lines, year_index, mapping, spec: Spec) -> Result:
    result = Result(notes=[spec.note] if spec.note else [])
    first_row: dict[str, int] = {}
    keys: dict[tuple, float] = {}
    labels_seen: set[str] = set()
    for row_number, row in enumerate(lines[year_index + 1:], start=year_index + 2):
        label = row[0] if row else None
        if isinstance(label, str) and re.match(r'^\s*(\d\)|\*)', label):
            result.notes.append(' '.join(label.split())[:300])
            continue
        name = territory(label)
        if name is None:
            continue
        labels_seen.add(name)
        values = _row_values(row, row_number, mapping, spec, name, result.notes)
        if not values:
            continue  # empty historical duplicate row
        # A territory may appear twice (e.g. Shymkent inside old South Kazakhstan
        # before 2018 and as a separate city after). Merge only if years do not overlap.
        for indicator, _, year, value, _, _ in values:
            if (indicator, name, year) in keys:
                raise LayoutError(f'Территория «{name}» дважды за {year} год (строки {first_row.get(name, row_number)} и {row_number}).')
            keys[(indicator, name, year)] = value
        if name in first_row:
            result.notes.append(f'«{name}»: ряд объединён из строк {first_row[name]} и {row_number}, годы не пересекаются.')
        first_row.setdefault(name, row_number)
        result.rows.extend(values)
    # Every current region must be present as a row (values may be empty, e.g. Abay,
    # Zhetysu and Ulytau before 2022). An unrecognised label must not vanish silently.
    missing = [r for r in REGIONS + (NATIONAL,) if r not in labels_seen]
    if missing:
        raise LayoutError('Не найдены строки территорий: ' + ', '.join(missing) + '.')
    if 'bns_wage_m' in {r[0] for r in result.rows}:
        _add_gap(result)
    return result


def _add_gap(result: Result) -> None:
    """Recompute the pay gap from wages and cross-check the published column."""
    from intelligence.analytics import gap

    by_key = {(r[0], r[1], r[2]): r for r in result.rows}
    for (indicator, name, year), male in list(by_key.items()):
        if indicator != 'bns_wage_m':
            continue
        female = by_key.get(('bns_wage_f', name, year))
        computed = gap(female[3], male[3]) if female else None
        if computed is None:
            continue
        published = by_key.get(('bns_gap_published', name, year))
        if published and abs(published[3] - computed['gap']) > GAP_TOLERANCE_PP:
            # Swapped or shifted men/women columns would invert the gap: never publish that.
            raise LayoutError(f'Разрыв, пересчитанный из зарплат ({name}, {year}: {computed["gap"]:.2f}), '
                              f'не совпадает с колонкой БНС ({published[3]:.2f}) в {published[5]}.')
        result.rows.append(('bns_gap', name, year, round(computed['gap'], 4), '%',
                            f'100×(1−{female[5]}/{male[5]})'))
    result.notes.append('Разрыв = 100 × (1 − зарплата женщин / зарплата мужчин); '
                        f'сверен с колонкой БНС, допуск {GAP_TOLERANCE_PP} п.п.')
