"""Groq calls for the research worker: token budget, bounded retries, clear errors.

Groq limits are per organization and per minute. For openai/gpt-oss-120b the
documented limit is 8K tokens per minute (https://console.groq.com/docs/rate-limits,
checked 03.12.2026). A single request larger than that is rejected with HTTP 413;
going over the per-minute budget across requests gives HTTP 429 with retry-after.
So every request is sized to fit GROQ_TPM, and 429 is waited out, not hidden.
"""
from __future__ import annotations

import os
import random
import time
from dataclasses import dataclass

from config import GROQ_MODEL
from services import providers

DEFAULT_TPM = 8000
SAFETY = 0.85            # share of the per-minute budget one request may use
CHARS_PER_TOKEN = 2.8    # conservative for Russian text and JSON
MAX_WAIT_SECONDS = 65
MAX_RATE_RETRIES = 3
MAX_SERVER_RETRIES = 2


class GroqError(ValueError):
    """Shown to the user; never contains the key or the prompt."""


class TooLarge(GroqError):
    """The request does not fit the token budget; the caller should shrink it."""


@dataclass(frozen=True)
class Reply:
    text: str
    truncated: bool


def tpm() -> int:
    try:
        return max(1000, int(os.getenv('GROQ_TPM', DEFAULT_TPM)))
    except ValueError:
        return DEFAULT_TPM


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 50


def input_budget_chars(max_tokens: int) -> int:
    """How many prompt characters fit together with the reserved completion."""
    tokens = int(tpm() * SAFETY) - max_tokens - 300  # 300: system prompt and message overhead
    return max(0, int(tokens * CHARS_PER_TOKEN))


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


DEFAULT_RATE_WAIT = 30.0  # without retry-after, half of the one-minute token window


def _retry_after(response) -> float:
    try:
        return min(MAX_WAIT_SECONDS, max(1.0, float(response.headers.get('retry-after', DEFAULT_RATE_WAIT))))
    except (TypeError, ValueError):
        return DEFAULT_RATE_WAIT


def complete(system: str, user: str, *, max_tokens: int, web: bool = False,
             effort: str = 'medium', deadline: float | None = None) -> Reply:
    if not os.getenv('GROQ_API_KEY') or os.getenv('PUBLIC_AI_ENABLED', '1') != '1':
        raise GroqError('Groq не подключён. Настройте GROQ_API_KEY и PUBLIC_AI_ENABLED.')
    if estimate_tokens(system + user) + max_tokens > tpm() * SAFETY:
        raise TooLarge('Запрос не помещается в лимит токенов Groq; нужно сократить материалы.')
    payload = {'model': GROQ_MODEL, 'messages': [{'role': 'system', 'content': system},
                                                 {'role': 'user', 'content': user}],
               'max_completion_tokens': max_tokens}
    if GROQ_MODEL.startswith('openai/gpt-oss'):
        payload['reasoning_effort'] = effort
    if web:
        payload.update(tools=[{'type': 'browser_search'}], tool_choice='required')
    rate_tries = server_tries = 0
    while True:
        try:
            response = providers.complete(payload)
        except ValueError:
            response = None
        status = getattr(response, 'status_code', None)
        if response is not None and response.ok:
            return _reply(response)
        if status == 413:
            raise TooLarge('Groq: запрос слишком большой для лимита (HTTP 413); материалы будут сокращены.')
        if status in (401, 403):
            raise GroqError(f'Groq отклонил доступ (HTTP {status}). Проверьте ключ GROQ_API_KEY и доступ к модели.')
        if status == 400:
            raise GroqError('Groq: запрос отклонён (HTTP 400). Проверьте модель и поддержку поиска.')
        if status == 429 and rate_tries < MAX_RATE_RETRIES:
            wait = _retry_after(response)
            _check_deadline(deadline, wait)
            rate_tries += 1
            _sleep(wait)
            continue
        if (status is None or status >= 500) and server_tries < MAX_SERVER_RETRIES:
            wait = 2 ** server_tries * 3 + random.uniform(0, 2)
            _check_deadline(deadline, wait)
            server_tries += 1
            _sleep(wait)
            continue
        if status == 429:
            raise GroqError('Groq: лимит запросов или токенов исчерпан (HTTP 429). Задание можно продолжить позже.')
        raise GroqError('Groq временно недоступен' + (f' (HTTP {status})' if status else '') + '. Задание можно продолжить позже.')


def _check_deadline(deadline: float | None, wait: float) -> None:
    if deadline is not None and time.monotonic() + wait > deadline:
        raise GroqError('Достигнут лимит времени задачи во время ожидания лимита Groq.')


def _reply(response) -> Reply:
    try:
        choice = response.json()['choices'][0]
        text = choice['message']['content']
    except (TypeError, KeyError, IndexError, ValueError):
        raise GroqError('Некорректный ответ Groq.')
    if not isinstance(text, str) or not text.strip():
        raise GroqError('Groq вернул пустой ответ (возможно, весь лимит ушёл на рассуждения).')
    return Reply(text[:28000], choice.get('finish_reason') == 'length')
