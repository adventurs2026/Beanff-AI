"""Fixed trusted OpenVPN hook; uploaded profiles cannot replace or configure it."""

import ipaddress
import os
from pathlib import Path

from app.state_files import read_json, write_json

RUNTIME = Path('/run/beanff-vpn')


def update(environment, runtime=RUNTIME):
    event = environment.get('script_type', '')
    if event not in {'up', 'route-up', 'down'} or environment.get('dev') != 'tun0':
        return
    previous = read_json(runtime / 'tunnel.json', {})
    run_id = environment.get('BEANFF_VPN_RUN_ID', '')
    dns = []
    for key, value in environment.items():
        if key.startswith('foreign_option_'):
            fields = value.split()
            if len(fields) == 3 and fields[:2] == ['dhcp-option', 'DNS']:
                try:
                    dns.append(str(ipaddress.ip_address(fields[2])))
                except ValueError:
                    pass
    if not dns and previous.get('run_id') == run_id:
        dns = previous.get('dns', [])
    write_json(runtime / 'tunnel.json', {'run_id': run_id, 'connected': event == 'route-up',
                                       'dns': dns[:4]})


def main():
    update(os.environ)


if __name__ == '__main__':
    main()
