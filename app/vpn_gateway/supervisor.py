"""Supervise OpenVPN without a shell, Docker access, or access to application state."""

import os
from pathlib import Path
import secrets
import signal
import subprocess
import threading
import time

from app.state_files import read_json, write_json
from app.vpn_gateway.profile import validate_profile
from app.vpn_gateway.proxy import ProxyServer

HOOK = '/usr/local/bin/beanff-vpn-hook'


class Gateway:
    def __init__(self, control=Path('/control'), runtime=Path('/run/beanff-vpn')):
        self.control, self.runtime = Path(control), Path(runtime)
        self.runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.process = None
        self.generation = None
        self.run_id = ''
        self.stopped = threading.Event()

    def prepare(self, control):
        profile = validate_profile(control['profile'].encode('utf-8'))
        needs_password = 'auth-user-pass\n' in profile
        profile = '\n'.join(line for line in profile.splitlines() if line != 'auth-user-pass') + '\n'
        path = self.runtime / 'client.ovpn'
        path.write_text(profile, encoding='utf-8')
        path.chmod(0o600)
        self.run_id = secrets.token_hex(16)
        write_json(self.runtime / 'tunnel.json', {'run_id': self.run_id, 'connected': False})
        args = ['openvpn', '--config', str(path), '--dev', 'tun0', '--disable-dco', '--script-security', '2',
                '--setenv', 'BEANFF_VPN_RUN_ID', self.run_id,
                '--up', HOOK, '--route-up', HOOK, '--down', HOOK, '--down-pre', '--up-restart',
                '--auth-nocache', '--verb', '0', '--mute', '10', '--remote-cert-tls', 'server']
        if needs_password:
            username, password = control.get('username', ''), control.get('password', '')
            if not username or not password or any(c in username + password for c in '\r\n\0'):
                raise ValueError('Missing VPN credentials')
            credentials = self.runtime / 'credentials'
            credentials.write_text(username + '\n' + password + '\n', encoding='utf-8')
            credentials.chmod(0o600)
            args.extend(['--auth-user-pass', str(credentials)])
        return args

    def context(self):
        try:
            control = read_json(self.control / 'control.json', {})
            tunnel = read_json(self.runtime / 'tunnel.json', {})
            connected = bool(control.get('desired') and control.get('generation') == self.generation
                             and self.process is not None and self.process.poll() is None
                             and tunnel.get('run_id') == self.run_id and tunnel.get('connected'))
            return control, connected, tunnel.get('dns', [])
        except Exception:
            return {}, False, []

    def stop_process(self):
        process, self.process = self.process, None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        write_json(self.runtime / 'tunnel.json', {'connected': False})
        (self.runtime / 'credentials').unlink(missing_ok=True)
        (self.runtime / 'client.ovpn').unlink(missing_ok=True)

    def run(self):
        server = ProxyServer(('0.0.0.0', 8888), self)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        retry_at, started_at, failed = 0, 0, False
        try:
            while not self.stopped.is_set():
                try:
                    control = read_json(self.control / 'control.json', {})
                    generation = control.get('generation')
                    if generation != self.generation or not control.get('desired'):
                        self.stop_process()
                        self.generation, retry_at, failed = generation, 0, False
                    if control.get('desired'):
                        if self.process is not None and self.process.poll() is not None:
                            self.stop_process()
                            retry_at, failed = time.monotonic() + 30, True
                        if self.process is None and time.monotonic() >= retry_at:
                            args = self.prepare(control)
                            self.process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                            stderr=subprocess.DEVNULL)
                            started_at, failed = time.monotonic(), False
                        connected = self.context()[1]
                        if self.process is not None and not connected and time.monotonic() - started_at > 120:
                            self.stop_process()
                            retry_at, failed = time.monotonic() + 30, True
                        state = 'connected' if connected else ('error' if failed else 'connecting')
                    else:
                        state = 'disconnected'
                    write_json(self.control / 'status.json', {'status': state, 'generation': self.generation, 'updated_at': time.time()})
                except Exception:
                    self.stop_process()
                    write_json(self.control / 'status.json', {'status': 'error', 'generation': self.generation, 'updated_at': time.time()})
                    self.stopped.wait(5)
                self.stopped.wait(1)
        finally:
            self.stop_process()
            write_json(self.control / 'status.json', {'status': 'disconnected', 'generation': self.generation, 'updated_at': time.time()})
            server.shutdown()
            server.server_close()


def main():
    os.umask(0o077)
    gateway = Gateway()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: gateway.stopped.set())
    gateway.run()


if __name__ == '__main__':
    main()
