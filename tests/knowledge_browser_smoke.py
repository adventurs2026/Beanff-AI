"""Opt-in real browser/API check, run against knowledge_browser_server.py only."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def run_smoke():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        context = browser.new_context(viewport={'width':1440, 'height':1080})
        context.add_cookies([{'name':'beanff_admin_session','value':'knowledge-fixture','url':'http://127.0.0.1:8099'}])
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://127.0.0.1:8099/admin/knowledge')
        page.wait_for_load_state('networkidle')
        page.get_by_text('Processing models & library rebuild', exact=True).click()
        expect(page.locator('#text-model')).to_have_value('')
        expect(page.locator('#video-model')).to_have_value('')
        expect(page.locator('#text-model option')).to_have_count(3)
        expect(page.locator('#video-model option')).to_have_count(2)
        expect(page.locator('#text-model option[value="fixture/text"]')).to_contain_text('Input $0.15 / output $0.60 per 1M tokens')
        expect(page.locator('#video-model option[value="fixture/video"]')).to_contain_text('Input $1.00 / output $5.00 per 1M tokens')
        page.locator('#text-model').select_option('fixture/text')
        page.locator('#video-model').select_option('fixture/video')
        page.get_by_role('button', name='Save processing preferences').click()
        expect(page.locator('#page-message')).to_contain_text('Processing preferences saved')
        saved_config = page.request.get('http://127.0.0.1:8099/api/v1/admin/knowledge/config').json()
        assert saved_config['text_model'] == 'fixture/text'
        assert saved_config['video_model'] == 'fixture/video'
        page.route('**/api/v1/admin/knowledge/models', lambda route: route.fulfill(status=503, json={'error': {'message': 'Catalog unavailable. Retry.'}}))
        page.get_by_role('button', name='Refresh model list').click()
        expect(page.locator('#processing-model-status')).to_contain_text('Retry')
        expect(page.locator('#text-model')).to_have_value('fixture/text')
        expect(page.locator('#video-model')).to_have_value('fixture/video')
        page.unroute('**/api/v1/admin/knowledge/models')
        page.get_by_role('button', name='Refresh model list').click()
        expect(page.locator('#processing-model-status')).to_contain_text('2 text models')
        page.reload()
        page.wait_for_load_state('networkidle')
        page.get_by_text('Processing models & library rebuild', exact=True).click()
        expect(page.locator('#text-model')).to_have_value('fixture/text')
        expect(page.locator('#video-model')).to_have_value('fixture/video')
        page.locator('#processing-provider').select_option('openai_compatible')
        expect(page.locator('#custom-provider-fields')).to_be_visible()
        page.locator('#processing-base-url').fill('http://10.0.0.5:8000/v1')
        page.locator('#processing-api-key').fill('browser-fixture-secret')
        page.locator('#manual-text-model').fill('local-qwen')
        page.locator('#processing-response-format').select_option('json_object')
        page.locator('#processing-vpn-enabled').check()
        page.route('**/api/v1/admin/knowledge/models', lambda route: route.fulfill(json={'text_models': [], 'video_models': []}))
        page.get_by_role('button', name='Save processing preferences').click()
        expect(page.locator('#page-message')).to_contain_text('Processing preferences saved')
        expect(page.locator('#processing-api-key')).to_have_value('')
        saved = page.request.get('http://127.0.0.1:8099/api/v1/admin/knowledge/config').json()
        assert saved['text_model'] == 'local-qwen' and saved['vpn_enabled'] and saved['api_key_set']
        assert 'browser-fixture-secret' not in json.dumps(saved)
        page.reload()
        page.wait_for_load_state('networkidle')
        page.get_by_text('Processing models & library rebuild', exact=True).click()
        expect(page.locator('#processing-base-url')).to_have_value('http://10.0.0.5:8000/v1')
        expect(page.locator('#text-model')).to_have_value('local-qwen')
        expect(page.locator('#processing-key-status')).to_contain_text('key is saved')
        page.get_by_text('Private network · OpenVPN', exact=True).click()
        profile = b'client\ndev tun\nproto udp\nremote vpn.example.test 1194\nremote-cert-tls server\n<ca>\nfixture-certificate\n</ca>\n'
        page.locator('#vpn-profile').set_input_files({'name': 'private.ovpn', 'mimeType': 'text/plain', 'buffer': profile})
        page.get_by_role('button', name='Save VPN profile').click()
        expect(page.locator('#page-message')).to_contain_text('VPN profile saved')
        expect(page.locator('#vpn-status')).to_contain_text('private.ovpn')
        page.get_by_role('button', name='Disconnect VPN', exact=True).click()
        expect(page.locator('#page-message')).to_contain_text('disconnection requested')
        page.locator('#source-file').set_input_files({'name':'recipe.json','mimeType':'application/json',
                                                     'buffer':b'{"ratio":16,"water_temperature":93}'})
        page.get_by_role('button', name='Upload source').click()
        page.get_by_role('button', name='recipe.json', exact=False).first.click()
        expect(page.locator('#source-editor')).to_be_visible()
        # Actions below use controls verified against the rendered page.
        page.locator('#review-content').fill('17')
        page.locator('#topic-brewing').check()
        page.locator('#review-status').select_option('approved')
        page.locator('#review-note').fill('Verified in browser smoke test')
        page.get_by_role('button', name='Save review').click()
        expect(page.locator('#page-message')).to_contain_text('saved', ignore_case=True)
        source = page.request.get('http://127.0.0.1:8099/api/v1/admin/knowledge/sources').json()['data'][0]
        content = page.request.get(f"http://127.0.0.1:8099/api/v1/admin/knowledge/sources/{source['id']}/download").body()
        assert json.loads(content)['ratio'] == 17
        page.reload()
        page.wait_for_load_state('networkidle')
        page.get_by_role('button', name='recipe.json', exact=False).first.click()
        expect(page.locator('#review-content')).to_have_value('17')
        page.get_by_text('Processing models & library rebuild', exact=True).click()
        output = Path(__file__).resolve().parents[1] / 'data' / 'tmp'
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / 'knowledge-admin-desktop.png'), full_page=True)
        page.set_viewport_size({'width':390, 'height':844})
        page.screenshot(path=str(output / 'knowledge-admin-mobile.png'), full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        assert not errors, errors
        print('PASS: priced model choices, refresh recovery, custom endpoint/manual model persistence, write-only API key, VPN profile upload/disconnect, document upload/label write-back, mobile layout, no JS errors')
        browser.close()


if __name__ == '__main__':
    from urllib.request import Request, urlopen
    from urllib.error import URLError
    try:
        run_smoke()
    finally:
        # Explicit fixture shutdown also cleans child processes on Windows,
        # where terminating a shell wrapper need not stop its server children.
        try:
            request = Request('http://127.0.0.1:8099/__fixture/shutdown', method='POST', headers={
                'Cookie': 'beanff_admin_session=knowledge-fixture', 'X-CSRF-Token': 'fixture-csrf',
                'Origin': 'http://127.0.0.1:8099'})
            urlopen(request, timeout=5).close()
        except (URLError, TimeoutError):
            pass
