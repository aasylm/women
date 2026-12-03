"""Read-only view of validated statistics for the researcher's tools.

Only the latest validated release of each dataset is used. Project series from
data/demo/atlas_public.json are exposed separately and always marked as project
material, never as official statistics.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from intelligence import bns, store

# Methodology breaks known from BNS footnotes; series across them are not comparable.
BREAKS = {
    'bns_workforce': (2015, 'С 2015 года — новые стандарты занятости (19-я МКСТ МОТ).'),
    'bns_unemployment': (2015, 'С 2015 года — новые стандарты занятости (19-я МКСТ МОТ).'),
    'bns_unemployment_f': (2015, 'С 2015 года — новые стандарты занятости (19-я МКСТ МОТ).'),
    'bns_unemployment_m': (2015, 'С 2015 года — новые стандарты занятости (19-я МКСТ МОТ).'),
}
REGION_NOTE = 'Области Абай, Жетісу, Ұлытау образованы в 2022 году; Туркестанская и Шымкент — в 2018 году.'


@dataclass(frozen=True)
class Obs:
    id: int
    indicator: str
    territory: str
    year: int
    value: float
    unit: str
    locator: str
    url: str


def resolve_territory(name: str) -> str | None:
    """Accept names as a user or a model writes them: 'ЗКО', 'Западно-Казахстанская область', 'РК'."""
    if not isinstance(name, str) or not name.strip():
        return None
    cleaned = ' '.join(name.casefold().replace('-', ' ').split())
    if cleaned in ('рк', 'казахстан', 'республика казахстан', 'республика'):
        return bns.NATIONAL
    return bns.territory(name)


class DataView:
    def __init__(self, path):
        self.path = path

    @cached_property
    def observations(self) -> dict[tuple[str, str, int], Obs]:
        with store.connect(self.path) as c:
            rows = c.execute(
                "SELECT o.id,o.indicator,o.territory,o.year,o.value,o.unit,o.locator,r.url FROM observations o "
                "JOIN releases r ON r.id=o.release_id WHERE r.id IN "
                "(SELECT MAX(id) FROM releases WHERE status='validated' GROUP BY dataset) AND o.value IS NOT NULL").fetchall()
        return {(r[1], r[2], r[3]): Obs(*r) for r in rows}

    def indicators(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for (indicator, territory, year), o in self.observations.items():
            item = out.setdefault(indicator, {'unit': o.unit, 'years': set(), 'territories': set()})
            item['years'].add(year)
            item['territories'].add(territory)
        return out

    def get(self, indicator: str, territory: str, year: int) -> Obs | None:
        return self.observations.get((indicator, territory, year))

    def years(self, indicator: str) -> list[int]:
        return sorted({k[2] for k in self.observations if k[0] == indicator})

    def latest_year(self, indicator: str, territory: str | None = None) -> int | None:
        years = [k[2] for k in self.observations if k[0] == indicator and (territory is None or k[1] == territory)]
        return max(years) if years else None

    def regions(self, indicator: str, year: int) -> dict[str, Obs]:
        return {t: o for t in bns.REGIONS if (o := self.get(indicator, t, year))}

    @cached_property
    def project(self) -> dict:
        return store.data()

    def project_series(self, indicator_id: str) -> tuple[dict | None, list[dict]]:
        meta = next((i for i in self.project['indicators'] if i['id'] == indicator_id), None)
        values = [v for v in self.project['indicator_values'] if v['indicator_id'] == indicator_id and v.get('value') is not None]
        return meta, sorted(values, key=lambda v: (v['year'], v['kind']))
