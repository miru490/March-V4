"""No credentials or network needed. All DPAPI records use disposable test profiles."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import api_settings as settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="march-settings-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, LOCALAPPDATA=str(self.home),
                         MARCH_OPEN_GPT_KEY="", MARCH_OPEN_DS_KEY="")
        env.start()
        self.addCleanup(env.stop)
        self.path = self.home / "MarchV4Open" / "api-settings.dpapi"

    def save(self, p="GPT", **values):
        current = settings.snapshot()
        fields = {k: current[p][k] for k in ("base", "model")}
        fields["revision"] = current["revision"]
        fields.update(values)
        return settings.save(p, **fields)

    def resolve(self, p="GPT", **values):
        current = settings.snapshot()
        fields = {"base": current[p]["base"], "revision": current["revision"]}
        fields.update(values)
        return settings.resolve_key(p, **fields)

    def test_strict_https(self):
        for source, normal in [
            ("HTTPS://Gateway.Example:443/prefix/v1/", "https://gateway.example/prefix/v1"),
            ("https://proxy.example:8443/", "https://proxy.example:8443"),
            ("https://[0:0:0:0:0:0:0:1]:8443/v1/", "https://[::1]:8443/v1"),
            ("https://127.0.0.1:5000/", "https://127.0.0.1:5000"),
        ]:
            self.assertEqual(settings.normalize_base(source), normal)
            self.assertEqual(settings.normalize_base(normal), normal)
        for bad in [
            "", None, "http://localhost", "https://", "https:///path",
            "https://user:pass@site.example", "https://x/path?token=secret",
            "https://x/#fragment", "https://example.com?", "https://example.com#",
            "https://a\\b", "https://x/a//b", "https://x/v1/..", "https://x/./v1",
            "https://a%40x", "https://x/%2e%2e", "https://x:0", "https://x:65536",
            "https://x:-1", "https://x:", "https://x:0443", "https://a..b",
            "https://[::1]garbage", "https://127.1", "https://0127.0.0.1",
            "https://2130706433", "https://x\n", " https://x", "https://x/v1/responses",
            "https://x/chat/completions/", "https://x/v1/models", "https://x/空",
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.normalize_base(bad)

    def test_models(self):
        for model in ("gpt-4.1", "vendor/model:free", "org/topic/Model_1.2", "ft:org:abc123"):
            self.assertEqual(settings.validate_model(model), model)
        for bad in ("", "not a model", "x\nheader", "sk-" + "z" * 20, "url://test", "x/../m",
                    "x" * 129, "api_key", "abc\\def", "x?api_key=test", None, [], False):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.validate_model(bad)

    def test_default_and_official_fallback(self):
        first = settings.snapshot()
        self.assertEqual(first["revision"], settings.snapshot()["revision"])
        self.assertFalse(self.path.exists())
        for p in ("GPT", "DS"):
            self.assertEqual(first[p], dict(settings.default(p), source="none"))
            with self.assertRaises(ValueError):
                self.resolve(p)
        os.environ["MARCH_OPEN_GPT_KEY"] = "example-env"
        self.assertEqual(settings.snapshot()["GPT"]["source"], "environment")
        self.assertEqual(self.resolve(base="https://API.OPENAI.COM:443/v1/"), "example-env")
        for base in ("https://api.openai.com/v2", "https://api.openai.com:444/v1",
                     "https://api.openai.com.example/v1", "https://api.deepseek.com"):
            with self.assertRaises(ValueError):
                self.resolve(base=base)
        self.assertEqual(self.resolve(base="https://private.example", key="explicit"), "explicit")
        self.assertFalse(self.path.exists())
        self.save(base="https://private.example")
        self.assertEqual(settings.snapshot()["GPT"]["source"], "none")
        with self.assertRaises(ValueError):
            self.resolve()
        self.save(base=first["GPT"]["base"])
        self.assertEqual(self.resolve(), "example-env")

    def test_encrypted_round_trip_and_clear(self):
        os.environ["MARCH_OPEN_GPT_KEY"] = "fallback-only"
        result = self.save(key="synthetic-token-A", model="vendor/nondefault")
        self.assertEqual(result["GPT"]["source"], "saved")
        self.assertEqual(set(result["GPT"]), {"model", "base", "source"})
        self.assertNotIn("synthetic-token-A", json.dumps(result))
        for marker in (b"synthetic-token-A", b"fallback-only", b"vendor/nondefault", b"api.openai.com"):
            self.assertNotIn(marker, self.path.read_bytes())
        self.save("DS", key="synthetic-token-B")
        self.assertEqual(self.resolve("DS"), "synthetic-token-B")
        self.assertEqual(self.resolve(), "synthetic-token-A")
        self.assertEqual(self.resolve(key="not-saved"), "not-saved")
        self.assertEqual(self.resolve(clear=True), "fallback-only")
        self.assertEqual(self.resolve(), "synthetic-token-A")
        self.save(model="new-model", key="")
        self.assertEqual(self.resolve(), "synthetic-token-A")
        self.save(clear=True)
        self.assertEqual(self.resolve(), "fallback-only")
        self.assertEqual(self.resolve("DS"), "synthetic-token-B")
        self.save("DS", clear=True)
        with self.assertRaises(ValueError):
            self.resolve("DS")

    def test_exact_destination_required(self):
        self.save(base="https://proxy.example/tenant", key="local-secret")
        for base in ("https://proxy.example/tenant2", "https://new.example/tenant"):
            with self.assertRaises(ValueError):
                self.resolve(base=base)
            with self.assertRaises(ValueError):
                self.save(base=base)
            self.assertEqual(self.resolve(base=base, key="different"), "different")
            self.assertEqual(self.resolve(), "local-secret")
        self.save(base="https://proxy.example/tenant2", key="other-secret")
        self.assertEqual(self.resolve(), "other-secret")
        self.save(base="https://new.example/tenant", clear=True)
        with self.assertRaises(ValueError):
            self.resolve()

    def test_key_envelopes_are_destination_specific(self):
        gateway = "https://gateway.example/v1"
        self.save(base=gateway, key="token-for-one-provider")
        # The file contains opaque key records even after unwrapping its outer metadata.
        original = self.path.read_bytes()
        metadata = settings._dpapi(original, settings._NAMESPACE, decrypt=True)
        self.assertNotIn(b"token-for-one-provider", metadata)
        data = json.loads(metadata)
        data["DS"] = dict(data["GPT"])
        data["GPT"]["base"] = gateway + "/other"
        self.path.write_bytes(settings._dpapi(json.dumps(data).encode(), settings._NAMESPACE))
        for provider in ("GPT", "DS"):
            with self.assertRaises(ValueError):
                self.resolve(provider)

    def test_concurrent_updates_and_interruption(self):
        stale = settings.snapshot()
        committed = self.save(key="temporary-test")
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.save("DS", key="wrong", revision=stale["revision"])
        with self.assertRaises(ValueError):
            self.resolve(revision=stale["revision"], key="pending")
        with self.assertRaises(ValueError):
            settings.reset()
        with patch.object(settings.os, "replace", side_effect=OSError("PRIVATE")):
            with self.assertRaises(ValueError) as caught:
                self.save(clear=True)
        self.assertNotIn("PRIVATE", str(caught.exception))
        with patch.object(settings, "_dpapi", side_effect=OSError("PRIVATE")):
            with self.assertRaises(ValueError):
                self.save(clear=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(settings.snapshot(), committed)
        self.assertFalse(list(self.path.parent.glob("*.tmp")))

    def test_corruption_never_falls_back(self):
        self.save(key="test-corrupt")
        os.environ["MARCH_OPEN_GPT_KEY"] = "must-not-fallback"
        self.path.write_bytes(b"invalid-protected-data")
        with self.assertRaises(ValueError) as caught:
            settings.snapshot()
        self.assertNotIn("invalid-protected-data", str(caught.exception))
        with self.assertRaises(ValueError):
            settings.resolve_key("GPT", base=settings.default("GPT")["base"], revision="old")
        reset = settings.reset()
        self.assertFalse(self.path.exists())
        backup, = self.path.parent.glob("api-settings.bad-*.dpapi")
        self.assertEqual(backup.read_bytes(), b"invalid-protected-data")
        self.assertEqual(reset["GPT"]["source"], "environment")
        with self.assertRaises(ValueError):
            settings.reset()

    def test_validation_no_echo_or_partial_write(self):
        for bad in (" has-space", "one\ntwo", "x\r\nother", "hidden\x00field", "\x7f", "\U0001f600"):
            with self.assertRaises(ValueError) as caught:
                self.save(key=bad)
            self.assertNotIn(bad, str(caught.exception))
        with self.assertRaises(ValueError):
            self.save(clear=True, key="pending")
        with self.assertRaises(ValueError):
            self.save("GPT", model="token", key="token")
        self.assertFalse(self.path.exists())

    def test_separate_process_read_and_lock(self):
        self.save(key="dummy-cross-process")
        program = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import api_settings as s
meta = s.snapshot()
assert s.resolve_key('GPT', base=meta['GPT']['base'], revision=meta['revision'])=='dummy-cross-process'
try:
    s.save('DS', revision=meta['revision'], **s.default('DS'))
except ValueError:
    pass
else:
    raise AssertionError('write lock lost')
"""
        with settings._write_lock(self.path):
            run = subprocess.run([sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", program,
                                  str(APP)], capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf8", "replace")[-500:])


if __name__ == "__main__":
    unittest.main(verbosity=2)
