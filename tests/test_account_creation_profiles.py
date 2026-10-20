import unittest
import copy
import io
from unittest.mock import MagicMock, patch
from contextlib import nullcontext

import requests

from account_creation import profiles

from account_creation.profiles import (
    AdsPowerProfileClient, ProfileSpec, Socks5Proxy,
    ProfileValidationError, ProfileCreationError, ProfileCreationUncertain,
)


class ProfileCreationTests(unittest.TestCase):
    def setUp(self):
        slot = patch.object(AdsPowerProfileClient, 'api_slot', side_effect=nullcontext)
        slot.start()
        self.addCleanup(slot.stop)
        self.spec = ProfileSpec(
            proxy=Socks5Proxy("192.0.2.10", 1080, "fake-user", "fake-proxy-password"),
            remark="example@example.test|fake-mail-password", group_id="12",
        )
        self.client = AdsPowerProfileClient(api_key="fake-api-key")

    def response(self, body, status=200):
        return MagicMock(status_code=status, json=MagicMock(return_value=body))

    def test_create_submits_only_one_create_request_and_returns_exact_id(self):
        with patch("account_creation.profiles.requests.post", return_value=self.response(
                {"code": 0, "data": {"id": "new-environment"}})) as post:
            result = self.client.create_profile(self.spec)
        self.assertEqual(result.environment_id, "new-environment")
        post.assert_called_once()
        self.assertEqual(post.call_args.args, ("http://local.adspower.net:50325/api/v1/user/create",))
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer fake-api-key"})
        self.assertEqual(kwargs["timeout"], (10, 60))
        self.assertFalse(kwargs["allow_redirects"])
        payload = kwargs["json"]
        self.assertEqual(payload["name"], "new")
        self.assertEqual(payload["group_id"], "12")
        self.assertEqual(payload["remark"], self.spec.remark)
        self.assertEqual(payload["user_proxy_config"], {
            "proxy_soft": "other", "proxy_type": "socks5", "proxy_host": "192.0.2.10",
            "proxy_port": "1080", "proxy_user": "fake-user", "proxy_password": "fake-proxy-password",
        })
        self.assertEqual(payload["fingerprint_config"]["browser_kernel_config"]["type"], "chrome")
        self.assertEqual(payload["fingerprint_config"]["screen_resolution"], "1920_1080")
        self.assertNotIn("user_id", payload)
        self.assertNotIn("cookie", payload)

    def test_invalid_input_never_sends_request(self):
        invalid = [
            ProfileSpec(Socks5Proxy("192.0.2.1", port)) for port in (True, "1080", 0, 65536)
        ] + [
            ProfileSpec(Socks5Proxy("socks5://fake:secret@192.0.2.1", 1080)),
            ProfileSpec(Socks5Proxy("192.0.2.1", 1080, "user", "")),
            ProfileSpec(self.spec.proxy, name=" "), ProfileSpec(self.spec.proxy, name="x" * 101),
            ProfileSpec(self.spec.proxy, group_id="wrong"), ProfileSpec(self.spec.proxy, remark=None),
            ProfileSpec(None), {},
        ]
        with patch("account_creation.profiles.requests.post") as post:
            for spec in invalid:
                with self.subTest(spec=spec), self.assertRaises(ProfileValidationError):
                    self.client.create_profile(spec)
        post.assert_not_called()

    def test_timeout_is_uncertain_and_does_not_retry_or_echo_secret(self):
        with patch("account_creation.profiles.requests.post", side_effect=requests.Timeout(
                "fake-proxy-password")) as post:
            with self.assertRaises(ProfileCreationUncertain) as caught:
                self.client.create_profile(self.spec)
        post.assert_called_once()
        self.assertNotIn("fake-proxy-password", str(caught.exception))

    def test_http_failures_and_redirects_are_uncertain_without_retry(self):
        for status in (301, 401, 500):
            with self.subTest(status=status), patch("account_creation.profiles.requests.post",
                    return_value=self.response({}, status)) as post:
                with self.assertRaises(ProfileCreationUncertain):
                    self.client.create_profile(self.spec)
                post.assert_called_once()

    def test_invalid_json_is_uncertain(self):
        response = self.response({})
        response.json.side_effect = ValueError("fake-mail-password")
        with patch("account_creation.profiles.requests.post", return_value=response):
            with self.assertRaises(ProfileCreationUncertain) as caught:
                self.client.create_profile(self.spec)
        self.assertNotIn("fake-mail-password", str(caught.exception))

    def test_incomplete_success_is_uncertain(self):
        for body in ([], {}, {"code": False}, {"code": "0"}, {"code": 0},
                     {"code": 0, "data": {}}, {"code": 0, "data": {"id": " "}}):
            with self.subTest(body=body), patch("account_creation.profiles.requests.post",
                    return_value=self.response(body)) as post:
                with self.assertRaises(ProfileCreationUncertain):
                    self.client.create_profile(self.spec)
                post.assert_called_once()

    def test_api_rejection_does_not_echo_original_message(self):
        with patch("account_creation.profiles.requests.post", return_value=self.response(
                {"code": -1, "msg": "fake-mail-password"})):
            with self.assertRaises(ProfileCreationError) as caught:
                self.client.create_profile(self.spec)
        self.assertIn("code=-1", str(caught.exception))
        self.assertNotIn("fake-mail-password", str(caught.exception))

    def test_credential_representations_are_hidden(self):
        self.assertNotIn("fake-proxy-password", repr(self.spec.proxy))
        self.assertNotIn("fake-mail-password", repr(self.spec))
        self.assertNotIn("fake-api-key", repr(self.client))

    def test_no_auth_proxy_and_ungrouped_profile_are_supported(self):
        payload = ProfileSpec(Socks5Proxy("proxy.example.test", 1080)).to_payload()
        self.assertEqual(payload["group_id"], "0")
        self.assertEqual(payload["user_proxy_config"]["proxy_user"], "")
        self.assertEqual(payload["user_proxy_config"]["proxy_password"], "")

    def test_base_url_and_api_key_validation(self):
        for url in ("ftp://localhost", "http://user:secret@localhost:50325", "http://localhost/path",
                    "http://localhost?token=secret", "http://localhost:bad", "http://localhost:0"):
            with self.subTest(url=url), self.assertRaises(ProfileValidationError):
                AdsPowerProfileClient(url, api_key="")
        with self.assertRaises(ProfileValidationError):
            AdsPowerProfileClient(api_key="secret\r\nheader")

    def test_external_api_key_and_base_url_are_supported(self):
        with patch.dict("os.environ", {"ADSPOWER_API_KEY": "fake-external-key"}):
            client = AdsPowerProfileClient("http://127.0.0.1:50325/")
        with patch("account_creation.profiles.requests.post", return_value=self.response(
                {"code": 0, "data": {"id": "new-env"}})) as post:
            client.create_profile(self.spec)
        self.assertEqual(post.call_args.args[0], "http://127.0.0.1:50325/api/v1/user/create")
        self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer fake-external-key"})


class ProfileConfigTests(unittest.TestCase):
    def setUp(self):
        slot = patch.object(AdsPowerProfileClient, 'api_slot', side_effect=nullcontext)
        slot.start()
        self.addCleanup(slot.stop)
        self.config = {
            "name": "test-environment", "group_id": "12",
            "remark": "example@example.test|fake-mail-password",
            "proxy": {
                "host": "192.0.2.10", "port": 1080,
                "username": "fake-user", "password": "fake-proxy-password",
            },
        }
        self.response = MagicMock(status_code=200)
        self.response.json.return_value = {"code": 0, "data": {"id": "created-environment"}}

    def test_mapping_adapter_preserves_credentials_and_does_not_mutate_or_connect(self):
        original = copy.deepcopy(self.config)
        with patch("account_creation.profiles.requests.post") as post:
            spec = profiles.profile_spec_from_mapping(self.config)
        post.assert_not_called()
        self.assertEqual(self.config, original)
        self.assertEqual(spec.name, "test-environment")
        self.assertEqual(spec.group_id, "12")
        self.assertEqual(spec.remark, self.config["remark"])
        self.assertEqual(spec.proxy.password, "fake-proxy-password")

    def test_external_mapping_overrides_temporary_source(self):
        with patch.object(profiles, "PROFILE_CONFIG", {}), patch(
                "account_creation.profiles.requests.post", return_value=self.response) as post:
            result = profiles.create_profile_from_config(self.config, api_key="")
        post.assert_called_once()
        self.assertEqual(result.environment_id, "created-environment")
        self.assertEqual(post.call_args.kwargs["json"]["name"], "test-environment")

    def test_separate_email_password_is_combined_only_in_adspower_remark(self):
        config = {**self.config, "remark": " example@example.test ", "email_password": "fake-mail-password"}
        original = copy.deepcopy(config)
        with patch("account_creation.profiles.requests.post", return_value=self.response) as post:
            profiles.create_profile_from_config(config, api_key="")
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["remark"], "example@example.test|fake-mail-password")
        self.assertNotIn("email_password", payload)
        self.assertNotIn("password", payload)
        self.assertEqual(payload["user_proxy_config"]["proxy_password"], "fake-proxy-password")
        self.assertEqual(config, original)
        post.assert_called_once()

    def test_empty_or_invalid_email_password_rejects_before_request(self):
        with patch("account_creation.profiles.requests.post") as post:
            for password in ("", " ", None, 123):
                config = {**self.config, "remark": "example@example.test", "email_password": password}
                with self.subTest(password=password), self.assertRaises(ProfileValidationError):
                    profiles.create_profile_from_config(config)
        post.assert_not_called()

    def test_separate_email_password_requires_email_only_remark(self):
        with patch("account_creation.profiles.requests.post") as post:
            for remark in ("", " ", "example@example.test|old-password"):
                config = {**self.config, "remark": remark, "email_password": "fake-mail-password"}
                with self.subTest(remark=remark), self.assertRaises(ProfileValidationError):
                    profiles.create_profile_from_config(config)
        post.assert_not_called()

    def test_email_password_is_preserved_and_hidden_in_cli_output(self):
        password = " fake-mail-password@:# "
        config = {**self.config, "remark": "example@example.test", "email_password": password}
        spec = profiles.profile_spec_from_mapping(config)
        self.assertEqual(spec.remark, "example@example.test|" + password)
        self.assertNotIn(password, repr(spec))
        output = io.StringIO()
        with patch.object(profiles, "PROFILE_CONFIG", config), patch("sys.stdout", output), patch(
                "account_creation.profiles.requests.post") as post:
            self.assertEqual(profiles.main([]), 0)
        post.assert_not_called()
        self.assertNotIn(password, output.getvalue())

    def test_no_config_argument_reads_temporary_source(self):
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch(
                "account_creation.profiles.requests.post", return_value=self.response) as post:
            result = profiles.create_profile_from_config(api_key="")
        self.assertEqual(result.environment_id, "created-environment")
        self.assertEqual(post.call_args.kwargs["json"]["remark"], self.config["remark"])

    def test_malformed_or_misspelled_mapping_is_rejected_before_network(self):
        configs = [None, [], {}, {"proxy": "invalid"}, {"proxy": {}},
                   {**self.config, "group_name": "typo"},
                   {**self.config, "proxy": {**self.config["proxy"], "user_name": "typo"}},
                   {**self.config, "proxy": {**self.config["proxy"], "port": "1080"}}]
        with patch("account_creation.profiles.requests.post") as post:
            for config in configs:
                with self.subTest(config=config), self.assertRaises(ProfileValidationError):
                    profiles.profile_spec_from_mapping(config)
        post.assert_not_called()

    def test_cli_default_only_validates_and_does_not_print_credentials(self):
        output = io.StringIO()
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch(
                "account_creation.profiles.requests.post") as post, patch("sys.stdout", output):
            self.assertEqual(profiles.main([]), 0)
        post.assert_not_called()
        self.assertIn("配置校验通过", output.getvalue())
        for secret in ("fake-mail-password", "fake-user", "fake-proxy-password"):
            self.assertNotIn(secret, output.getvalue())

    def test_cli_explicit_create_submits_once_and_prints_only_result(self):
        output = io.StringIO()
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch(
                "account_creation.profiles.requests.post", return_value=self.response) as post, patch(
                "sys.stdout", output):
            self.assertEqual(profiles.main(["--create", "--base-url", "http://127.0.0.1:50325"]), 0)
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "http://127.0.0.1:50325/api/v1/user/create")
        self.assertIn("environment_id=created-environment", output.getvalue())
        self.assertNotIn("fake-mail-password", output.getvalue())
        self.assertNotIn("fake-proxy-password", output.getvalue())

    def test_cli_incomplete_config_never_creates(self):
        output = io.StringIO()
        config = {**self.config, "proxy": {**self.config["proxy"], "host": ""}}
        with patch.object(profiles, "PROFILE_CONFIG", config), patch(
                "account_creation.profiles.requests.post") as post, patch("sys.stdout", output):
            self.assertEqual(profiles.main(["--create"]), 2)
        post.assert_not_called()
        self.assertIn("配置校验失败", output.getvalue())

    def test_cli_uncertain_creation_stops_with_review_status(self):
        output = io.StringIO()
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch(
                "account_creation.profiles.requests.post", side_effect=requests.Timeout(
                    "fake-proxy-password")) as post, patch("sys.stdout", output):
            self.assertEqual(profiles.main(["--create"]), 3)
        post.assert_called_once()
        self.assertIn("需要核查", output.getvalue())
        self.assertNotIn("fake-proxy-password", output.getvalue())

    def test_cli_explicit_rejection_has_distinct_exit_code(self):
        output = io.StringIO()
        self.response.json.return_value = {"code": -1, "msg": "fake-mail-password"}
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch(
                "account_creation.profiles.requests.post", return_value=self.response), patch("sys.stdout", output):
            self.assertEqual(profiles.main(["--create"]), 1)
        self.assertIn("code=-1", output.getvalue())
        self.assertNotIn("fake-mail-password", output.getvalue())


class ProxyNetworkTests(unittest.TestCase):
    def setUp(self):
        self.proxy = Socks5Proxy("192.0.2.10", 1080, "fake-user", "fake-password")
        self.config = {"proxy": {"host": "192.0.2.10", "port": 1080,
                                  "username": "fake-user", "password": "fake-password"}}
        self.body = {
            "success": True, "ip": "198.51.100.5", "country": "Example country",
            "region": "Example region", "city": "Example city", "postal": "12345",
            "latitude": 33.7, "longitude": -84.3,
        }
        self.session = MagicMock()
        self.response = MagicMock(status_code=200)
        self.response.json.return_value = self.body
        self.session.get.return_value = self.response
        self.session.__enter__.return_value = self.session
        self.session_patch = patch("account_creation.profiles.requests.Session", return_value=self.session)
        self.session_factory = self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        post_patch = patch("account_creation.profiles.requests.post")
        self.post = post_patch.start()
        self.addCleanup(post_patch.stop)

    def test_request_uses_only_configured_proxy_with_remote_dns_and_tls(self):
        result = profiles.check_proxy_network(self.proxy)
        self.session.get.assert_called_once()
        self.assertFalse(self.session.trust_env)
        self.assertEqual(self.session.get.call_args.args, ("https://ipwho.is/",))
        kwargs = self.session.get.call_args.kwargs
        proxy_url = "socks5h://fake-user:fake-password@192.0.2.10:1080"
        self.assertEqual(kwargs["proxies"], {"http": proxy_url, "https": proxy_url})
        self.assertEqual(kwargs["timeout"], (10, 20))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["verify"])
        self.assertEqual(result.exit_ip, "198.51.100.5")
        self.assertEqual(result.city, "Example city")
        self.assertEqual(result.longitude, -84.3)
        self.assertEqual(result.latitude, 33.7)
        self.assertGreaterEqual(result.elapsed_ms, 0)
        self.post.assert_not_called()

    def test_proxy_credentials_are_url_encoded(self):
        profiles.check_proxy_network(Socks5Proxy("192.0.2.10", 1080, "u@:/", "p#%:"))
        proxy_url = self.session.get.call_args.kwargs["proxies"]["https"]
        self.assertEqual(proxy_url, "socks5h://u%40%3A%2F:p%23%25%3A@192.0.2.10:1080")

    def test_ipv6_and_no_auth_proxy_are_supported(self):
        profiles.check_proxy_network(Socks5Proxy("2001:db8::1", 1080))
        self.assertEqual(self.session.get.call_args.kwargs["proxies"]["https"],
                         "socks5h://[2001:db8::1]:1080")

    def test_invalid_proxy_fails_before_network(self):
        for proxy in (None, Socks5Proxy("", 1080), Socks5Proxy("192.0.2.10:1080", 1080)):
            with self.subTest(proxy=proxy), self.assertRaises(ProfileValidationError):
                profiles.check_proxy_network(proxy)
        self.session_factory.assert_not_called()
        self.post.assert_not_called()

    def test_config_check_ignores_profile_fields_and_supports_external_source(self):
        config = {**self.config, "group_id": "a group name", "name": None, "email_password": ""}
        with patch.object(profiles, "PROFILE_CONFIG", {}):
            result = profiles.check_network_from_config(config)
        self.assertEqual(result.exit_ip, "198.51.100.5")
        self.post.assert_not_called()

    def test_network_failures_do_not_retry_fallback_or_echo_credentials(self):
        for error in (requests.Timeout("fake-password"), requests.ConnectionError("fake-password"),
                      requests.exceptions.InvalidSchema("fake-password")):
            self.session.get.reset_mock()
            self.session.get.side_effect = error
            with self.subTest(error=type(error).__name__), self.assertRaises(profiles.ProxyCheckError) as caught:
                profiles.check_proxy_network(self.proxy)
            self.assertNotIn("fake-password", str(caught.exception))
            self.session.get.assert_called_once()
        self.post.assert_not_called()

    def test_http_error_and_redirect_never_count_as_success(self):
        for status in (301, 429, 500):
            self.response.status_code = status
            with self.subTest(status=status), self.assertRaises(profiles.ProxyCheckError):
                profiles.check_proxy_network(self.proxy)
        self.post.assert_not_called()

    def test_invalid_json_and_invalid_exit_ip_do_not_count_as_success(self):
        self.response.json.side_effect = ValueError("fake-password")
        with self.assertRaises(profiles.ProxyCheckError) as caught:
            profiles.check_proxy_network(self.proxy)
        self.assertNotIn("fake-password", str(caught.exception))
        self.response.json.side_effect = None
        for body in ([], {"success": False, "message": "fake-password"},
                     {"success": True, "ip": "invalid"}, {"success": True},
                     {"success": True, "ip": 123}):
            self.response.json.return_value = body
            with self.subTest(body=body), self.assertRaises(profiles.ProxyCheckError) as caught:
                profiles.check_proxy_network(self.proxy)
            self.assertNotIn("fake-password", str(caught.exception))

    def test_missing_location_is_unknown_and_invalid_coordinates_are_not_used(self):
        self.response.json.return_value = {"success": True, "ip": "198.51.100.5",
                                          "latitude": 100, "longitude": "not-a-number"}
        result = profiles.check_proxy_network(self.proxy)
        self.assertEqual(result.city, "")
        self.assertIsNone(result.latitude)
        self.assertIsNone(result.longitude)

    def test_cli_network_check_does_not_access_adspower_or_create(self):
        output = io.StringIO()
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch.object(
                profiles, "AdsPowerProfileClient") as adspower, patch("sys.stdout", output):
            self.assertEqual(profiles.main(["--check-network"]), 0)
        adspower.assert_not_called()
        self.post.assert_not_called()
        self.assertIn("198.51.100.5", output.getvalue())
        self.assertIn("Example city", output.getvalue())
        self.assertNotIn("fake-password", output.getvalue())
        self.assertNotIn("fake-user", output.getvalue())

    def test_cli_detection_failure_has_exit_code_four_and_never_creates(self):
        output = io.StringIO()
        self.session.get.side_effect = requests.Timeout("fake-password")
        with patch.object(profiles, "PROFILE_CONFIG", self.config), patch("sys.stdout", output):
            self.assertEqual(profiles.main(["--check-network"]), 4)
        self.assertNotIn("fake-password", output.getvalue())
        self.assertNotIn("连接测试成功", output.getvalue())
        self.post.assert_not_called()

    def test_cli_network_check_and_create_cannot_be_combined(self):
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as caught:
            profiles.main(["--check-network", "--create"])
        self.assertEqual(caught.exception.code, 2)
        self.session_factory.assert_not_called()
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
