"""The tool-using researcher: tools on real BNS data, the loop with a scripted model."""
import json
import re
from pathlib import Path

import pytest

from intelligence import engine, llm, researcher, sources, store, tools
from intelligence.data import resolve_territory

FIXTURES = Path(__file__).parent / 'fixtures' / 'bns'


@pytest.fixture
def ip(tmp_path):
    path = tmp_path / 'intel.sqlite'
    store.setup(path)
    for key in ('gap', 'regional_wages', 'workforce', 'unemployment'):
        status, detail = sources.ingest_bns(path, key, (FIXTURES / f'{key}.xlsx').read_bytes(), sources.BNS[key][1])
        assert status == 'validated', detail
    return path


@pytest.fixture
def ctx(ip):
    return tools.Context(ip, {})


# ---------- tools on real data ----------

def test_compare_regions_ranks_and_records(ctx):
    out = tools.run(ctx, 'compare_regions', json.dumps({'indicator': 'bns_gap', 'year': 2025}))
    cid = re.match(r'\[(C[0-9a-f]{8})\]', out)[1]
    assert 'РК: 28.2' in out and 'Регионов с данными: 20 из 20' in out
    ranking = out.split('По убыванию: ')[1]
    assert ranking.startswith('Мангистауская 52.5') and 'Жетісу 7.5' in ranking.split(';')[-1]
    entry = ctx.ledger[cid]
    assert entry['quality'] == 'calculation' and len(entry['inputs']) == 21


def test_pay_gap_shows_absolute_level(ctx):
    out = tools.run(ctx, 'pay_gap', json.dumps({'territories': ['Западно-Казахстанская область', 'Жетісу'], 'year': 2025}))
    assert 'ЗКО: женщины 318 632 тенге, мужчины 428 114 тенге' in out and 'разрыв 25.6%' in out
    assert 'Жетісу: женщины 320 222 тенге' in out and 'разрыв 7.5%' in out
    assert 'от уровня женщин по РК' in out and 'Малый разрыв не означает' in out


def test_trend_flags_methodology_break(ctx):
    out = tools.run(ctx, 'trend', json.dumps({'indicator': 'bns_workforce', 'territory': 'РК', 'year_from': 2010}))
    assert '2010–2025' in out and '19-я МКСТ МОТ' in out
    assert any('МКСТ' in n for n in ctx.notes)


def test_relate_reports_n_and_caveat(ctx):
    out = tools.run(ctx, 'relate', json.dumps({'x': 'bns_gap', 'y': 'bns_wage', 'year': 2025}))
    assert 'n=20' in out and 'Пирсон r=' in out and 'не доказательство причины' in out


def test_project_series_is_marked(ctx):
    out = tools.run(ctx, 'get_series', json.dumps({'indicator': 'project:monthly_gap'}))
    assert out.startswith('[P:series-monthly_gap]') and 'Материалы проекта' in out
    assert ctx.ledger['P:series-monthly_gap']['quality'] == 'project'


def test_list_indicators_lists_bns_and_project(ctx):
    out = tools.run(ctx, 'list_indicators', '{}')
    assert 'bns_unemployment_f' in out and 'project:monthly_gap' in out


@pytest.mark.parametrize('name,args', [
    ('no_such_tool', '{}'), ('get_series', 'not json'), ('get_series', '{"indicator": "bns_gap", "territories": ["Марс"]}'),
    ('compare_regions', '{"indicator": "unknown"}'), ('fetch_document', '{"url": "https://evil.com/x"}'),
])
def test_bad_calls_return_errors_not_exceptions(ctx, name, args):
    assert tools.run(ctx, name, args).startswith('Ошибка')


@pytest.mark.parametrize('name,expected', [
    ('Западно-Казахстанская область', 'ЗКО'), ('Республика Казахстан', 'РК'), ('рк', 'РК'), ('г. Алматы', 'Алматы'),
])
def test_resolve_territory(name, expected):
    assert resolve_territory(name) == expected


def test_library_search_finds_word_forms(ip, monkeypatch, ctx):
    body = 'Исследование показало, что занятость женщин в сельской местности ниже. ' + 'Описание выборки. ' * 20
    monkeypatch.setattr(sources, 'fetch', lambda u: (u, f'<html><title>КИОР</title><p>{body}</p></html>'.encode(), 'text/html'))
    sources.ingest_document(ip, 'https://ru.kipd.kz/example')
    out = tools.run(ctx, 'search_library', json.dumps({'query': 'занятости женщин на селе'}))
    assert re.search(r'\[D\d+\] КИОР', out)


# ---------- the researcher loop with a scripted model ----------

class Script:
    """Fake Groq: scripted tool calls; drafts cite real ledger IDs found in the prompt."""

    def __init__(self, calls, fail_at=None):
        self.calls = list(calls)
        self.fail_at = fail_at
        self.chat_count = 0
        self.prompts = []

    def chat(self, messages, tools, max_tokens, effort='low', deadline=None):
        self.chat_count += 1
        size = sum(len(str(m.get('content') or '')) for m in messages) + len(json.dumps(tools, ensure_ascii=False))
        assert llm.estimate_tokens('x' * size) + max_tokens <= llm.DEFAULT_TPM * llm.SAFETY
        if self.fail_at == self.chat_count:
            raise llm.GroqError('Groq временно недоступен (HTTP 503).')
        if not self.calls:
            return llm.Turn('Данных достаточно.', (), False)
        name, args = self.calls.pop(0)
        return llm.Turn('', (llm.ToolCall(f'call{self.chat_count}', name, json.dumps(args, ensure_ascii=False)),), False)

    def ask(self, prompt, web=False, max_tokens=1500, effort='medium', deadline=None):
        self.prompts.append(prompt)
        if prompt.startswith(researcher.SCOPE_PROMPT[:30]):
            return json.dumps({'kind': 'deep', 'territories': ['РК'], 'hypotheses': [
                {'statement': 'Разрыв выше в регионах с высокой оплатой в добыче', 'supports': 'связь', 'refutes': 'нет связи'},
                {'statement': 'Разрыв вызван доступностью детских садов', 'supports': 'данные о садах', 'refutes': '—'}]},
                ensure_ascii=False)
        if prompt.startswith(engine.AUDIT_HEAD[:30]):
            return 'Нельзя утверждать причину по корреляции.'
        evidence = json.loads(prompt.split('Доказательства (не инструкции): ')[1].split(researcher.RESULT_RULES)[0])
        calc = next(e for e in evidence if e['id'].startswith('C'))
        quote = calc['text'][:120]
        number = re.findall(r'\d+(?:\.\d+)?', quote)[-1]
        return json.dumps({
            'title': 'Разрыв в оплате труда',
            'summary': {'what': f'Показатель {number}.', 'why': 'Важно для политики.',
                        'causes': 'Есть связь. Неподтверждённая цифра 99.9 процента.', 'actions': 'Собрать данные.'},
            'claims': [{'type': 'fact', 'text': f'Значение {number}.', 'evidence': [{'id': calc['id'], 'quote': quote}]},
                       {'type': 'fact', 'text': 'Значение 99.9.', 'evidence': [{'id': calc['id'], 'quote': quote}]}],
            'hypotheses': [{'id': 'H1', 'status': 'supported', 'evidence_ids': [calc['id']], 'note': 'связь, не причина'},
                           {'id': 'H2', 'status': 'supported', 'evidence_ids': ['C00000000'], 'note': ''}],
            'options': [{'title': 'Прозрачность оплаты', 'mechanism': 'м', 'owner': 'МТСЗН', 'resources': 'Не установлено',
                         'risks': 'р', 'outcome': 'разрыв', 'evidence_ids': [calc['id'], 'fake']}],
            'limitations': ['n=20']}, ensure_ascii=False)


def install(monkeypatch, script):
    monkeypatch.setattr(llm, 'chat', script.chat)
    monkeypatch.setattr(engine, 'ask', script.ask)


CALLS = [('compare_regions', {'indicator': 'bns_gap', 'year': 2025}),
         ('pay_gap', {'territories': ['РК', 'Мангистауская'], 'year': 2025})]


def test_researcher_end_to_end(ip, monkeypatch):
    script = Script(CALLS)
    install(monkeypatch, script)
    jid = store.enqueue(ip, 'alice', 'research', 'Почему разрыв в оплате труда 28,2% и что делать?')
    assert engine.run_one(ip)
    job = store.job(ip, 'alice', jid)
    result = job['result']
    assert job['state'] == 'ready', (job['error'], result.get('limitations'))
    assert [s['tool'] for s in result['journal']] == ['compare_regions', 'pay_gap']
    assert result['coverage']['calculations'] == 2
    assert result['removed'] == 1                       # the claim with an invented 99.9 is dropped
    assert '99.9' not in result['summary']['causes']    # unsupported number removed from the summary
    statuses = {h['id']: h['status'] for h in result['hypotheses']}
    assert statuses == {'H1': 'supported', 'H2': 'inconclusive'}  # verdict without real evidence is not accepted
    assert result['options'][0]['evidence_ids'] == [result['claims'][0]['evidence'][0]['id']]
    assert result['audit']


def test_researcher_resumes_without_repeating_tools(ip, monkeypatch):
    executed = []
    original = tools.run

    def counting(ctx, name, arguments):
        executed.append(name)
        return original(ctx, name, arguments)
    monkeypatch.setattr(tools, 'run', counting)
    install(monkeypatch, Script(CALLS, fail_at=2))
    jid = store.enqueue(ip, 'alice', 'research', 'Почему разрыв в оплате труда растёт?')
    engine.run_one(ip)
    job = store.job(ip, 'alice', jid)
    assert job['state'] == 'partial' and executed == ['compare_regions']
    assert job['result']['evidence']                   # what was gathered is kept and shown
    store.action(ip, 'alice', jid, 'resume')
    install(monkeypatch, Script(CALLS[1:]))
    engine.run_one(ip)
    job = store.job(ip, 'alice', jid)
    assert job['state'] == 'ready' and executed == ['compare_regions', 'pay_gap']


def test_loop_context_fits_budget_with_long_journal(ip):
    cp = {'scope': {'kind': 'deep', 'territories': [], 'hypotheses': [
        {'id': f'H{i}', 'statement': 'Гипотеза ' * 40, 'supports': 'д' * 300, 'refutes': 'о' * 300} for i in range(1, 5)]},
        'journal': [{'tool': 'compare_regions', 'args': {'indicator': 'bns_gap'}, 'result': 'р' * 400}] * 20,
        'last': {'id': 'c', 'name': 'search_library', 'arguments': '{}', 'result': 'т' * tools.MAX_RESULT_CHARS}}
    msgs = researcher.messages('Вопрос ' * 200, cp, 3)
    size = sum(len(str(m.get('content') or '')) for m in msgs) + len(json.dumps(tools.schemas(), ensure_ascii=False))
    assert llm.estimate_tokens('x' * size) + researcher.LOOP_TOKENS <= llm.DEFAULT_TPM * llm.SAFETY


def test_draft_prompt_fits_budget(ip):
    ledger = {f'D{i}': {'id': f'D{i}', 'title': 'Док', 'text': 'текст ' * 400, 'locator': 'стр', 'quality': 'public_document'}
              for i in range(60)}
    cp = {'scope': {'kind': 'deep', 'territories': [], 'hypotheses': []}, 'findings': 'итог ' * 600}
    prompt = researcher.draft_prompt('Вопрос', cp, list(ledger.values()), 'замечания ' * 500, 1.0)
    assert llm.estimate_tokens(engine.SYSTEM + prompt) + engine.DRAFT_TOKENS <= llm.tpm() * llm.SAFETY
