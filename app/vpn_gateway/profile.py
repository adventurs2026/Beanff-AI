"""Parse a deliberately small inline-only OpenVPN client configuration language."""

import ipaddress
import re
import shlex

MAX_PROFILE = 262_144
INLINE = {'ca', 'cert', 'key', 'tls-auth', 'tls-crypt', 'tls-crypt-v2'}
FLAGS = {'client', 'tls-client', 'nobind', 'persist-key', 'remote-random', 'float', 'auth-nocache',
         'pull', 'explicit-exit-notify'}
VALUES = {
    'proto': r'(udp|udp4|udp6|tcp-client|tcp4-client|tcp6-client)',
    'remote-cert-tls': r'server',
    'cipher': r'[A-Za-z0-9_-]{1,64}',
    'auth': r'[A-Za-z0-9_-]{1,64}',
    'data-ciphers': r'[A-Za-z0-9_:-]{1,200}',
    'data-ciphers-fallback': r'[A-Za-z0-9_-]{1,64}',
    'tls-version-min': r'1\.[23]',
    'key-direction': r'[01]',
    'resolv-retry': r'(infinite|[0-9]{1,5})',
    'connect-retry': r'[0-9]{1,3}',
    'connect-timeout': r'[0-9]{1,3}',
    'auth-retry': r'(nointeract|none)',
    'tun-mtu': r'[0-9]{3,4}',
    'mssfix': r'[0-9]{3,4}',
    'reneg-sec': r'[0-9]{1,8}',
    'verb': r'[0-4]',
    'allow-compression': r'(no|asym)',
}


def validate_profile(data: bytes) -> str:
    if not data or len(data) > MAX_PROFILE:
        raise ValueError('Upload an OpenVPN profile smaller than 256 KiB.')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeError:
        raise ValueError('The OpenVPN profile must be UTF-8 text.') from None
    if any(ord(c) < 32 and c not in '\n\r\t' for c in text):
        raise ValueError('The OpenVPN profile contains unsupported characters.')
    result, seen, block, legacy_cipher = [], set(), None, None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if len(line) > 4096:
            raise ValueError('The OpenVPN profile contains an oversized line.')
        if block:
            if line == f'</{block}>':
                block = None
            elif '<' in line or '>' in line:
                raise ValueError('Malformed embedded certificate or key.')
            result.append(line)
            continue
        if not line or line.startswith(('#', ';')):
            continue
        if line.startswith('<'):
            tag = line[1:-1] if line.endswith('>') else ''
            if tag not in INLINE or tag in seen:
                raise ValueError('Only one inline CA, certificate, key, or TLS key block is supported.')
            seen.add(tag)
            block = tag
            result.append(line)
            continue
        try:
            fields = shlex.split(line, comments=True)
        except ValueError:
            raise ValueError('Malformed OpenVPN directive.') from None
        if not fields:
            continue
        name, args = fields[0], fields[1:]
        valid = name in FLAGS and not args
        if name in VALUES:
            valid = len(args) == 1 and bool(re.fullmatch(VALUES[name], args[0]))
        elif name == 'dev':
            valid = args in (['tun'], ['tun0'])
            args = ['tun0']
        elif name == 'remote':
            valid = (1 <= len(args) <= 3 and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}', args[0]))
                     and (len(args) < 2 or (args[1].isdigit() and 0 < int(args[1]) <= 65535))
                     and (len(args) < 3 or bool(re.fullmatch(VALUES['proto'], args[2]))))
        elif name == 'port':
            valid = len(args) == 1 and args[0].isdigit() and 0 < int(args[0]) <= 65535
        elif name == 'auth-user-pass':
            valid = not args  # Replaced by the supervisor's fixed credentials path.
        elif name == 'script-security' and args == ['2']:
            # Common exports request hooks, but only the supervisor's fixed hooks
            # may execute. Uploaded up/down/plugin directives remain prohibited.
            continue
        elif name == 'comp-lzo':
            valid = not args or args in (['yes'], ['no'], ['adaptive'])
            args = ['no']  # Keep legacy framing without compressing private requests.
        elif name == 'verify-x509-name':
            valid = (len(args) in (1, 2) and bool(re.fullmatch(r'[A-Za-z0-9_.@-]{1,253}', args[0]))
                     and (len(args) == 1 or args[1] in {'name', 'name-prefix'}))
        elif name == 'explicit-exit-notify':
            valid = not args or (len(args) == 1 and bool(re.fullmatch(r'[1-5]', args[0])))
        elif name == 'persist-tun' and not args:
            # Accept common exports, but recreate the interface on reconnect so
            # a stale model socket can never outlive the tunnel's identity.
            continue
        elif name == 'setenv' and args == ['opt', 'block-outside-dns']:
            # Windows-only DNS policy is irrelevant to this Linux-bound resolver.
            continue
        elif name == 'redirect-gateway':
            valid = bool(args) and all(value in {'def1', 'bypass-dhcp', 'bypass-dns', 'ipv6', '!ipv4', 'local'} for value in args)
        elif name in {'route', 'route-ipv6'}:
            try:
                valid = 1 <= len(args) <= 3
                for value in args:
                    if value not in {'vpn_gateway', 'net_gateway'}:
                        ipaddress.ip_network(value, strict=False)
            except ValueError:
                valid = False
        elif name == 'dhcp-option':
            try:
                valid = len(args) == 2 and args[0] == 'DNS' and bool(ipaddress.ip_address(args[1]))
            except ValueError:
                valid = False
        if not valid:
            # Never echo user-supplied lines, paths or inline secrets into an error.
            raise ValueError(f'Unsupported OpenVPN directive or arguments at line {number}. Use a client profile with inline certificates and keys; scripts, plugins and file references are prohibited.')
        if name == 'cipher':
            legacy_cipher = args[0]
        seen.add(name)
        result.append(' '.join([name, *args]))
    if block or not {'dev', 'remote'} <= seen or not ('client' in seen or {'tls-client', 'pull'} <= seen):
        raise ValueError('Provide a complete OpenVPN client profile with client (or tls-client plus pull), dev tun, remote, and closed inline blocks.')
    if 'comp-lzo' in seen and 'allow-compression' not in seen:
        result.append('allow-compression asym')
    # OpenVPN 2.6 ignores cipher for TLS data-channel negotiation. Preserve an
    # explicit legacy AES choice while preferring GCM and respecting an existing
    # data-ciphers policy. Do not enable obsolete ciphers or lower the TLS version.
    if legacy_cipher in {'AES-128-CBC', 'AES-192-CBC', 'AES-256-CBC'} and 'data-ciphers' not in seen:
        result.append(f'data-ciphers AES-256-GCM:AES-128-GCM:{legacy_cipher}')
    # Require server certificate usage validation even when the uploaded profile omits it.
    if 'remote-cert-tls' not in seen:
        result.append('remote-cert-tls server')
    return '\n'.join(result) + '\n'
