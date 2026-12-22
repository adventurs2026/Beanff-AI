"""Portable processing settings and separately scoped, write-only credentials."""
import re
import time
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.services.model_selection import valid_model_id
from app.state_files import read_json, write_json, locked_file

EXTENSION_DEFAULTS = dict(provider='openrouter', base_url='', response_format='json_schema',
                          max_output_tokens=8000, vpn_enabled=False)


def compatible_model_id(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in value)


class KnowledgeConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Literal['openrouter', 'openai_compatible'] = 'openrouter'
    base_url: str = Field(default='', max_length=2048)
    response_format: Literal['json_schema', 'json_object', 'text'] = 'json_schema'
    max_output_tokens: int = Field(default=8000, ge=1, le=131072, strict=True)
    vpn_enabled: bool = False
    text_model: str = ''
    video_model: str = ''
    languages: list[str] = Field(default_factory=lambda: ['zh-Hant', 'zh-Hans', 'zh', 'en'], min_length=1, max_length=10)

    @field_validator('base_url')
    @classmethod
    def endpoint(cls, value):
        value = value.strip().rstrip('/')
        if not value:
            return value
        try:
            parts = urlsplit(value)
            if (parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None
                    or parts.password is not None or parts.query or parts.fragment or '?' in value or '#' in value
                    or any(c.isspace() or ord(c) < 32 or c == '\\' for c in value)):
                raise ValueError
            parts.port
        except ValueError:
            raise ValueError('Use an HTTP(S) API base URL without credentials, query or fragment.') from None
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, '', ''))

    @model_validator(mode='after')
    def provider_settings(self):
        if self.provider == 'openai_compatible' and not self.base_url:
            raise ValueError('Configure the compatible API base URL.')
        for model in (self.text_model, self.video_model):
            if model and not (compatible_model_id(model) if self.provider == 'openai_compatible' else valid_model_id(model)):
                raise ValueError('Use a valid explicit model ID; OpenRouter requires an exact provider/model ID.')
        if self.vpn_enabled and self.provider != 'openai_compatible':
            raise ValueError('VPN routing is available only for a compatible API.')
        return self

    @field_validator('languages')
    @classmethod
    def language_codes(cls, values):
        if any(not re.fullmatch(r'[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*', value) for value in values):
            raise ValueError('Invalid transcript language code.')
        return values


class KnowledgeConfigUpdate(KnowledgeConfig):
    api_key: SecretStr | None = Field(default=None, json_schema_extra={'writeOnly': True})
    clear_api_key: bool = False


def get_config(settings):
    values = KnowledgeConfig.model_validate(read_json(settings.state_dir / 'knowledge-config.json', {})).model_dump()
    # Keep existing job/chunk fingerprints valid when the extension is unused.
    return {key: value for key, value in values.items() if key not in EXTENSION_DEFAULTS or value != EXTENSION_DEFAULTS[key]}


def credential_scope(config):
    return {'provider': config.get('provider', 'openrouter'), 'base_url': config.get('base_url', '')}


def saved_api_key(settings, config):
    if config.get('provider', 'openrouter') != 'openai_compatible':
        return ''
    saved = read_json(settings.state_dir / 'knowledge-credentials.json', {})
    return saved.get('api_key', '') if saved.get('scope') == credential_scope(config) else ''


def public_config(settings):
    values = KnowledgeConfig.model_validate(get_config(settings)).model_dump()
    values['api_key_set'] = bool(saved_api_key(settings, values)) if values['provider'] == 'openai_compatible' else bool(getattr(settings, 'openrouter_api_key', ''))
    return values


def save_config(settings, config):
    submitted = KnowledgeConfigUpdate.model_validate(config)
    values = submitted.model_dump(exclude={'api_key', 'clear_api_key'})
    secret = submitted.api_key.get_secret_value() if submitted.api_key is not None else None
    if secret is not None and (len(secret) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in secret)):
        raise ValueError('API key has invalid length or characters.')
    with locked_file(settings.state_dir / 'knowledge-index.lock'), locked_file(settings.state_dir / 'knowledge-config.lock'):
        previous = get_config(settings)
        old_key = saved_api_key(settings, previous)
        key = old_key if credential_scope(previous) == credential_scope(values) else ''
        if submitted.clear_api_key:
            key = ''
        elif secret is not None:
            key = secret
        if values['provider'] != 'openai_compatible':
            key = ''
        from app.knowledge.vpn import sync_target
        sync_target(settings, values)
        write_json(settings.state_dir / 'knowledge-credentials.json', {'scope': credential_scope(values), 'api_key': key})
        write_json(settings.state_dir / 'knowledge-config.json', values)
        if previous != get_config(settings) or old_key != key:
            # Mark retries, never mutate active worker checkpoints or chunk caches.
            from app.knowledge.store import read_bundle
            for path in (settings.state_dir / 'knowledge-jobs').glob('*.json'):
                if not path.name.endswith('.retry.json') and read_bundle(path, {}).get('status') == 'failed':
                    write_json(path.with_name(path.stem + '.retry.json'), {'requested_at': time.time()})
    return public_config(settings)
