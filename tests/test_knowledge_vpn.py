import base64
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.settings import Settings
from app.state_files import read_json, write_json


PROFILE = b'client\ndev tun\nproto udp\nremote vpn.example.com 1194\nremote-cert-tls server\n<ca>\nTEST CERTIFICATE\n</ca>\nauth-user-pass\n'


class VPNTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('app.knowledge.vpn'), 'VPN implementation is missing')
        from app.knowledge import vpn
        self.vpn = vpn
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(_env_file=None, state_dir=Path(self.temp.name))

    def test_profiles_reject_execution_file_references_and_malformed_blocks(self):
        from app.vpn_gateway.profile import validate_profile
        self.assertIn('remote vpn.example.com 1194', validate_profile(PROFILE))
        for directive in [b'up /tmp/script', b'plugin /tmp/plugin', b'config /tmp/file',
                          b'ca /etc/passwd', b'auth-user-pass /tmp/pass', b'log /tmp/log',
                          b'management 0.0.0.0 1234', b'setenv opt x', b'route-up evil',
                          b'--up evil', b'<connection>\nup evil\n</connection>',
                          b'<key>\nabc', b'dev eth0', b'remote "x\nup evil"']:
            with self.subTest(directive=directive), self.assertRaises(ValueError):
                validate_profile(PROFILE + directive + b'\n')
        with self.assertRaises(ValueError):
            validate_profile(b'x' * 262145)

    def test_common_safe_profile_options_and_dns_without_public_fallback(self):
        from app.vpn_gateway.profile import validate_profile
        from app.vpn_gateway.tunnel import update
        profile = validate_profile(PROFILE + b'persist-tun\nexplicit-exit-notify 1\nredirect-gateway def1\nroute 10.20.0.0 255.255.0.0\nsetenv opt block-outside-dns\n')
        self.assertNotIn('persist-tun', profile)
        self.assertNotIn('setenv', profile)
        self.assertIn('route 10.20.0.0 255.255.0.0', profile)
        runtime = Path(self.temp.name) / 'runtime'
        update({'script_type': 'route-up', 'dev': 'tun0', 'BEANFF_VPN_RUN_ID': 'one'}, runtime)
        self.assertEqual(read_json(runtime / 'tunnel.json')['dns'], [])
        update({'script_type': 'up', 'dev': 'tun0', 'BEANFF_VPN_RUN_ID': 'one',
                'foreign_option_1': 'dhcp-option DNS 10.0.0.53', 'foreign_option_2': 'dhcp-option DNS malicious'}, runtime)
        update({'script_type': 'route-up', 'dev': 'tun0', 'BEANFF_VPN_RUN_ID': 'one'}, runtime)
        self.assertEqual(read_json(runtime / 'tunnel.json')['dns'], ['10.0.0.53'])
        update({'script_type': 'down', 'dev': 'tun0', 'BEANFF_VPN_RUN_ID': 'one'}, runtime)
        self.assertFalse(read_json(runtime / 'tunnel.json')['connected'])

    def test_legacy_export_with_tls_client_compression_and_explicit_cipher(self):
        from app.vpn_gateway.profile import validate_profile
        raw = (b'dev tun\ntls-client\nremote vpn.example.test 1194\npull\nproto udp\n'
               b'script-security 2\ncomp-lzo\nreneg-sec 0\ncipher AES-256-CBC\n'
               b'auth SHA512\nauth-user-pass\n<ca>\nSYNTHETIC CERTIFICATE\n</ca>\n')
        profile = validate_profile(raw)
        self.assertIn('tls-client\n', profile)
        self.assertNotIn('script-security', profile)
        self.assertIn('comp-lzo no\n', profile)
        self.assertIn('allow-compression asym\n', profile)
        self.assertIn('data-ciphers AES-256-GCM:AES-128-GCM:AES-256-CBC\n', profile)
        self.assertIn('remote-cert-tls server\n', profile)
        self.assertEqual(validate_profile(profile.encode()), profile)
        for unsafe in (b'up /private/script\n', b'plugin /private/module\n', b'script-security 3\n',
                       b'allow-compression yes\n'):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                validate_profile(raw + unsafe)

    def test_legacy_compatibility_preserves_explicit_cipher_policy_and_requires_pull(self):
        from app.vpn_gateway.profile import validate_profile
        for mode in ('', 'no', 'yes', 'adaptive'):
            profile = validate_profile(PROFILE + f'comp-lzo {mode}\ncipher AES-256-CBC\ndata-ciphers AES-128-GCM\n'.encode())
            self.assertIn('data-ciphers AES-128-GCM\n', profile)
            self.assertNotIn('data-ciphers AES-256-GCM:', profile)
            self.assertIn('allow-compression asym\n', profile)
        with self.assertRaises(ValueError):
            validate_profile(b'tls-client\ndev tun\nremote vpn.example.test 1194\n')

    def test_invalid_directive_reports_line_without_echoing_values(self):
        from app.vpn_gateway.profile import validate_profile
        raw = PROFILE + b'up /private/secret-path\n'
        with self.assertRaises(ValueError) as raised:
            validate_profile(raw)
        self.assertIn(f'line {len(raw.splitlines())}', str(raised.exception))
        self.assertNotIn('/private/secret-path', str(raised.exception))

    def test_status_redacts_credentials_profile_and_gateway_error(self):
        result = self.vpn.save_profile(self.settings, '../../office.ovpn', PROFILE, 'alice', 'private-password')
        self.assertEqual(result['profile_name'], 'office.ovpn')
        self.assertTrue(result['credentials_set'])
        self.vpn.connect(self.settings)
        write_json(self.settings.state_dir / 'knowledge-vpn/status.json', {
            'status': 'error', 'updated_at': time.time(), 'error': 'SECRET raw OpenVPN log',
        })
        text = json.dumps(self.vpn.status(self.settings))
        for secret in ['private-password', 'alice', 'TEST CERTIFICATE', 'SECRET']:
            self.assertNotIn(secret, text)
        self.vpn.save_profile(self.settings, 'new.ovpn', PROFILE, '', '')
        self.assertTrue(self.vpn.status(self.settings)['credentials_set'])

    def test_proxy_requires_live_matching_generation_and_exact_origin(self):
        config = {'provider': 'openai_compatible', 'vpn_enabled': True, 'base_url': 'https://model.internal:8443/v1'}
        self.assertIsNone(self.vpn.proxy_url(self.settings, {**config, 'vpn_enabled': False}))
        self.vpn.sync_target(self.settings, config)
        self.vpn.save_profile(self.settings, 'office.ovpn', PROFILE, 'alice', 'secret')
        self.vpn.connect(self.settings)
        with self.assertRaises(ConnectionError):
            self.vpn.proxy_url(self.settings, config)
        directory = self.settings.state_dir / 'knowledge-vpn'
        control = read_json(directory / 'control.json')
        write_json(directory / 'status.json', {'status': 'connected', 'updated_at': time.time(), 'generation': control['generation']})
        self.assertTrue(self.vpn.proxy_url(self.settings, config).startswith('http://vpn:'))
        with self.assertRaises(ConnectionError):
            self.vpn.proxy_url(self.settings, {**config, 'base_url': 'https://other.internal/v1'})
        self.vpn.disconnect(self.settings)
        with self.assertRaises(ConnectionError):
            self.vpn.proxy_url(self.settings, config)

    def test_proxy_auth_and_origin_policy_fail_closed(self):
        from app.vpn_gateway.proxy import authorize
        control = {'desired': True, 'token': 'secret-token', 'origin': 'https://model.internal:8443'}
        auth = 'Basic ' + base64.b64encode(b'vpn:secret-token').decode()
        self.assertEqual(authorize(control, True, 'CONNECT', 'model.internal:8443', auth), ('model.internal', 8443))
        for connected, method, target, header in [
            (False, 'CONNECT', 'model.internal:8443', auth),
            (True, 'CONNECT', 'model.internal:443', auth),
            (True, 'CONNECT', 'evil.internal:8443', auth),
            (True, 'CONNECT', 'model.internal:8443', ''),
            (True, 'GET', 'http://model.internal:8443/a', auth),
            (True, 'CONNECT', 'user@model.internal:8443', auth),
        ]:
            with self.subTest(target=target, connected=connected), self.assertRaises(PermissionError):
                authorize(control, connected, method, target, header)

    def test_supervisor_uses_fixed_paths_and_refuses_stale_tunnel_state(self):
        self.assertIsNotNone(importlib.util.find_spec('app.vpn_gateway.supervisor'), 'Gateway supervisor is missing')
        from app.vpn_gateway.supervisor import Gateway
        self.vpn.save_profile(self.settings, 'office.ovpn', PROFILE, 'alice', 'secret')
        self.vpn.connect(self.settings)
        gateway = Gateway(self.settings.state_dir / 'knowledge-vpn', Path(self.temp.name) / 'run')
        control = read_json(gateway.control / 'control.json')
        args = gateway.prepare(control)
        self.assertEqual(args[0], 'openvpn')
        self.assertNotIn('secret', args)
        self.assertNotIn('alice', args)
        self.assertIn('--route-up', args)
        self.assertIn('--down', args)
        self.assertIn('--setenv', args)
        self.assertEqual(args[args.index('--setenv') + 1:args.index('--setenv') + 3], ['BEANFF_VPN_RUN_ID', gateway.run_id])
        self.assertFalse(gateway.context()[1])
        write_json(gateway.runtime / 'tunnel.json', {'connected': True, 'run_id': 'stale', 'dns': ['10.0.0.53']})
        self.assertFalse(gateway.context()[1])

    def test_outbound_sockets_bind_tunnel_before_connecting(self):
        from app.vpn_gateway import network
        import socket
        class Socket:
            def __init__(self, *args):
                self.bound = False
                self.timeout = None
            def setsockopt(self, level, option, value):
                self.bound = value == b'tun0\0'
            def settimeout(self, timeout):
                self.timeout = timeout
            def connect(self, address):
                if not self.bound:
                    raise AssertionError('Payload could use the default interface')
            def close(self):
                pass
        with patch.object(socket, 'SO_BINDTODEVICE', 25, create=True), patch.object(socket, 'socket', Socket):
            with patch.object(network, 'resolve', return_value=['10.0.0.1']):
                connected = network.connect('model.internal', 443, ['10.0.0.53'])
                self.assertTrue(connected.bound)
                self.assertGreaterEqual(connected.timeout, 120)


if __name__ == '__main__':
    unittest.main()
