"""Token-authenticated, exact-origin HTTP/CONNECT proxy for model requests."""

import base64
import hmac
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import select
import socket
from urllib.parse import urlsplit

from app.vpn_gateway import network


def authorize(control, connected, method, target, authorization):
    try:
        expected = b'vpn:' + control.get('token', '').encode('ascii')
        supplied = base64.b64decode(authorization.removeprefix('Basic '), validate=True)
        if (not control.get('token') or not authorization.startswith('Basic ')
                or not hmac.compare_digest(expected, supplied) or not connected or not control.get('desired')):
            raise ValueError()
        allowed = urlsplit(control.get('origin') or '')
        request = urlsplit('https://' + target if method == 'CONNECT' else target)
        allowed_port = allowed.port or (443 if allowed.scheme == 'https' else 80)
        request_port = request.port or (443 if request.scheme == 'https' else 80)
        if (not allowed.hostname or not request.hostname or request.username is not None or request.password is not None
                or request.fragment or (method == 'CONNECT' and (request.path or request.query))
                or (method != 'CONNECT' and request.scheme != 'http')
                or (request.scheme, request.hostname, request_port) != (allowed.scheme, allowed.hostname, allowed_port)):
            raise ValueError()
        return request.hostname, request_port
    except (ValueError, UnicodeError):
        raise PermissionError('VPN proxy request refused') from None


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address, gateway):
        self.gateway = gateway
        super().__init__(address, ProxyHandler)

    def handle_error(self, request, client_address):
        # Never print an exception carrying headers, credentials, or model payloads.
        pass


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'BeanFFVPN'

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        pass

    def _error(self, code):
        self.send_response(code)
        self.send_header('Content-Length', '0')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True

    def _context(self):
        if len(self.headers.get_all('Proxy-Authorization', [])) != 1:
            raise PermissionError()
        control, connected, dns = self.server.gateway.context()
        host, port = authorize(control, connected, self.command, self.path, self.headers.get('Proxy-Authorization', ''))
        return control, dns, host, port

    def _still_allowed(self, original):
        control, connected, _ = self.server.gateway.context()
        return (connected and control.get('desired') and control.get('generation') == original.get('generation')
                and control.get('origin') == original.get('origin') and control.get('token') == original.get('token'))

    def do_CONNECT(self):
        try:
            control, dns, host, port = self._context()
        except PermissionError:
            self._error(403)
            return
        started = False
        try:
            with network.connect(host, port, dns) as upstream:
                if not self._still_allowed(control):
                    self._error(503)
                    return
                self.send_response(200, 'Connection Established')
                self.end_headers()
                self.wfile.flush()
                started = True
                while self._still_allowed(control):
                    ready, _, _ = select.select([self.connection, upstream], [], [], 0.5)
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        destination = upstream if source is self.connection else self.connection
                        destination.sendall(data)
        except OSError:
            if not started:
                self._error(502)
        finally:
            self.close_connection = True

    def _http(self):
        try:
            control, dns, host, port = self._context()
        except PermissionError:
            self._error(403)
            return
        lengths = self.headers.get_all('Content-Length', [])
        if self.headers.get('Transfer-Encoding') or len(lengths) > 1:
            self._error(400)
            return
        try:
            length = int(lengths[0]) if lengths else 0
            if not 0 <= length <= 32 * 1024 * 1024:
                raise ValueError()
        except ValueError:
            self._error(413)
            return
        connection, started = HTTPConnection(host, port), False
        try:
            body = self.rfile.read(length) if length else None
            if body is not None and len(body) != length:
                self._error(400)
                return
            connection.sock = network.connect(host, port, dns)
            if not self._still_allowed(control):
                self._error(503)
                return
            parsed = urlsplit(self.path)
            path = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
            hop = {'proxy-authorization', 'proxy-connection', 'connection', 'keep-alive', 'te', 'trailer', 'transfer-encoding', 'upgrade', 'host', 'content-length'}
            hop.update(x.strip().lower() for x in self.headers.get('Connection', '').split(','))
            headers = {k: v for k, v in self.headers.items() if k.lower() not in hop}
            headers['Connection'] = 'close'
            connection.request(self.command, path, body=body, headers=headers)
            response = connection.getresponse()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in {'connection', 'transfer-encoding', 'proxy-authenticate', 'keep-alive'}:
                    self.send_header(key, value)
            self.send_header('Connection', 'close')
            self.end_headers()
            started = True
            while self._still_allowed(control):
                data = response.read1(65536)
                if not data:
                    break
                self.wfile.write(data)
                self.wfile.flush()
        except (OSError, ValueError):
            if not started:
                self._error(502)
        finally:
            connection.close()
            self.close_connection = True

    do_GET = do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _http
