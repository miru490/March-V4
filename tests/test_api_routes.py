"""Connection and route tests using an isolated directory, fake keys and no network."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import api_client
import api_probe
import api_settings
import api_transport
import channels
import connector
import desk
import release
from demo_adapter import submit


class RouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, LOCALAPPDATA=str(self.home),
                         MARCH_OPEN_GPT_KEY="", MARCH_OPEN_DS_KEY="")
        env.start()
        self.addCleanup(env.stop)
        self.secret = secrets.token_hex(32)
        self.packet = dict(provider="GPT", base="https://gateway.example.invalid:8443/team/v1",
                           revision=api_settings.snapshot()["revision"], key=self.secret, clear=False)

    def test_paths(self):
        endpoint = api_transport.endpoint
        self.assertEqual(endpoint("GPT", self.packet["base"]),
                         ("gateway.example.invalid", 8443, "/team/v1/responses"))
        self.assertEqual(endpoint("DS", self.packet["base"])[2], "/team/v1/chat/completions")
        self.assertEqual(endpoint("DS", api_settings.default("DS")["base"])[2], "/chat/completions")
        self.assertEqual(endpoint("GPT", api_settings.default("GPT")["base"])[2], "/v1/responses")
        self.assertEqual(endpoint("GPT", self.packet["base"], models=True)[2], "/team/v1/models")

    def _reply(self, status=200):
        client = MagicMock()
        response = client.getresponse.return_value
        response.status = status
        response.length = 0
        response.read.return_value = json.dumps({"data": [
            {"id": "model-z"}, {"id": "vendor/model-a"}, {"id": "model-z"},
            {"id": "invalid\nname"}, {"id": self.secret},
        ]}).encode()
        return client

    def test_get_only(self):
        client = self._reply()
        with patch.object(api_probe, "connect", return_value=client) as open_:
            out = api_probe.run(self.packet)
        self.assertEqual(out["models"], ["model-z", "vendor/model-a"])
        open_.assert_called_once_with("gateway.example.invalid", 8443, 7)
        client.request.assert_called_once()
        call = client.request.call_args
        self.assertEqual(call.args, ("GET", "/team/v1/models"))
        self.assertEqual(set(call.kwargs), {"headers"})
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer " + self.secret)
        client.close.assert_called_once()
        self.assertEqual(api_settings.snapshot()["GPT"]["source"], "none")
        self.assertFalse(release.live_registry().exists())

    def test_service_errors_and_redirects(self):
        for status, expected in [(301, "redirect"), (307, "redirect"), (401, "auth"), (403, "auth"),
                                 (404, "unavailable"), (429, "rate"), (500, "http")]:
            with self.subTest(status=status):
                client = self._reply(status)
                with patch.object(api_probe, "connect", return_value=client) as open_:
                    result = api_probe.run(self.packet)
                self.assertEqual(result, {"error": expected})
                self.assertEqual(open_.call_count, 1)
                self.assertEqual(client.request.call_count, 1)
                client.getresponse.return_value.read.assert_not_called()
                client.close.assert_called_once()
        for raw in (b'{"data": 1}', b'{"data":[],"data":[]}', b"incomplete", b'{"error":true}'):
            self.assertEqual(api_probe.inspect_models(raw, self.secret), {"error": "format"})
        with patch.object(api_probe, "connect", side_effect=TimeoutError(self.secret)):
            self.assertEqual(api_probe.run(self.packet), {"error": "network"})

    def test_key_not_on_command_line(self):
        def child(argv, **kwargs):
            self.assertNotIn(self.secret, repr(argv))
            self.assertIn("--list", argv)
            payload = json.loads(kwargs["input"])
            self.assertEqual(payload, self.packet)
            self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
            with patch.object(api_probe, "connect", return_value=self._reply()):
                raw = json.dumps(api_probe.run(payload)).encode()
            return subprocess.CompletedProcess(argv, 0, stdout=raw)

        with patch.object(api_client.subprocess, "run", side_effect=child) as call:
            params = {k: v for k, v in self.packet.items() if k != "provider"}
            result = api_client.probe("GPT", model="model-z", **params)
            self.assertIn("model-z", result["models"])
            self.assertNotIn(self.secret, repr(result))
            self.assertEqual(call.call_count, 1)
            call.side_effect = subprocess.TimeoutExpired("probe", 14)
            with self.assertRaisesRegex(ValueError, "超时"):
                api_client.probe("GPT", model="model-z", **params)

    def test_probe_subprocess_rejects_missing_key(self):
        # No usable key exists for this local test. The child exits before opening a socket.
        with self.assertRaisesRegex(ValueError, "配置"):
            api_client.probe("GPT", base=self.packet["base"], model="",
                             revision=self.packet["revision"])
        self.assertFalse((release.data_home() / "api-settings.dpapi").exists())

    def test_rebinding_is_explicit(self):
        cfg = api_client.save("GPT", base=self.packet["base"], model="demo-x",
                              key=self.secret, revision=self.packet["revision"])
        self.assertTrue(connector.configured("GPT"))
        self.assertNotIn(self.secret, repr(cfg))
        self.assertNotIn(self.secret.encode(), (release.data_home() / "api-settings.dpapi").read_bytes())
        route = api_transport.route_id(cfg, "GPT")
        with patch.object(api_probe, "connect") as connect:
            for change in ({"base": "https://elsewhere.example.invalid", "revision": cfg["revision"]},
                           {"base": self.packet["base"], "revision": self.packet["revision"]}):
                self.assertEqual(api_probe.run(dict(self.packet, key="", **change)), {"error": "input"})
            connect.assert_not_called()
        changed = api_client.save("GPT", base=self.packet["base"], model="demo-y",
                                  revision=cfg["revision"])
        self.assertNotEqual(route, api_transport.route_id(changed, "GPT"))
        self.assertEqual(api_settings.resolve_key("GPT", base=self.packet["base"],
                                                  revision=changed["revision"]), self.secret)
        self.assertFalse((release.live_registry() / "binding.json").exists())

    def test_route_lock_and_pending_work(self):
        registry = release.live_registry()
        registry.mkdir(parents=True)
        with desk.exclusive(registry / "identity.lock"):
            with self.assertRaises(ValueError):
                api_client.save("DS", **api_settings.default("DS"), key=self.secret,
                                revision=self.packet["revision"])
        self.assertFalse((release.data_home() / "api-settings.dpapi").exists())
        folder = desk.activate(desk.registry(self.home / "sample"), self.home / "profile",
                               self.home / "copies", desk.defaults(True),
                               mode="synthetic", confirmed="合成验收")
        desk.control(folder, "resume", True)
        from demo_adapter import Offline
        with desk.Loop(folder, Offline()) as loop:
            self.assertTrue(loop.pump())
            with self.assertRaises(ValueError):
                api_client._check_route_change(loop.c)
        desk.control(folder, "stop")

    def test_model_boundaries(self):
        # Defaults for the offline adapter are independent of live selections.
        chosen = "vendor/custom-v2"
        body = channels.dsbody("local", 256, model=chosen)
        channels.validate("DS", body, model=chosen)
        self.assertEqual(json.loads(body)["model"], chosen)
        options = dict(desk.CFG["options"], model=chosen)
        wire = desk.enc({"protocol": "march/2", "view": {"heartbeat": {}}})
        packet, history, _ = desk.assemble("live", desk.LIMITS, [], wire, 123, 1, options=options)
        channels.validate("GPT", packet, model=chosen)
        self.assertIn(chosen, history[0]["content"])
        self.assertNotIn(self.secret, repr(history))
        for p in ("GPT", "DS"):
            _, raw = submit({"mode": "wait"} if p == "GPT" else "example", p)
            self.assertEqual(channels.parse(p, raw, 200, model=chosen)["state"], "wrong_model")
            simulated = channels.encode(dict(json.loads(raw), model=chosen))
            self.assertEqual(channels.parse(p, simulated, 200, model=chosen)["state"], "ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)
