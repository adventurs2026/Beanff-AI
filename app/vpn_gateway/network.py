"""Resolve and connect only through tun0; never fall back to the container network."""

import ipaddress
import secrets
import socket
import struct


def bound_socket(address, kind):
    family = socket.AF_INET6 if ipaddress.ip_address(address).version == 6 else socket.AF_INET
    sock = socket.socket(family, kind)
    try:
        # Linux restricts all traffic from this socket to the tunnel interface.
        # This also fails closed if the interface disappears after the status check.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b'tun0\0')
        sock.settimeout(30)
        return sock
    except BaseException:
        sock.close()
        raise


def _skip_name(packet, offset):
    for _ in range(128):
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        if length & 0xC0:
            raise ValueError('Invalid DNS response')
        offset += 1
        if not length:
            return offset
        offset += length
    raise ValueError('Invalid DNS response')


def resolve(host, servers):
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    labels = host.encode('idna').split(b'.')
    if not labels or any(not label or len(label) > 63 for label in labels):
        raise OSError('Invalid model hostname')
    name = b''.join(bytes([len(label)]) + label for label in labels) + b'\0'
    for server in servers:
        for record_type in (1, 28):
            query_id = secrets.randbits(16)
            query = struct.pack('!6H', query_id, 0x0100, 1, 0, 0, 0) + name + struct.pack('!HH', record_type, 1)
            try:
                with bound_socket(server, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(4)
                    sock.connect((server, 53))
                    sock.send(query)
                    response = sock.recv(4096)
                ident, flags, questions, answers, _, _ = struct.unpack_from('!6H', response)
                if ident != query_id or flags & 0x8000 == 0 or flags & 0x020F or questions != 1:
                    continue
                offset = _skip_name(response, 12) + 4
                addresses = []
                for _ in range(min(answers, 128)):
                    offset = _skip_name(response, offset)
                    kind, category, _, length = struct.unpack_from('!HHIH', response, offset)
                    offset += 10
                    data = response[offset:offset + length]
                    if category == 1 and ((kind == 1 and length == 4) or (kind == 28 and length == 16)):
                        addresses.append(str(ipaddress.ip_address(data)))
                    offset += length
                if addresses:
                    return addresses
            except (OSError, ValueError, IndexError, struct.error):
                continue
    raise OSError('VPN DNS resolution failed')


def connect(host, port, servers):
    for address in resolve(host, servers):
        sock = bound_socket(address, socket.SOCK_STREAM)
        try:
            sock.connect((address, port))
            # Generation can take longer than the TCP connect deadline. Let the
            # provider's 120-second read deadline expire before the gateway's.
            sock.settimeout(180)
            return sock
        except OSError:
            sock.close()
    raise OSError('VPN destination unavailable')
