"""Private OpenAI-compatible requests; credentials never enter processing config."""
import httpx

from app.knowledge.config import KnowledgeConfig, saved_api_key


def request_settings(settings, config, *, timeout=120):
    config = KnowledgeConfig.model_validate(config).model_dump()
    if config['provider'] != 'openai_compatible':
        raise ValueError('A compatible API must be selected.')
    from app.knowledge.vpn import proxy_url
    try:
        proxy = proxy_url(settings, config)
    except (RuntimeError, ValueError):
        raise ValueError('Processing VPN is unavailable or disconnected. Connect it before retrying.') from None
    options = dict(timeout=timeout, follow_redirects=False, trust_env=False)
    if proxy:
        options['proxy'] = proxy
    key = saved_api_key(settings, config)
    return config['base_url'], ({'Authorization': f'Bearer {key}'} if key else {}), options


def completion(settings, config, model, messages, schema, name):
    base_url, headers, options = request_settings(settings, config)
    payload = {'model': model, 'messages': messages, 'max_tokens': config.get('max_output_tokens', 8000)}
    mode = config.get('response_format', 'json_schema')
    if mode == 'json_schema':
        payload['response_format'] = {'type': 'json_schema', 'json_schema': {'name': name, 'strict': True, 'schema': schema}}
    elif mode == 'json_object':
        payload['response_format'] = {'type': 'json_object'}
    with httpx.Client(**options) as client:
        response = client.post(base_url + '/chat/completions', headers=headers, json=payload)
        response.raise_for_status()
        try:
            return response.json()
        except ValueError:
            raise ValueError('Provider returned an unreadable completion response; retry later.') from None


async def catalog(settings, config):
    base_url, headers, options = request_settings(settings, config, timeout=30)
    async with httpx.AsyncClient(**options) as client:
        response = await client.get(base_url + '/models', headers=headers)
        if response.status_code in {404, 405, 501}:
            return None
        response.raise_for_status()
        try:
            body = response.json()
        except ValueError:
            raise ValueError('Provider returned an unreadable model catalog.') from None
        if not isinstance(body, dict) or not isinstance(body.get('data'), list):
            raise ValueError('Provider returned an invalid model catalog.')
        return body['data']
