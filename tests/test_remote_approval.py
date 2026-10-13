"""Invitation SSH relay preserves the wire protocol and never routes billing remotely."""
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from task_queue.gateway import Gateway
from task_queue.remote_approval import RemoteApproval


class RemoteApprovalTests(unittest.TestCase):
    def setUp(self):
        captured = self.captured = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append((self.path, dict(self.headers), self.rfile.read(int(self.headers.get('Content-Length', 0)))))
                self.send_response(409)
                self.send_header('Content-Type', 'application/json')
                self.send_header('X-Receipt', 'fixture-receipt')
                self.end_headers()
                self.wfile.write(b'{"code":"request_id_conflict"}')

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.remote = RemoteApproval(f'http://127.0.0.1:{self.server.server_port}')

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def request(self, **changes):
        environ = dict(PATH_INFO='/api/push', QUERY_STRING='fixture=%2F', REQUEST_METHOD='POST',
                       HTTP_HOST='fixture.example', HTTP_AUTHORIZATION='Bearer fixture',
                       HTTP_CF_CONNECTING_IP='203.0.113.5', CONTENT_TYPE='application/json',
                       CONTENT_LENGTH='20', **{'wsgi.input': io.BytesIO(b'{"encrypted":"stub"}')})
        environ.update(changes)
        return environ

    def test_real_http_preserves_encrypted_body_auth_host_ip_query_and_response(self):
        start = Mock()
        result = self.remote(self.request(HTTP_CONNECTION='X-Hop', HTTP_X_HOP='remove'), start)
        self.assertEqual(result, [b'{"code":"request_id_conflict"}'])
        path, headers, body = self.captured[0]
        self.assertEqual(path, '/api/push?fixture=%2F')
        self.assertEqual(body, b'{"encrypted":"stub"}')
        lowered = {key.lower(): value for key, value in headers.items()}
        self.assertEqual(lowered['authorization'], 'Bearer fixture')
        self.assertEqual(lowered['host'], 'fixture.example')
        self.assertEqual(lowered['cf-connecting-ip'], '203.0.113.5')
        self.assertNotIn('x-hop', lowered)
        self.assertEqual(start.call_args.args[0], '409 Conflict')
        self.assertEqual(dict(start.call_args.args[1])['X-Receipt'], 'fixture-receipt')

    def test_unavailable_returns_retry_with_original_request_id_no_local_database(self):
        start = Mock()
        with patch('requests.Session.request', side_effect=__import__('requests').ConnectionError):
            result = self.remote(self.request(), start)
        self.assertEqual(start.call_args.args[0], '503 Service Unavailable')
        self.assertEqual(json.loads(result[0])['code'], 'invitation_unavailable')
        self.assertIn('request_id', json.loads(result[0])['message'])
        self.assertFalse(self.captured)

    def test_billing_bypasses_remote_service_including_health(self):
        remote = Mock(side_effect=AssertionError('billing sent to remote invitation'))
        billing = Mock(return_value=[b'billing'])
        gateway = Gateway(remote, billing)
        for path in ('/api/bind-card', '/api/card-check', '/api/bind-card/fixture', '/billing/health'):
            self.assertEqual(gateway(self.request(PATH_INFO=path), Mock()), [b'billing'])
        remote.assert_not_called()

    def test_invalid_and_oversize_body_is_rejected_before_transport(self):
        for length, status in (('invalid', '400'), ('-1', '413'), ('1048577', '413')):
            start = Mock()
            self.remote(self.request(CONTENT_LENGTH=length), start)
            self.assertTrue(start.call_args.args[0].startswith(status))
        self.assertFalse(self.captured)

    def test_only_loopback_ssh_endpoint_is_allowed(self):
        for url in ('https://127.0.0.1:8000', 'http://remote.example:8000', 'http://127.0.0.1',
                    'http://user:secret@127.0.0.1:8000', 'http://127.0.0.1:8000/path'):
            with self.assertRaises(ValueError):
                RemoteApproval(url)
