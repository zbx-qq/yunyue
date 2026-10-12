import base64
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from webhook_server import create_app


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.database = self.directory / "messages.sqlite3"
        self.token = "test-only-not-a-real-token-0123456789"
        self.aes_key = b"0123456789abcdef0123456789abcdef"
        (self.directory / "调用密钥.txt").write_text(self.token, encoding="utf-8")
        (self.directory / "AES密钥.txt").write_bytes(self.aes_key)
        self.settings("cloudflare")
        self.whitelist("203.0.113.10\n")
        self.app = create_app(self.directory, self.database)
        self.client = self.app.test_client()
        self.headers = {"CF-Connecting-IP": "203.0.113.10",
                        "Host": "service.example.test",
                        "Authorization": "Bearer " + self.token}
        self.payload = {"request_id": "sample-001", "event": "message", "data": {"text": "中文"}}

    def tearDown(self):
        self.temporary.cleanup()

    def settings(self, provider, whitelist_enabled=None):
        settings = {"tunnel_provider": provider,
                    "approval_queue_enabled": False,
                    "public_base_url": "https://service.example.test",
                    "temporary_base_url": "https://service.example.test"}
        if whitelist_enabled is not None:
            settings["ip_whitelist_enabled"] = whitelist_enabled
        (self.directory / "服务配置.json").write_text(
            json.dumps(settings), encoding="utf-8")

    def whitelist(self, value):
        (self.directory / "访问白名单.txt").write_text(value, encoding="utf-8")

    def post(self, payload=None, headers=None):
        return self.client.post("/api/push", json=payload or self.payload,
                                headers=headers or self.headers)

    def count(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute("SELECT count(*) FROM messages").fetchone()[0]

    def encrypted(self, payload=None, raw=None, iv=bytes(range(12))):
        if raw is None:
            raw = json.dumps(self.payload if payload is None else payload, ensure_ascii=False).encode("utf-8")
        # 独立使用低层 GCM API 生成与 PHP OPENSSL_RAW_DATA 相同的包装。
        encryptor = Cipher(algorithms.AES(self.aes_key), modes.GCM(iv)).encryptor()
        encryptor.authenticate_additional_data(b"")
        ciphertext = encryptor.update(raw) + encryptor.finalize()
        return {"data": base64.b64encode(iv + ciphertext + encryptor.tag).decode("ascii")}

    def test_encrypted_payload_saved_as_decoded_json(self):
        self.payload["data"].update(id=230, environment_id="", bm_code="1157389383522590")
        response = self.post(self.encrypted())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["request_id"], self.payload["request_id"])
        with closing(sqlite3.connect(self.database)) as connection:
            saved = json.loads(connection.execute("SELECT payload FROM messages").fetchone()[0])
        self.assertEqual(saved, self.payload)

    def test_deduplication_uses_plaintext_across_iv_and_plain_requests(self):
        first = self.post(self.encrypted())
        second = self.post(self.encrypted(iv=b"x" * 12))
        third = self.post()
        self.assertEqual([first.status_code, second.status_code, third.status_code], [200, 200, 200])
        self.assertFalse(first.json["duplicate"])
        self.assertTrue(second.json["duplicate"])
        self.assertTrue(third.json["duplicate"])
        self.assertEqual(first.json["receipt_id"], second.json["receipt_id"])
        self.assertEqual(self.count(), 1)
        self.payload["data"]["text"] = "changed"
        self.assertEqual(self.post(self.encrypted()).status_code, 409)

    def test_ciphertext_base64_and_minimum_length_validation(self):
        for encoded in ["", "not-base64!", "中文", "YQ==", base64.b64encode(b"a" * 33).decode(),
                        self.encrypted()["data"] + "\n"]:
            response = self.post({"data": encoded})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], "invalid_encrypted_payload")
        self.assertEqual(self.count(), 0)

    def test_invalid_utf8_and_json_not_saved(self):
        inputs = [self.encrypted(raw=raw) for raw in [b"", b"\xff", b"{",
                    b'{"request_id":"a","request_id":"b","data":{}}',
                    b'{"request_id":"a","data":{"x":NaN}}']]
        for body in inputs:
            response = self.post(body)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], "invalid_encrypted_payload")
        self.assertEqual(self.count(), 0)

    def test_gcm_tampered_iv_ciphertext_and_tag_are_rejected_before_json_parse(self):
        original = base64.b64decode(self.encrypted()["data"])
        for index in [0, 11, 12, len(original) - 17, len(original) - 16, len(original) - 1]:
            with self.subTest(index=index):
                packed = bytearray(original)
                packed[index] ^= 1
                with patch("webhook_server.json.loads", wraps=json.loads) as parse:
                    response = self.post({"data": base64.b64encode(packed).decode()})
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json["code"], "invalid_encrypted_payload")
                    # 允许配置和外层 JSON 解析；不得解析未认证的业务明文。
                    for call in parse.call_args_list:
                        raw = call.args[0]
                        if isinstance(raw, (bytes, bytearray)):
                            raw = raw.decode("utf-8", errors="replace")
                        self.assertNotIn('"sample-001"', raw)
        self.assertEqual(self.count(), 0)

    def test_gcm_rejects_wrong_tag_length_order_and_nonempty_aad(self):
        raw = json.dumps(self.payload).encode()
        iv = bytes(range(12))
        packed = base64.b64decode(self.encrypted()["data"])
        encryptor = Cipher(algorithms.AES(self.aes_key), modes.GCM(iv)).encryptor()
        encryptor.authenticate_additional_data(b"unexpected-aad")
        ciphertext = encryptor.update(raw) + encryptor.finalize()
        invalid = [packed[:-1], packed + b"x", packed[:12] + packed[-16:] + packed[12:-16],
                   iv + ciphertext + encryptor.tag,
                   base64.b64decode(self.encrypted(iv=bytes(range(16)))["data"])]
        for value in invalid:
            response = self.post({"data": base64.b64encode(value).decode()})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], "invalid_encrypted_payload")
        self.assertEqual(self.count(), 0)

    def test_legacy_cbc_payload_is_rejected(self):
        iv = bytes(range(16))
        padder = padding.PKCS7(128).padder()
        padded = padder.update(json.dumps(self.payload).encode()) + padder.finalize()
        encryptor = Cipher(algorithms.AES(self.aes_key), modes.CBC(iv)).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        response = self.post({"data": base64.b64encode(iv + ciphertext).decode()})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["code"], "invalid_encrypted_payload")
        self.assertEqual(self.count(), 0)

    def test_encrypted_envelope_and_decoded_field_validation(self):
        for body in [{**self.encrypted(), "request_id": "outside"},
                     self.encrypted(payload=[]),
                     self.encrypted(payload={"data": {}}),
                     self.encrypted(payload={"request_id": "a", "data": [], "event": "message"}),
                     self.encrypted(raw=b'{"request_id":"a","data":{"x":1e9999}}')]:
            self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(self.count(), 0)

    def test_missing_or_invalid_aes_key_fails_closed(self):
        body = self.encrypted()
        (self.directory / "AES密钥.txt").unlink()
        self.assertEqual(self.post(body).status_code, 503)
        for value in ["short", "汉" * 32]:
            (self.directory / "AES密钥.txt").write_text(value, encoding="utf-8")
            response = self.post(body)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json["code"], "encryption_config_error")
        self.assertEqual(self.count(), 0)

    def test_authentication_precedes_decryption(self):
        with patch("shared.webhook_access.decrypt_payload") as decrypt:
            self.assertEqual(self.post(self.encrypted(), headers={**self.headers, "Authorization": "Bearer invalid"}).status_code, 401)
            decrypt.assert_not_called()
        self.assertEqual(self.count(), 0)

    def test_error_log_contains_complete_encrypted_and_decoded_json_without_credentials(self):
        body = self.encrypted(payload={"data": {}})
        with self.assertLogs("webhook", level="INFO") as captured:
            response = self.post(body)
        self.assertEqual(response.status_code, 400)
        logs = '\n'.join(captured.output)
        self.assertIn('code=invalid_request_id', logs)
        self.assertIn(response.json['message'], logs)
        audit = json.loads(next(record.message.split('push_json=',1)[1] for record in captured.records if 'push_json=' in record.message))
        self.assertEqual(json.loads(audit['body_raw']),body)
        self.assertEqual(audit['payload_json'],{'data': {}})
        self.assertEqual(audit['json_source'],'decrypted')
        for private in (self.token, self.aes_key.decode()):
            self.assertNotIn(private, logs)

    def test_success_log_contains_complete_plain_json(self):
        self.payload['data']['extra'] = {'list': [1,2,{'email':'target@example.test'}], 'text':'完整内容\n下一行'}
        with self.assertLogs('webhook',level='INFO') as captured:
            response=self.post()
        self.assertEqual(response.status_code,200)
        audit=json.loads(next(record.message.split('push_json=',1)[1] for record in captured.records if 'push_json=' in record.message))
        self.assertEqual(json.loads(audit['body_raw']),self.payload)
        self.assertEqual(audit['payload_json'],self.payload)
        self.assertEqual(audit['status'],200)

    def test_invalid_unicode_json_does_not_break_log_encoding(self):
        raw='{"request_id":"bad-unicode","data":{"text":"\\ud800"}}'
        with self.assertLogs('webhook',level='INFO') as captured:
            response=self.client.post('/api/push',data=raw,content_type='application/json',headers=self.headers)
        self.assertEqual(response.status_code,400)
        line=next(record.message for record in captured.records if 'push_json=' in record.message)
        line.encode('utf-8')
        self.assertEqual(json.loads(line.split('push_json=',1)[1])['body_raw'],raw)

    def test_invalid_ciphertext_and_malformed_json_keep_original_body(self):
        for raw,code in [('{"data":"invalid-ciphertext!"}','invalid_encrypted_payload'), ('{"bad":','invalid_json')]:
            with self.assertLogs('webhook',level='INFO') as captured:
                response=self.client.post('/api/push',data=raw,content_type='application/json',headers=self.headers)
            self.assertEqual(response.json['code'],code)
            audit=json.loads(next(record.message.split('push_json=',1)[1] for record in captured.records if 'push_json=' in record.message))
            self.assertEqual(audit['body_raw'],raw)
            self.assertIsNone(audit['payload_json'])

    def test_failed_task_log_contains_full_decrypted_business_data(self):
        settings=json.loads((self.directory/'服务配置.json').read_text())
        settings['approval_queue_enabled']=True
        (self.directory/'服务配置.json').write_text(json.dumps(settings))
        payload={'request_id':'bad-env','data':{'id':35061,'environment_id':'','bm_code':'123456','temp_email':'target@example.test','extra':'保留全部字段'}}
        with self.assertLogs('webhook',level='INFO') as captured:
            response=self.post(self.encrypted(payload))
        self.assertEqual(response.json['code'],'invalid_task')
        audit=json.loads(next(record.message.split('push_json=',1)[1] for record in captured.records if 'push_json=' in record.message))
        self.assertEqual(audit['payload_json']['data'],payload['data'])
        self.assertEqual(self.count(),0)

    def test_authentication_error_log_does_not_contain_supplied_token(self):
        supplied = 'private-fake-credential-not-for-log'
        with self.assertLogs("webhook", level="INFO") as captured:
            response = self.post(headers={**self.headers, "Authorization": "Bearer " + supplied})
        self.assertEqual(response.status_code, 401)
        logs = '\n'.join(captured.output)
        self.assertIn('code=unauthorized', logs)
        self.assertNotIn(supplied, logs)

    def test_live_aes_key_rotation(self):
        old_body = self.encrypted()
        self.aes_key = b"abcdef0123456789abcdef0123456789"
        (self.directory / "AES密钥.txt").write_bytes(self.aes_key)
        self.assertEqual(self.post(old_body).status_code, 400)
        self.assertEqual(self.post(self.encrypted()).status_code, 200)

    def test_concurrent_encrypted_pushes_all_saved(self):
        bodies = [self.encrypted(payload={**self.payload, "request_id": f"batch-{index}"},
                                 iv=index.to_bytes(12, "big")) for index in range(12)]
        def send(body):
            return self.app.test_client().post("/api/push", json=body, headers=self.headers)
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(send, bodies))
        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertEqual(self.count(), 12)

    def test_receive_persist_and_idempotency(self):
        first = self.post()
        second = self.post()
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.json["duplicate"])
        self.assertTrue(second.json["duplicate"])
        self.assertEqual(first.json["receipt_id"], second.json["receipt_id"])
        self.assertEqual(self.count(), 1)
        self.assertEqual(create_app(self.directory, self.database).test_client().post(
            "/api/push", json=self.payload, headers=self.headers).json["receipt_id"], first.json["receipt_id"])

    def test_conflict(self):
        self.post()
        self.payload["data"]["text"] = "different"
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.count(), 1)

    def test_default_event(self):
        self.payload.pop("event")
        self.assertEqual(self.post().status_code, 200)
        self.payload["event"] = "message"
        self.assertTrue(self.post().json["duplicate"])

    def test_empty_whitelist_denies_everything(self):
        self.whitelist("# empty\n")
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.client.get("/health", headers=self.headers).status_code, 403)
        self.assertEqual(self.count(), 0)

    def test_live_whitelist_reload(self):
        self.whitelist("198.51.100.10\n")
        self.assertEqual(self.post().status_code, 403)
        self.whitelist("203.0.113.0/24\n")
        self.assertEqual(self.post().status_code, 200)

    def test_disabled_whitelist_accepts_other_ip_with_valid_token(self):
        self.settings("cloudflare", False)
        headers = {**self.headers, "CF-Connecting-IP": "198.51.100.42"}
        self.assertEqual(self.post(headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/health", headers=headers).status_code, 200)

    def test_disabled_whitelist_still_requires_token(self):
        self.settings("cloudflare", False)
        headers = {"Host": "service.example.test", "CF-Connecting-IP": "198.51.100.42"}
        self.assertEqual(self.post(headers=headers).status_code, 401)
        self.assertEqual(self.post(headers={**headers, "Authorization": "Bearer wrong"}).status_code, 401)
        self.assertEqual(self.count(), 0)

    def test_disabled_whitelist_ignores_missing_or_invalid_list(self):
        self.settings("cloudflare", False)
        self.whitelist("invalid-ip\n")
        self.assertEqual(self.post().status_code, 200)
        (self.directory / "访问白名单.txt").unlink()
        self.assertEqual(self.post().status_code, 200)

    def test_whitelist_toggle_reloads_and_preserves_list(self):
        headers = {**self.headers, "CF-Connecting-IP": "198.51.100.42"}
        self.settings("cloudflare", False)
        self.assertEqual(self.post(headers=headers).status_code, 200)
        self.settings("cloudflare", True)
        self.assertEqual(self.post(headers=headers).status_code, 403)
        self.assertEqual((self.directory / "访问白名单.txt").read_text(encoding="utf-8"), "203.0.113.10\n")

    def test_invalid_whitelist_switch_fails_closed(self):
        for value in ["false", 0, [], {}]:
            self.settings("cloudflare", value)
            self.assertEqual(self.post().status_code, 503)

    def test_missing_invalid_whitelist_fails_closed(self):
        self.whitelist("not-an-ip\n")
        self.assertEqual(self.post().status_code, 503)
        (self.directory / "访问白名单.txt").unlink()
        self.assertEqual(self.post().status_code, 503)

    def test_missing_bad_rotated_token(self):
        self.assertEqual(self.post(headers={"Host": "service.example.test", "CF-Connecting-IP": "203.0.113.10"}).status_code, 401)
        self.assertEqual(self.post(headers={**self.headers, "Authorization": "Bearer bad"}).status_code, 401)
        (self.directory / "调用密钥.txt").write_text("new-test-token-01234567890123456789", encoding="utf-8")
        self.assertEqual(self.post().status_code, 401)

    def test_requires_trusted_proxy_and_real_ip(self):
        self.assertEqual(self.post(headers={"Authorization": "Bearer " + self.token}).status_code, 403)
        response = self.client.post("/api/push", json=self.payload, headers=self.headers,
                                    environ_overrides={"REMOTE_ADDR": "203.0.113.10"})
        self.assertEqual(response.status_code, 403)

    def test_wrong_host_cannot_use_forwarded_headers(self):
        headers = {**self.headers, "Host": "old-tunnel.trycloudflare.com",
                   "X-Forwarded-For": "203.0.113.10"}
        self.assertEqual(self.post(headers=headers).status_code, 403)

    def test_cloudflare_ignores_other_forwarded_headers(self):
        headers = {**self.headers, "CF-Connecting-IP": "198.51.100.1",
                   "CF-Connecting-IPv6": "203.0.113.10", "X-Forwarded-For": "203.0.113.10"}
        self.assertEqual(self.post(headers=headers).status_code, 403)

    def test_unsupported_provider_fails_closed(self):
        self.settings("unsupported")
        self.assertEqual(self.post().status_code, 503)

    def test_ipv6_and_mapped_ipv4(self):
        self.whitelist("2001:db8::/32\n")
        self.assertEqual(self.post(headers={**self.headers, "CF-Connecting-IP": "2001:db8::1"}).status_code, 200)
        self.whitelist("203.0.113.10\n")
        self.assertEqual(self.post(headers={**self.headers, "CF-Connecting-IP": "::ffff:203.0.113.10"}).status_code, 200)

    def test_invalid_json_duplicate_fields_and_nonfinite(self):
        for raw in [b"{", b'{"request_id":"a","request_id":"b","data":{}}',
                    b'{"request_id":"a","data":{"x":NaN}}',
                    b'{"request_id":"a","data":{"x":1e9999}}']:
            response = self.client.post("/api/push", data=raw,
                                        content_type="application/json", headers=self.headers)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.count(), 0)

    def test_payload_validation(self):
        for payload in [{"request_id": 10, "data": {}}, {"request_id": "a", "data": []},
                        {"request_id": "a", "data": {}, "event": "invalid event"},
                        {"request_id": "a", "data": {}, "sent_at": "2026-10-07T10:00:00"},
                        {"request_id": "a", "data": {}, "other": 1}]:
            self.assertEqual(self.post(payload=payload).status_code, 400)
        self.payload["sent_at"] = "2026-10-07T19:00:00+08:00"
        self.assertEqual(self.post().status_code, 200)

    def test_methods_type_and_size(self):
        self.assertEqual(self.client.get("/api/push", headers=self.headers).status_code, 405)
        self.assertEqual(self.client.get("/", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.post("/api/push", data="x", headers=self.headers).status_code, 415)
        response = self.client.post("/api/push", data=b" " * (1024 * 1024 + 1),
                                    content_type="application/json", headers=self.headers)
        self.assertEqual(response.status_code, 413)

    def test_storage_failure_cannot_report_success(self):
        with patch("webhook_server.save_message", side_effect=sqlite3.OperationalError("disk error")):
            self.assertEqual(self.post().status_code, 500)
        self.assertEqual(self.count(), 0)

    def test_concurrent_duplicate_saved_once(self):
        def send(_):
            return self.app.test_client().post("/api/push", json=self.payload, headers=self.headers)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(send, range(12)))
        self.assertTrue(all(result.status_code == 200 for result in results))
        self.assertEqual(sum(not result.json["duplicate"] for result in results), 1)
        self.assertEqual(self.count(), 1)


if __name__ == "__main__":
    unittest.main()
