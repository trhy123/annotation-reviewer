"""Convert the dock's text and canvas turns to each provider's native HTTP format."""
import math
import re

from PySide6.QtCore import QUrl
from PySide6.QtNetwork import QNetworkRequest

from app.i18n import tr


# Stable settings namespaces. Ollama and LM Studio retain their OpenAI-compatible profiles.
PROVIDERS = {
    'OpenAI compatible': ('openai', 'chat', 'https://api.openai.com/v1'),
    'Ollama': ('ollama', 'chat', 'http://127.0.0.1:11434/v1'),
    'LM Studio': ('lmstudio', 'chat', 'http://127.0.0.1:1234/v1'),
    'Codex': ('codex', 'cli', 'codex'),
    'Claude Code': ('claude', 'cli', 'claude'),
    'Harness': ('harness', 'cli', ''),
    'OpenAI Responses': ('responses', 'responses', 'https://api.openai.com/v1'),
    'Anthropic Messages': ('anthropic', 'messages', 'https://api.anthropic.com/v1'),
    'Google Gemini': ('gemini', 'gemini', 'https://generativelanguage.googleapis.com/v1beta'),
    'Ollama native': ('ollama_native', 'ollama', 'http://127.0.0.1:11434/api'),
    'DeepSeek': ('deepseek', 'chat', 'https://api.deepseek.com'),
    'OpenCode Go': ('opencode_go', 'chat', 'https://opencode.ai/inference/go/openai/v1'),
    'MiMo': ('mimo', 'chat', 'https://api.xiaomimimo.com/v1'),
    'MiMo Token Plan CN': ('mimo_cn', 'chat', 'https://token-plan-cn.xiaomimimo.com/v1'),
    'MiMo Token Plan SGP': ('mimo_sgp', 'chat', 'https://token-plan-sgp.xiaomimimo.com/v1'),
    'MiMo Token Plan AMS': ('mimo_ams', 'chat', 'https://token-plan-ams.xiaomimimo.com/v1'),
    'Qwen': ('qwen', 'chat', 'https://dashscope.aliyuncs.com/compatible-mode/v1'),
    'GLM': ('glm', 'chat', 'https://open.bigmodel.cn/api/paas/v4'),
    'GLM Coding Plan': ('glm_coding', 'chat', 'https://open.bigmodel.cn/api/coding/paas/v4'),
    'Doubao': ('doubao', 'chat', 'https://ark.cn-beijing.volces.com/api/v3'),
    'MiniMax': ('minimax', 'chat', 'https://api.minimaxi.com/v1'),
    'MiniMax Global': ('minimax_global', 'chat', 'https://api.minimax.io/v1'),
    'Hunyuan': ('hunyuan', 'chat', 'https://api.hunyuan.cloud.tencent.com/v1'),
    'Qianfan': ('qianfan', 'chat', 'https://qianfan.baidubce.com/v2'),
    'Baichuan': ('baichuan', 'chat', 'https://api.baichuan-ai.com/v1'),
    'ModelScope': ('modelscope', 'chat', 'https://api-inference.modelscope.cn/v1'),
    'Qiniu': ('qiniu', 'chat', 'https://api.qnaigc.com/v1'),
    'SiliconFlow': ('siliconflow', 'chat', 'https://api.siliconflow.cn/v1'),
    'xAI': ('xai', 'chat', 'https://api.x.ai/v1'),
    'Groq': ('groq', 'chat', 'https://api.groq.com/openai/v1'),
    'Mistral': ('mistral', 'chat', 'https://api.mistral.ai/v1'),
    'Cerebras': ('cerebras', 'chat', 'https://api.cerebras.ai/v1'),
    'Perplexity': ('perplexity', 'chat', 'https://api.perplexity.ai'),
    'Together AI': ('together', 'chat', 'https://api.together.ai/v1'),
    'Fireworks AI': ('fireworks', 'chat', 'https://api.fireworks.ai/inference/v1'),
    'Hugging Face': ('huggingface', 'chat', 'https://router.huggingface.co/v1'),
    'Poe': ('poe', 'chat', 'https://api.poe.com/v1'),
    'OpenRouter': ('openrouter', 'chat', 'https://openrouter.ai/api/v1'),
}


EMBEDDINGS = {
    'OpenAI compatible': ('embedding', PROVIDERS['OpenAI compatible'][2]),
    'SiliconFlow': ('embedding', PROVIDERS['SiliconFlow'][2]),
    'Qwen': ('embedding', PROVIDERS['Qwen'][2]),
    'GLM': ('embedding', PROVIDERS['GLM'][2]),
    'Volcengine': ('embedding', PROVIDERS['Doubao'][2]),
    'MiniMax': ('minimax', PROVIDERS['MiniMax'][2]),
    'Google Gemini': ('gemini_embed', PROVIDERS['Google Gemini'][2]),
    'Ollama native': ('ollama_embed', PROVIDERS['Ollama native'][2]),
    'LM Studio': ('embedding', PROVIDERS['LM Studio'][2]),
}


def endpoint(text, protocol='chat', model=''):
    url = QUrl(text.strip(), QUrl.ParsingMode.StrictMode)
    local = url.host() in ('127.0.0.1', '::1', 'localhost')
    if (not url.isValid() or not url.host() or url.userInfo() or url.hasQuery() or url.hasFragment()
            or not (url.scheme() == 'https' or (local and url.scheme() == 'http'))):
        raise ValueError(tr('Use HTTPS or a loopback HTTP address without credentials or query parameters.'))
    if protocol in ('gemini', 'gemini_embed') and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', model):
        raise ValueError(tr('Enter the Gemini model ID without a path.'))
    suffix = {'chat': '/chat/completions', 'responses': '/responses', 'messages': '/messages',
              'embedding': '/embeddings', 'minimax': '/embeddings', 'ollama_embed': '/embed',
              'gemini_embed': f'/models/{model}:batchEmbedContents',
              'gemini': f'/models/{model}:generateContent', 'ollama': '/chat'}[protocol]
    path = url.path().rstrip('/')
    if not path.endswith(suffix):
        url.setPath(path + suffix)
    return url


def _turn(protocol, message):
    role, text = message['role'], message['content']
    image = None
    if isinstance(text, list):
        image = text[1]['image_url']['url']
        text = text[0]['text']
        mime, data = image[5:].split(';base64,', 1)
    if protocol == 'gemini':
        parts = [dict(text=text)]
        if image:
            parts.append(dict(inlineData=dict(mimeType=mime, data=data)))
        return dict(role='model' if role == 'assistant' else role, parts=parts)
    out = dict(role=role, content=text)
    if image:
        if protocol == 'responses':
            out['content'] = [dict(type='input_text', text=text), dict(type='input_image', image_url=image)]
        elif protocol == 'messages':
            out['content'] = [dict(type='text', text=text), dict(type='image',
                              source=dict(type='base64', media_type=mime, data=data))]
        elif protocol == 'ollama':
            out['images'] = [data]
    return out


def _request(protocol, base, model, key, *, listing=False):
    url = endpoint(base, protocol, model)
    if listing:
        suffix = '/tags' if protocol == 'ollama' else '/models'
        start = url.path()
        for end in ('/chat/completions', '/responses', '/messages', '/chat', '/models/demo:generateContent'):
            if start.endswith(end):
                url.setPath(start[:-len(end)] + suffix)
                break
    req = QNetworkRequest(url)
    req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
    req.setRawHeader(b'Content-Type', b'application/json')
    if key:
        header = {'messages': b'x-api-key', 'gemini': b'x-goog-api-key', 'gemini_embed': b'x-goog-api-key'}.get(protocol, b'Authorization')
        req.setRawHeader(header, (b'Bearer ' if header == b'Authorization' else b'') + key.encode())
    return req


def model_request(protocol, base, key):
    return _request(protocol, base, 'demo', key, listing=True)


def model_names(protocol, data):
    if protocol == 'ollama':
        return [m['name'] for m in data['models']]
    if protocol == 'gemini':
        return [m['name'].removeprefix('models/') for m in data['models']
                if 'generateContent' in m.get('supportedGenerationMethods', [])]
    return [m['id'] for m in data['data']]


def http_request(protocol, base, model, key, messages):
    req = _request(protocol, base, model, key)
    if protocol == 'chat':
        return req, dict(model=model, messages=messages, stream=False)
    system = messages[0]['content']
    turns = [_turn(protocol, msg) for msg in messages[1:]]
    if protocol == 'responses':
        return req, dict(model=model, instructions=system, input=turns, store=False)
    if protocol == 'messages':
        req.setRawHeader(b'anthropic-version', b'2023-06-01')
        return req, dict(model=model, system=system, messages=turns, max_tokens=4096)
    if protocol == 'gemini':
        return req, dict(systemInstruction=dict(parts=[dict(text=system)]), contents=turns)
    return req, dict(model=model, messages=[messages[0], *turns], stream=False)


def http_reply(protocol, response):
    if protocol == 'chat':
        choice = response['choices'][0]
        if choice.get('finish_reason') not in (None, 'stop'):
            raise ValueError(tr('Incomplete model reply.'))
        msg = choice['message']
        return msg['content'], msg.get('reasoning_summary')
    if protocol == 'responses':
        if response.get('status', 'completed') != 'completed':
            raise ValueError(tr('Incomplete model reply.'))
        text = ''.join(part['text'] for item in response['output'] if item['type'] == 'message'
                       for part in item['content'] if part['type'] == 'output_text')
        summary = '\n'.join(part['text'] for item in response['output'] if item['type'] == 'reasoning'
                            for part in item.get('summary', []) if part['type'] == 'summary_text')
        return text, summary
    if protocol == 'messages':
        if response.get('stop_reason') not in (None, 'end_turn', 'stop_sequence'):
            raise ValueError(tr('Incomplete model reply.'))
        return ''.join(p['text'] for p in response['content'] if p['type'] == 'text'), None
    if protocol == 'gemini':
        candidate = response['candidates'][0]
        if candidate.get('finishReason', 'STOP') != 'STOP':
            raise ValueError(tr('Incomplete model reply.'))
        return ''.join(p.get('text', '') for p in candidate['content']['parts'] if not p.get('thought')), None
    if not response.get('done', True) or response.get('done_reason') == 'length':
        raise ValueError(tr('Incomplete model reply.'))
    return response['message']['content'], None


def vector_request(protocol, base, model, key, texts, query=False):
    req = _request(protocol, base, model, key)
    if protocol == 'gemini_embed':
        return req, dict(requests=[dict(model='models/' + model, content=dict(parts=[dict(text=t)]))
                                   for t in texts])
    if protocol == 'minimax':
        return req, dict(model=model, texts=texts, type='query' if query else 'db')
    return req, dict(model=model, input=texts)


def vectors(protocol, response, count):
    if protocol == 'gemini_embed':
        rows = [e['values'] for e in response['embeddings']]
    elif protocol == 'minimax':
        rows = response['vectors']
    elif protocol == 'ollama_embed':
        rows = response['embeddings']
    else:
        data = sorted(response['data'], key=lambda e: e.get('index', 0))
        if any(e.get('index', i) != i for i, e in enumerate(data)):
            raise ValueError
        rows = [e['embedding'] for e in data]
    if len(rows) != count or len({len(v) for v in rows}) != 1:
        raise ValueError
    result = []
    for row in rows:
        norm = math.hypot(*row)
        if not norm or not math.isfinite(norm):
            raise ValueError
        result.append([x / norm for x in row])
    return result
