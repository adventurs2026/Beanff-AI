"""Run inside Dockerfile.vpn with --network none and a TUN device; no VPN server.

Exercises real OpenVPN hook environment and proxy rejection without external traffic.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import time
from http.client import HTTPConnection

def main():
    ROOT = Path('/run/beanff-vpn')
    ROOT.mkdir(parents=True, exist_ok=True)
    HOOK = '/usr/local/bin/beanff-vpn-hook'

    # OpenVPN scrubs inherited environment. The hook must import application code
    # without PYTHONPATH and the generation must be supplied by --setenv.
    subprocess.run([HOOK], env={'script_type': 'route-up', 'dev': 'tun0', 'BEANFF_VPN_RUN_ID': 'empty-environment'}, check=True)
    assert json.loads((ROOT / 'tunnel.json').read_text())['run_id'] == 'empty-environment'

    subprocess.run(['openvpn', '--genkey', 'secret', str(ROOT / 'test.key')], check=True, stdout=subprocess.DEVNULL)
    args = ['openvpn', '--dev', 'tun0', '--disable-dco', '--ifconfig', '10.199.0.1', '10.199.0.2',
            '--secret', str(ROOT / 'test.key'), '--cipher', 'AES-256-CBC', '--auth', 'SHA256',
            '--script-security', '2', '--setenv', 'BEANFF_VPN_RUN_ID', 'real-openvpn-hooks',
            '--dhcp-option', 'DNS', '10.199.0.53', '--up', HOOK, '--route-up', HOOK, '--down', HOOK, '--verb', '0']
    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            state = json.loads((ROOT / 'tunnel.json').read_text())
            if state.get('connected') and state.get('run_id') == 'real-openvpn-hooks':
                break
            if process.poll() is not None:
                raise AssertionError('OpenVPN local hook smoke exited before route-up')
            time.sleep(0.1)
        else:
            raise AssertionError('OpenVPN route-up hook did not signal readiness')
        assert state['dns'] == ['10.199.0.53'], state
    finally:
        process.terminate()
        process.wait(timeout=5)
    assert not json.loads((ROOT / 'tunnel.json').read_text())['connected']

    # Start the actual supervisor idle, then check the private proxy refuses traffic.
    Path('/control').mkdir(exist_ok=True)
    Path('/control/control.json').write_text(json.dumps({'desired': False, 'generation': 1,
        'origin': 'http://10.199.0.2:80', 'token': 'smoke-only-token'}))
    process = subprocess.Popen(['python', '-m', 'app.vpn_gateway.supervisor'])
    try:
        for _ in range(50):
            if Path('/control/status.json').exists():
                break
            time.sleep(0.1)
        state = json.loads(Path('/control/status.json').read_text())
        assert state['status'] == 'disconnected', state
        for headers in ({}, {'Proxy-Authorization': 'Basic ' + base64.b64encode(b'vpn:smoke-only-token').decode()}):
            conn = HTTPConnection('127.0.0.1', 8888, timeout=3)
            conn.request('GET', 'http://10.199.0.2/v1/models', headers=headers)
            assert conn.getresponse().status == 403
            conn.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
    print('PASS: empty-environment hook; real OpenVPN local up/route-up/down and DNS; idle supervisor; proxy denies unauthenticated and disconnected traffic. No remote VPN used.')


if __name__ == '__main__':
    main()
