"""Loopback-only disposable API for the opt-in browser smoke test. No live providers."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    import uvicorn
    from app import settings
    with tempfile.TemporaryDirectory(prefix='beanff-browser-') as directory:
        root = Path(directory)
        base = settings.Settings(_env_file=None, state_dir=root / 'state', knowledge_source_dir=root / 'sources',
                                 admin_public_url='http://127.0.0.1:8099', admin_allowed_origins='', app_env='development',
                                 openrouter_api_key='', embedding_provider='', embedding_model='')
        settings.get_base_settings = lambda: base
        from app.services import admin_auth
        admin_auth.get_session = lambda _, token: {'csrf_token':'fixture-csrf', 'expires_at':9999999999} if token == 'knowledge-fixture' else None
        from app.services import model_selection
        async def catalog():
            return [
                {'id': 'fixture/text', 'name': 'Fixture text', 'pricing': {'prompt': '0.00000015', 'completion': '0.0000006'}, 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']}},
                {'id': 'fixture/video', 'name': 'Fixture video', 'pricing': {'prompt': '0.000001', 'completion': '0.000005'}, 'architecture': {'input_modalities': ['text', 'video'], 'output_modalities': ['text']}},
                {'id': 'fixture/image-only', 'name': 'Image input', 'architecture': {'input_modalities': ['image'], 'output_modalities': ['text']}},
            ]
        model_selection._fetch_catalog = catalog
        from app.main import app
        import logging
        # The helper captures server output without continuously draining it.
        # Suppress fixture request logging so Windows pipe buffers cannot block it.
        logging.disable(logging.CRITICAL)
        from fastapi import Depends
        from app.admin_access import require_admin
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=8099, log_level='warning'))
        @app.post('/__fixture/shutdown', dependencies=[Depends(require_admin)])
        def shutdown():
            server.should_exit = True
            return {'stopping': True}
        server.run()


if __name__ == '__main__':
    main()
