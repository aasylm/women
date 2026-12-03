"""Groq limits: requests fit 8K tokens/minute, 429 is waited out, 413 shrinks the evidence."""
import json

import pytest

from intelligence import engine, llm


class Fake:
    def __init__(self, status, content='Ответ', finish='stop', headers=None):
        self.status_code = status
        self.ok = status == 200
        self.headers = headers or {}
        self._body = {'choices': [{'message': {'content': content}, 'finish_reason': finish}]}

    def json(self):
        return self._body


@pytest.fixture
def groq(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY', 'test-key-not-real')
    monkeypatch.setenv('PUBLIC_AI_ENABLED', '1')
    monkeypatch.delenv('GROQ_TPM', raising=False)
    waits = []
    monkeypatch.setattr(llm, '_sleep', waits.append)

    def script(*responses):
        queue = list(responses)
        sent = []

        def complete(payload, protected=False):
            sent.append(payload)
            return queue.pop(0)
        monkeypatch.setattr(llm.providers, 'complete', complete)
        return sent
    return script, waits


def test_rate_limit_is_waited_out(groq):
    script, waits = groq
    script(Fake(429, headers={'retry-after': '7'}), Fake(200, 'Готово'))
    assert llm.complete('s', 'u', max_tokens=500).text == 'Готово'
    assert waits == [7.0]


def test_rate_limit_gives_up_with_clear_message(groq):
    script, waits = groq
    script(*[Fake(429, headers={'retry-after': '1'})] * 4)
    with pytest.raises(llm.GroqError, match='429'):
        llm.complete('s', 'u', max_tokens=500)
    assert len(waits) == llm.MAX_RATE_RETRIES


def test_server_errors_retry_then_succeed(groq):
    script, waits = groq
    script(Fake(503), Fake(502), Fake(200, 'Ок'))
    assert llm.complete('s', 'u', max_tokens=500).text == 'Ок'
    assert len(waits) == 2


@pytest.mark.parametrize('status,error,text', [
    (413, llm.TooLarge, '413'), (401, llm.GroqError, 'GROQ_API_KEY'), (403, llm.GroqError, 'GROQ_API_KEY'),
])
def test_non_retryable_errors(groq, status, error, text):
    script, _ = groq
    script(Fake(status))
    with pytest.raises(error, match=text):
        llm.complete('s', 'u', max_tokens=500)


def test_truncated_answer_is_kept_and_marked(groq):
    script, _ = groq
    script(Fake(200, 'Частичный ответ', finish='length'))
    reply = llm.complete('s', 'u', max_tokens=500)
    assert reply.truncated and reply.text == 'Частичный ответ'


def test_oversized_request_is_rejected_before_sending(groq):
    script, _ = groq
    sent = script()
    with pytest.raises(llm.TooLarge):
        llm.complete('s', 'я' * 40000, max_tokens=2000)
    assert sent == []


def big_evidence(n=120):
    return ([{'id': f'D{i}', 'title': f'Документ {i}', 'text': 'Текст исследования. ' * 200,
              'locator': 'стр. 1', 'quality': 'public_document', 'url': ''} for i in range(n)]
            + [{'id': 'C1', 'title': 'Расчёт', 'text': 'РК: 25,7 → 28,2 %', 'locator': 'Лист1!AT5',
                'quality': 'calculation', 'url': ''}])


def test_draft_prompt_fits_default_budget():
    prompt = engine.json_prompt(big_evidence(), 'Почему вырос разрыв?', 'План ' * 2000, 'Замечания ' * 1000)
    assert llm.estimate_tokens(engine.SYSTEM + prompt) + engine.DRAFT_TOKENS <= llm.tpm() * llm.SAFETY


def test_audit_prompt_fits_default_budget():
    draft = {'claims': [{'text': 'Утверждение ' * 300}]}
    prompt = engine.audit_prompt('Вопрос', draft, big_evidence())
    assert llm.estimate_tokens(engine.SYSTEM + prompt) + engine.AUDIT_TOKENS <= llm.tpm() * llm.SAFETY


def test_evidence_priority_calculations_first():
    picked = engine.fit_evidence(big_evidence(), 3000)
    assert picked[0]['id'] == 'C1'
    assert len(json.dumps(picked, ensure_ascii=False)) <= 3000 + 2 * len(picked)


def test_structured_shrinks_after_413(monkeypatch):
    calls = []

    def ask(prompt, **kw):
        calls.append(len(prompt))
        if len(calls) == 1:
            raise llm.TooLarge('413')
        return json.dumps({'title': 't', 'claims': [], 'options': [], 'limitations': []})
    monkeypatch.setattr(engine, 'ask', ask)
    result = engine.structured(big_evidence(), 'Вопрос', 'План')
    assert result['title'] == 't'
    assert len(calls) == 2 and calls[1] < calls[0]


def test_structured_does_not_hide_auth_errors(monkeypatch):
    def ask(prompt, **kw):
        raise llm.GroqError('Groq отклонил доступ (HTTP 401).')
    monkeypatch.setattr(engine, 'ask', ask)
    with pytest.raises(llm.GroqError, match='401'):
        engine.structured(big_evidence(), 'Вопрос', 'План')
