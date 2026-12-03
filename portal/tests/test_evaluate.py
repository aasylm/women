"""Golden-question scoring is deterministic and its expected values exist in real BNS data."""
from pathlib import Path

import pytest

from intelligence import evaluate, sources, store
from intelligence.data import DataView

FIXTURES = Path(__file__).parent / 'fixtures' / 'bns'


@pytest.fixture(scope='module')
def data(tmp_path_factory):
    path = tmp_path_factory.mktemp('eval') / 'intel.sqlite'
    store.setup(path)
    for key in ('gap', 'regional_wages', 'workforce', 'unemployment'):
        sources.ingest_bns(path, key, (FIXTURES / f'{key}.xlsx').read_bytes(), sources.BNS[key][1])
    return DataView(path)


def test_every_golden_reference_exists_in_bns_data(data):
    for item in evaluate.golden():
        for ref in item['expect_values']:
            assert data.get(ref['indicator'], ref['territory'], ref['year']), (item['id'], ref)


def item(name):
    return next(q for q in evaluate.golden() if q['id'] == name)


def test_good_answer_passes(data):
    result = {'journal': [{'tool': 'pay_gap'}], 'summary': {'what': 'В Жетісу разрыв 7,5%, но зарплата женщин 320 222 тенге.'},
              'claims': [{'text': 'Разрыв 7.5%.'}], 'hypotheses': [], 'options': []}
    report = evaluate.score(item('small_gap_low_pay'), result, data)
    assert report['passed'], report['problems']


def test_missing_value_tool_and_forbidden_phrase_fail(data):
    result = {'journal': [{'tool': 'search_library'}], 'summary': {'what': 'Разрыв 7,9%, значит, положение женщин лучше.'},
              'claims': [{'text': 'Разрыв 7.9%.'}], 'hypotheses': [], 'options': []}
    problems = evaluate.score(item('small_gap_low_pay'), result, data)['problems']
    assert any('инструменты' in p for p in problems)
    assert any('7.5' in p for p in problems)          # 7.9 is not the real value
    assert any('320222' in p for p in problems)       # absolute wage level not mentioned
    assert any('недопустимая' in p for p in problems)


def test_partial_number_does_not_match(data):
    # 28.2 must not be found inside 128.25 or 28.25
    result = {'journal': [{'tool': 'pay_gap'}], 'summary': {'what': 'Значение 128.25 и 28.25.'}, 'claims': [{'text': 'x'}, {'text': 'y'}],
              'hypotheses': [{}, {}], 'options': [{}]}
    problems = evaluate.score(item('gap_vs_target'), result, data)['problems']
    assert any('28.2' in p for p in problems)
