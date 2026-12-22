"""Public catalog choices for explicitly selected knowledge processing models."""

from decimal import Decimal, InvalidOperation

from app.errors import LLMProviderError
from app.services import model_selection


def _price(value):
    # Keep catalog USD/token precision; the UI uses the chat selector's /1M format.
    if type(value) not in (str, int, float) or len(str(value)) > 128:
        return None
    try:
        price = Decimal(str(value))
        return str(value) if price.is_finite() and price >= 0 else None
    except InvalidOperation:
        return None


async def processing_models(settings=None, config=None):
    if config and config.get('provider') == 'openai_compatible':
        from app.knowledge.config import compatible_model_id
        from app.knowledge.provider import catalog
        try:
            rows = await catalog(settings, config)
        except Exception as exc:
            raise LLMProviderError('knowledge_models_unavailable',
                'Private API model list could not be loaded. Check the connection; manual model IDs remain supported.', 503) from exc
        choices = {}
        video_choices = {}
        for row in rows or []:
            if isinstance(row, dict) and compatible_model_id(row.get('id')):
                model_id = row['id']
                name = row.get('name')
                item = {'id': model_id, 'name': name.strip()[:200] if isinstance(name, str) and name.strip() else model_id}
                if isinstance(row.get('pricing'), dict):
                    item['pricing'] = {key: _price(row['pricing'].get(key)) for key in ('prompt', 'completion')}
                choices.setdefault(model_id, item)
                architecture = row.get('architecture')
                inputs = architecture.get('input_modalities') if isinstance(architecture, dict) else None
                if isinstance(inputs, list) and 'video' in inputs:
                    video_choices.setdefault(model_id, item)
        values = sorted(choices.values(), key=lambda item: item['id'].casefold())
        return {'text_models': values, 'video_models': sorted(video_choices.values(), key=lambda item: item['id'].casefold()), 'manual_models': True,
                'catalog_available': rows is not None,
                'message': 'Enter an exact model ID. Video and YouTube URL support depend on your API.' if rows is not None
                    else 'This API does not expose a model catalog. Enter model IDs manually.'}

    try:
        rows = await model_selection._fetch_catalog()
        if not isinstance(rows, list) or not rows:
            raise ValueError('Empty model catalog')
    except Exception as exc:
        raise LLMProviderError(
            'knowledge_models_unavailable',
            'Processing models could not be loaded. Your saved selections are unchanged. Please retry.',
            503,
        ) from exc

    choices = {'text_models': {}, 'video_models': {}}
    for row in rows:
        if not isinstance(row, dict) or not model_selection.valid_model_id(row.get('id')):
            continue
        architecture = row.get('architecture')
        if not isinstance(architecture, dict) or architecture.get('output_modalities') != ['text']:
            continue
        inputs = architecture.get('input_modalities')
        if not isinstance(inputs, list) or not all(isinstance(value, str) for value in inputs):
            continue
        model_id = row['id']
        name = row.get('name')
        item = {'id': model_id, 'name': name.strip()[:200] if isinstance(name, str) and name.strip() else model_id}
        if isinstance(row.get('pricing'), dict):
            item['pricing'] = {key: _price(row['pricing'].get(key)) for key in ('prompt', 'completion')}
        for modality in ('text', 'video'):
            if modality in inputs:
                choices[f'{modality}_models'].setdefault(model_id, item)
    return {key: sorted(values.values(), key=lambda item: item['id'].casefold())
            for key, values in choices.items()}


async def test_connection(settings, config):
    """Only inspect the model catalog; never spend tokens on a completion."""
    try:
        if config.get('provider', 'openrouter') == 'openai_compatible':
            from app.knowledge.provider import catalog
            rows = await catalog(settings, config)
            return {'ok': True, 'provider': 'openai_compatible', 'model_count': len(rows) if rows is not None else None,
                    'catalog_available': rows is not None,
                    'message': 'API model catalog is reachable.' if rows is not None else
                        'API server responded, but no model catalog is available. Authentication and generation support are unverified; enter model IDs manually.'}
        rows = await model_selection._fetch_catalog()
        if not isinstance(rows, list):
            raise ValueError('Invalid model catalog')
        return {'ok': True, 'provider': 'openrouter', 'model_count': len(rows), 'catalog_available': True,
                'message': 'OpenRouter public catalog is reachable. API key and generation access were not tested.'}
    except Exception as exc:
        raise LLMProviderError('knowledge_connection_failed',
            'Could not reach the processing API. Check the saved endpoint, API key and VPN connection.', 503) from exc
