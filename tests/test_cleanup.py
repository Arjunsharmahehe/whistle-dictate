"""Tests for the opt-in Unfiller cleanup adapter."""
import tempfile
import unittest
from pathlib import Path

from whistle_dictate import cleanup


class CleanupConfigTest(unittest.TestCase):
    def test_disabled_by_default(self):
        self.assertIsNone(cleanup.get_cleaner({}))
        status = cleanup.cleanup_status({})
        self.assertFalse(status["enabled"])
        self.assertIsNone(status["model"])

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


if __name__ == "__main__":
    unittest.main()
