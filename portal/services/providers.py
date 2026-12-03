"""Single outbound AI gateway. Public requests never receive portal DB objects.
Protected provider can only be a separately administered loopback service.
No automatic fallback, no redirects, no environment proxies for protected requests.
"""
import os, requests, json
from config import GROQ_MODEL
PUBLIC_URL='https://api.groq.com/openai/v1/chat/completions'
def complete(payload, protected=False):
    if protected:
        if os.getenv('PROTECTED_AI_ENABLED')!='1':raise ValueError('Защищённый ИИ не подключён. Данные не отправлены во внешний сервис.')
        port=int(os.getenv('PROTECTED_AI_PORT','11434'))
        if not 1<=port<=65535:raise ValueError('Некорректный порт внутренней модели.')
        url=f'http://127.0.0.1:{port}/v1/chat/completions'; key=os.getenv('PROTECTED_AI_KEY','');payload={**payload,'model':os.getenv('PROTECTED_AI_MODEL','local-model')};payload.pop('tools',None);payload.pop('tool_choice',None);payload.pop('reasoning_effort',None)
        with requests.Session() as s:
            s.trust_env=False
            try:return s.post(url,headers={'Authorization':'Bearer '+key} if key else {},json=payload,timeout=60,allow_redirects=False)
            except requests.RequestException:raise ValueError('Внутренняя модель недоступна. Передача в Groq запрещена.')
    key=os.getenv('GROQ_API_KEY')
    if not key or os.getenv('PUBLIC_AI_ENABLED','1')!='1':raise ValueError('Внешний ИИ не подключён или отключён администратором.')
    try:return requests.post(PUBLIC_URL,headers={'Authorization':'Bearer '+key},json=payload,timeout=45,allow_redirects=False)
    except requests.RequestException:raise ValueError('Внешний помощник временно недоступен.')
