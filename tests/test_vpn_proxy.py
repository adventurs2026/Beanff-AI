import base64
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import socketserver
import threading
import unittest
from unittest.mock import patch

from app.vpn_gateway.proxy import ProxyServer


AUTH = 'Basic ' + base64.b64encode(b'vpn:test-private-token').decode()


class Gateway:
    connected = True
    control = {'desired': True, 'origin': 'http://model.internal:8181', 'token': 'test-private-token', 'generation': 1}

    def context(self):
        return self.control, self.connected, ['10.0.0.53']


class ProxyWireTests(unittest.TestCase):
    def start(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address

    def setUp(self):
        self.gateway = Gateway()
        self.gateway.control = dict(Gateway.control)
        self.proxy = self.start(ProxyServer(('127.0.0.1', 0), self.gateway))

    def test_http_forwards_model_body_and_host_without_proxy_credentials(self):
        captured = {}
        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                captured.update(path=self.path, headers=dict(self.headers), body=self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                self.wfile.write(b'2\r\n{}\r\n0\r\n\r\n')
        model = self.start(ThreadingHTTPServer(('127.0.0.1', 0), Model))
        # Only the OS tunnel dial is replaced: exercise HTTP parsing/forwarding
        # on real sockets, including request-body and chunked-response handling.
        with patch('app.vpn_gateway.network.connect', side_effect=lambda *args: socket.create_connection(model)):
            conn = HTTPConnection(*self.proxy, timeout=3)
            self.addCleanup(conn.close)
            conn.request('POST', 'http://model.internal:8181/v1/chat/completions', b'{"model":"private"}',
                         {'Proxy-Authorization': AUTH, 'Authorization': 'Bearer model-key', 'Host': 'evil.internal'})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), b'{}')
        self.assertEqual(captured['path'], '/v1/chat/completions')
        self.assertEqual(captured['body'], b'{"model":"private"}')
        self.assertEqual(captured['headers']['Host'], 'model.internal:8181')
        self.assertEqual(captured['headers']['Authorization'], 'Bearer model-key')
        self.assertNotIn('Proxy-Authorization', captured['headers'])

    def test_rejected_requests_never_dial_and_disconnect_closes_connect_tunnel(self):
        def forbidden(*args):
            raise AssertionError('Unauthorized request reached the network')
        with patch('app.vpn_gateway.network.connect', side_effect=forbidden):
            for auth, target, connected in [('', 'http://model.internal:8181/v1', True),
                                             (AUTH, 'http://evil.internal:8181/v1', True),
                                             (AUTH, 'http://model.internal:8181/v1', False)]:
                self.gateway.connected = connected
                conn = HTTPConnection(*self.proxy, timeout=3)
                conn.request('GET', target, headers={'Proxy-Authorization': auth})
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()
        self.gateway.connected = True
        self.gateway.control['origin'] = 'https://model.internal:8443'
        class Echo(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.sendall(self.request.recv(4096))
                self.request.recv(4096)
        upstream = self.start(socketserver.ThreadingTCPServer(('127.0.0.1', 0), Echo))
        with patch('app.vpn_gateway.network.connect', side_effect=lambda *args: socket.create_connection(upstream)):
            with socket.create_connection(self.proxy, timeout=3) as conn:
                conn.sendall(f'CONNECT model.internal:8443 HTTP/1.1\r\nHost: model.internal:8443\r\nProxy-Authorization: {AUTH}\r\n\r\n'.encode())
                received = b''
                while b'\r\n\r\n' not in received:
                    received += conn.recv(4096)
                self.assertTrue(received.startswith(b'HTTP/1.1 200'))
                conn.sendall(b'test TLS payload')
                self.assertEqual(conn.recv(4096), b'test TLS payload')
                self.gateway.connected = False
                self.assertEqual(conn.recv(4096), b'')


if __name__ == '__main__':
    unittest.main()
