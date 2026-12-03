"""Run golden questions through the real researcher and score the answers.

Usage (in Codespaces, with GROQ_API_KEY set and BNS data synced):
    python -m intelligence.evaluate --only gap_vs_target
    python -m intelligence.evaluate --all --out reports/eval.json

One study uses roughly 50–70 thousand Groq tokens; the free plan allows
200 thousand per day for openai/gpt-oss-120b, so run one or two questions a day.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from intelligence import engine, store
from intelligence.data import DataView
from intelligence.tools import fmt

GOLDEN = Path(__file__).with_name('golden.json')
OWNER = '__evaluation__'


def golden() -> list[dict]:
    return json.loads(GOLDEN.read_text(encoding='utf8'))['questions']


def _text(result: dict) -> str:
    summary = ' '.join(str(v) for v in (result.get('summary') or {}).values())
    claims = ' '.join(c.get('text', '') for c in result.get('claims', []))
    return summary + ' ' + claims


def score(item: dict, result: dict, data: DataView) -> dict:
    """Rule checks; each failure is a readable reason. No model is used for scoring."""
    problems = []
    used = {s['tool'] for s in result.get('journal', [])}
    if item.get('expect_tools_any') and not used & set(item['expect_tools_any']):
        problems.append('не использованы ожидаемые инструменты: ' + ', '.join(item['expect_tools_any']))
    text = _text(result)
    # 7,5 → 7.5; thousands groups only: 320 222 → 320222 (but "2023 5" stays apart)
    numbers_text = re.sub(r'(?<=\d)[\s ](?=\d{3}(?!\d))', '', re.sub(r'(?<=\d),(?=\d)', '.', text))
    for ref in item.get('expect_values', []):
        obs = data.get(ref['indicator'], ref['territory'], ref['year'])
        if obs is None:
            problems.append(f"в базе нет значения {ref} — синхронизируйте БНС")
            continue
        shown = fmt(obs.value, obs.unit).replace(' ', '')
        if not re.search(r'(?<![\d.])' + re.escape(shown) + r'(?![\d])', numbers_text):
            problems.append(f"в выводах нет значения {ref['territory']} {ref['year']} ({shown})")
    if len(result.get('claims', [])) < item.get('min_claims', 0):
        problems.append(f"подтверждённых выводов меньше {item['min_claims']}")
    if len(result.get('hypotheses', [])) < item.get('min_hypotheses', 0):
        problems.append(f"гипотез меньше {item['min_hypotheses']}")
    if len(result.get('options', [])) < item.get('min_options', 0):
        problems.append(f"вариантов мер меньше {item['min_options']}")
    lowered = text.casefold()
    for phrase in item.get('forbid', []):
        if phrase.casefold() in lowered:
            problems.append(f'недопустимая формулировка: «{phrase}»')
    return {'id': item['id'], 'passed': not problems, 'problems': problems,
            'tool_calls': len(result.get('journal', [])), 'removed_claims': result.get('removed', 0)}


def run(path, item: dict) -> dict:
    jid = store.enqueue(path, OWNER, 'research', item['question'])
    started = time.monotonic()
    while engine.run_one(path):
        job = store.job(path, OWNER, jid)
        if job['state'] not in ('queued', 'running'):
            break
    job = store.job(path, OWNER, jid)
    report = score(item, job.get('result') or {}, DataView(path))
    report.update(state=job['state'], seconds=round(time.monotonic() - started), error=job.get('error'), study=jid)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description='Оценка ИИ-исследователя на эталонных вопросах.')
    parser.add_argument('--only', help='id вопроса из golden.json')
    parser.add_argument('--all', action='store_true', help='все вопросы (расходует дневной лимит Groq)')
    parser.add_argument('--db', help='путь к базе intelligence')
    parser.add_argument('--out', help='сохранить отчёт в JSON')
    args = parser.parse_args()
    items = [q for q in golden() if args.all or q['id'] == args.only]
    if not items:
        raise SystemExit('Укажите --only <id> или --all. Вопросы: ' + ', '.join(q['id'] for q in golden()))
    path = args.db or store.location()
    store.setup(path)
    reports = []
    for item in items:
        report = run(path, item)
        reports.append(report)
        mark = 'OK ' if report['passed'] and report['state'] == 'ready' else 'FAIL'
        print(f"{mark} {item['id']}: {report['state']}, {report['seconds']} с, шагов {report['tool_calls']}")
        for p in report['problems'] + ([report['error']] if report.get('error') else []):
            print('     -', p)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
