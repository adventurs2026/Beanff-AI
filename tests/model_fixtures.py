"""Explicit model fixtures: tests never contact OpenRouter or read model credentials."""

from unittest.mock import AsyncMock, patch

from app.services import model_selection
from app.settings import Settings

MODEL = 'vendor/test-model'


def settings():
    return Settings(_env_file=None, openrouter_api_key='test-key')


def configure_models(case):
    case.enterContext(patch.object(model_selection, '_fetch_catalog', new=AsyncMock(return_value=[{
        'id': MODEL, 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']},
        'supported_parameters': ['tools', 'tool_choice', 'temperature'],
    }])))
    case.enterContext(patch('app.services.assistant.get_settings', return_value=settings()))
