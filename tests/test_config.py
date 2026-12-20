"""Tests for config validation (candidate 6)."""
import io
import unittest
from contextlib import redirect_stderr

from .util import isolated_config_home


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._ctx = isolated_config_home()
        self._ctx.__enter__()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def _write(self, body: str):
        from pathlib import Path
        import os
        d = Path(os.environ["XDG_CONFIG_HOME"]) / "whistle-dictate"
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.toml").write_text(body)

    def _load(self):
        from whistle_dictate import config
        err = io.StringIO()
        with redirect_stderr(err):
            cfg = config.load_config()
        return cfg, err.getvalue()

    def test_unknown_key_warns(self):
        self._write('paste_method = "auto"\nsensitivty = 2.0\n')
        cfg, err = self._load()
        self.assertIn("sensitivty", err)
        self.assertEqual(cfg["sensitivity"], 1.0)  # typo ignored, default kept

    def test_sensitivity_clamped(self):
        self._write('sensitivity = 99.0\n')
        cfg, err = self._load()
        self.assertIn("clamping", err)
        self.assertEqual(cfg["sensitivity"], 3.0)

    def test_bad_sensitivity_type(self):
        self._write('sensitivity = "loud"\n')
        cfg, err = self._load()
        self.assertIn("bad sensitivity", err)
        self.assertEqual(cfg["sensitivity"], 1.0)

    def test_bad_overlay_type(self):
        self._write('overlay = 123\n')
        cfg, err = self._load()
        self.assertIn("overlay must be true/false", err)
        self.assertTrue(cfg["overlay"])

    def test_overlay_backend_names_accepted(self):
        self._write('overlay = "noop"\n')
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertEqual(cfg["overlay"], "noop")

    def test_clean_config_silent(self):
        self._write('paste_method = "auto"\nsensitivity = 1.5\noverlay = false\n')
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertEqual(cfg["sensitivity"], 1.5)
        self.assertFalse(cfg["overlay"])

    def test_accessors(self):
        from whistle_dictate import config
        cfg = {"sample_rate": 16000, "paste_method": "auto", "sensitivity": 1.0}
        self.assertEqual(config.sample_rate(cfg), 16000)
        self.assertEqual(config.paste_method(cfg), "auto")
        self.assertEqual(config.sensitivity(cfg), 1.0)
        self.assertEqual(config.paste_method({}), "auto")
        self.assertFalse(config.allow_cloud({}))
        self.assertTrue(config.allow_cloud({"allow_cloud": True}))
        self.assertFalse(config.allow_cloud({"allow_cloud": "false"}))  # fails closed
        self.assertEqual(config.SENSITIVITY_MIN, 0.3)
        self.assertEqual(config.SENSITIVITY_MAX, 3.0)

    def test_allow_cloud_default_false(self):
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertFalse(cfg["allow_cloud"])

    def test_allow_cloud_true_roundtrip(self):
        self._write('allow_cloud = true\n')
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertTrue(cfg["allow_cloud"])

    def test_allow_cloud_false_roundtrip(self):
        self._write('allow_cloud = false\n')
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertFalse(cfg["allow_cloud"])

    def test_bad_allow_cloud_fails_closed(self):
        self._write('allow_cloud = "no"\n')
        cfg, err = self._load()
        self.assertIn("allow_cloud must be true/false", err)
        self.assertFalse(cfg["allow_cloud"])

    def test_cleanup_defaults_on(self):
        from whistle_dictate import config
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertTrue(cfg["cleanup"])
        self.assertTrue(config.cleanup_enabled({}))
        self.assertFalse(config.cleanup_enabled({"cleanup": False}))
        self.assertIsNone(cfg["cleanup_model"])
        self.assertEqual(cfg["cleanup_profile"], "safe")
        self.assertEqual(cfg["cleanup_tokenizer"], "pruned")

    def test_cleanup_false_roundtrip(self):
        from whistle_dictate import config
        self._write('cleanup = false\n')
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertFalse(cfg["cleanup"])
        self.assertFalse(config.cleanup_enabled(cfg))

    def test_cleanup_roundtrip_and_accessors(self):
        from whistle_dictate import config
        self._write('cleanup = true\ncleanup_model = "/tmp/model"\n'
                    'cleanup_profile = "strict"\ncleanup_tokenizer = "full"\n')
        cfg, err = self._load()
        self.assertEqual(err, "")
        self.assertTrue(config.cleanup_enabled(cfg))
        self.assertEqual(config.cleanup_model(cfg), "/tmp/model")
        self.assertEqual(config.cleanup_profile(cfg), "strict")
        self.assertEqual(config.cleanup_tokenizer(cfg), "full")

    def test_bad_cleanup_fails_closed(self):
        from whistle_dictate import config
        self._write('cleanup = "yes"\ncleanup_profile = "loose"\n'
                    'cleanup_tokenizer = "huge"\ncleanup_model = 42\n')
        cfg, err = self._load()
        self.assertIn("cleanup must be true/false", err)
        self.assertIn("cleanup_profile", err)
        self.assertIn("cleanup_tokenizer", err)
        self.assertFalse(config.cleanup_enabled(cfg))
        self.assertIsNone(config.cleanup_model(cfg))
        self.assertEqual(config.cleanup_profile(cfg), "safe")
        self.assertEqual(config.cleanup_tokenizer(cfg), "pruned")

    def test_groq_transcriber_ignored_when_cloud_disabled(self):
        self._write('allow_cloud = false\ntranscriber = "groq"\n')
        cfg, err = self._load()
        self.assertIn("allow_cloud = false", err)
        self.assertFalse(cfg["allow_cloud"])


if __name__ == "__main__":
    unittest.main()
