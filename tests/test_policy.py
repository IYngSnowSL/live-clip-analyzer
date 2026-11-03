"""严格本地策略与请求边界（ADR-0008 / S1 / R22）。"""
from __future__ import annotations

import asyncio
import unittest

from app import config as config_module
from app.services.ai_client import AIClient
from app.services.policy import InferencePolicy, PolicyViolation, is_loopback_host

from .support import LocalOpenAIServer, Workspace


class LoopbackDetectionTest(unittest.TestCase):
    def test_loopback_forms(self):
        for host in ("127.0.0.1", "127.1.2.3", "localhost", "LOCALHOST", "::1"):
            self.assertTrue(is_loopback_host(host), host)

    def test_non_loopback_forms(self):
        for host in ("0.0.0.0", "192.168.1.10", "10.0.0.5", "api.openai.com", "",
                     "localhost.evil.com"):
            self.assertFalse(is_loopback_host(host), host)


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.cfg = config_module.load_config()

    def tearDown(self):
        self.ws.cleanup()

    def test_strict_blocks_remote(self):
        policy = InferencePolicy(self.cfg)
        with self.assertRaises(PolicyViolation):
            policy.check_url("https://api.openai.com/v1", "llm")
        policy.check_url("http://127.0.0.1:11434/v1", "llm")

    def test_allow_remote_mode_permits(self):
        cfg = config_module.load_config()
        cfg["inference"]["mode"] = "allow_remote"
        policy = InferencePolicy(cfg)
        policy.check_url("https://api.openai.com/v1", "llm")

    def test_rejects_credentials_in_url_and_scheme(self):
        policy = InferencePolicy(self.cfg)
        for url in ("http://user:pass@127.0.0.1:1/v1", "ftp://127.0.0.1/v1"):
            with self.assertRaises(PolicyViolation):
                policy.check_url(url, "llm")

    def test_transport_kwargs_forbid_redirects_and_proxy(self):
        policy = InferencePolicy(self.cfg)
        kwargs = policy.http_kwargs()
        self.assertFalse(kwargs["follow_redirects"])
        self.assertFalse(kwargs["trust_env"])


class AuthSemanticsTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.cfg = config_module.load_config()

    def tearDown(self):
        self.ws.cleanup()

    def _target(self, base, ep_key="", ep_auth="", gkey="sk-sentinel", gauth="inherit"):
        return InferencePolicy(self.cfg).resolve_target(
            "llm", base, ep_key, ep_auth, gkey, gauth)

    def test_loopback_does_not_inherit_cloud_key(self):
        target = self._target("http://127.0.0.1:11434/v1")
        self.assertFalse(target.send_auth)
        self.assertIn("不继承", target.auth_reason)

    def test_auth_mode_none_never_sends(self):
        target = self._target("http://127.0.0.1:11434/v1", ep_key="sk-local", ep_auth="none")
        self.assertFalse(target.send_auth)

    def test_auth_mode_bearer_sends_explicit_key(self):
        target = self._target("http://127.0.0.1:11434/v1", ep_key="sk-local", ep_auth="bearer")
        self.assertTrue(target.send_auth)

    def test_endpoint_key_wins_under_inherit(self):
        target = self._target("http://127.0.0.1:11434/v1", ep_key="sk-local")
        self.assertTrue(target.send_auth)
        self.assertIn("端点专用密钥", target.auth_reason)


class ClientBehaviourTest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace().activate()
        self.ws.write_config()
        self.server = LocalOpenAIServer().__enter__()
        cfg = config_module.load_config()
        cfg["ai"]["base_url"] = self.server.base_url
        cfg["ai"]["api_key"] = "sk-sentinel-should-not-leak"
        cfg["ai"]["llm_model"] = "local-model-4b"
        cfg["inference"]["mode"] = "strict_local"
        self.cfg = cfg

    def tearDown(self):
        self.server.__exit__()
        self.ws.cleanup()

    def test_no_authorization_header_to_loopback_under_strict(self):
        async def run():
            client = AIClient(self.cfg)
            try:
                text = await client.chat([{"role": "user", "content": "hello"}])
                return text
            finally:
                await client.close()

        text = asyncio.run(run())
        self.assertIn("points", text)
        self.assertTrue(self.server.requests)
        for req in self.server.requests:
            self.assertNotIn("authorization", req["headers"],
                             "严格本地不应把云端密钥发给本机服务")

    def test_cloud_target_rejected_before_any_request(self):
        cfg = dict(self.cfg)
        cfg["ai"] = dict(cfg["ai"])
        cfg["ai"]["base_url"] = "https://api.openai.com/v1"

        async def run():
            client = AIClient(cfg)
            try:
                await client.chat([{"role": "user", "content": "x"}])
            finally:
                await client.close()

        with self.assertRaises(Exception) as ctx:
            asyncio.run(run())
        self.assertIn("严格本地", str(ctx.exception))

    def test_probe_reports_json_and_identity(self):
        async def run():
            client = AIClient(self.cfg)
            try:
                return await client.probe("llm")
            finally:
                await client.close()

        result = asyncio.run(run())
        self.assertTrue(result["ok"])
        self.assertTrue(result["json_ok"])
        self.assertEqual(result["models_has_selected"], True)
        self.assertEqual(result["model"], "local-model-4b")
        self.assertIn("json_output", result["verified_capabilities"])


if __name__ == "__main__":
    unittest.main()
