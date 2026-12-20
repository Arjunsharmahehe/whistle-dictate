"""Tests for the bundled Unfiller cleanup adapter."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from whistle_dictate import cleanup


class CleanupConfigTest(unittest.TestCase):
    def test_enabled_by_default_with_bundled_model(self):
        with patch.dict(os.environ, {"UNFILLER_ONNX_DIR": ""}):
            self.assertTrue(cleanup.cleanup_enabled({}))
            self.assertEqual(cleanup.resolve_model_dir({}), cleanup.BUNDLED_MODEL)
            status = cleanup.cleanup_status({})
        self.assertTrue(status["enabled"])
        self.assertEqual(status["model"], str(cleanup.BUNDLED_MODEL))
        self.assertEqual(status["profile"], "safe")
        self.assertEqual(status["tokenizer"], "pruned")

    def test_disabled_in_config(self):
        cfg = {"cleanup": False}
        self.assertFalse(cleanup.cleanup_enabled(cfg))
        self.assertIsNone(cleanup.get_cleaner(cfg))
        status = cleanup.cleanup_status(cfg)
        self.assertFalse(status["enabled"])
        self.assertIsNone(status["model"])

    def test_bundled_model_artifacts_are_present(self):
        root = cleanup.BUNDLED_MODEL
        for name in ("model-int8.onnx", "crf.npz", "runtime.json"):
            path = root / name
            self.assertTrue(path.is_file(), path)
            self.assertGreater(path.stat().st_size, 0, path)
        tokenizer = root / "tokenizer-pruned" / "tokenizer.json"
        self.assertTrue(tokenizer.is_file(), tokenizer)
        runtime = json.loads((root / "runtime.json").read_text())
        self.assertEqual(runtime["onnx"], "model-int8.onnx")
        self.assertEqual(runtime["pruned_tokenizer"]["vocab_size"], runtime["vocab_size"])

    def test_enabled_without_a_model_is_actionable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(cleanup.CleanupUnavailable) as ctx:
                cleanup.get_cleaner({"cleanup": True, "cleanup_model": tmp})
            self.assertIn("no Unfiller ONNX export", str(ctx.exception))
            self.assertIn("cleanup_model", str(ctx.exception))

    def test_configured_model_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "runtime.json").write_text("{}")
            cfg = {
                "cleanup": True,
                "cleanup_model": tmp,
                "cleanup_profile": "strict",
                "cleanup_tokenizer": "full",
            }
            self.assertEqual(cleanup.resolve_model_dir(cfg), Path(tmp).resolve())
            status = cleanup.cleanup_status(cfg)
            self.assertTrue(status["enabled"])
            self.assertEqual(status["model"], str(Path(tmp).resolve()))
            self.assertEqual(status["profile"], "strict")
            self.assertEqual(status["tokenizer"], "full")


class CleanupResultTest(unittest.TestCase):
    def test_as_dict_omits_empty_fields(self):
        self.assertEqual(cleanup.CleanupResult("hi", True).as_dict(),
                         {"applied": True})
        self.assertEqual(
            cleanup.CleanupResult("hi", False, "en", "unsupported language").as_dict(),
            {"applied": False, "language": "en",
             "reason": "unsupported language"})

    def test_unsupported_language_keeps_raw_text(self):
        cleaner = object.__new__(cleanup.UnfillerCleaner)
        cleaner.fallback_language = None
        result = cleaner.clean("hola mundo", "es")
        self.assertEqual(result.text, "hola mundo")
        self.assertFalse(result.applied)
        self.assertEqual(result.reason, "unsupported language")

    def test_unknown_language_keeps_raw_text(self):
        cleaner = object.__new__(cleanup.UnfillerCleaner)
        cleaner.fallback_language = None
        result = cleaner.clean("hello", None)
        self.assertEqual(result.text, "hello")
        self.assertEqual(result.reason, "language unknown")

    @unittest.skipUnless(cleanup._runtime_available(), "ONNX runtime not installed")
    def test_bundled_cleaner_removes_fillers(self):
        cleaner = cleanup.get_cleaner({})
        self.assertIsNotNone(cleaner)
        result = cleaner.clean("I think the the parser is at three.", "en")
        self.assertEqual(result.text, "I think the parser is at three.")
        self.assertTrue(result.applied)


if __name__ == "__main__":
    unittest.main()
