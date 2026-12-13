"""Tests for the dictation pipeline (candidate 2).

The whole record→transcribe→history→paste chain runs here with a stub
engine and fake side effects — no mic, no model, no Hyprland.
"""
import unittest

from whistle_dictate import pipeline
from whistle_dictate.paste import PasteResult


class StubEngine:
    def __init__(self, text="hello world", language="en", fail=None):
        self.text = text
        self.language = language
        self.fail = fail
        self.seen = []

    def transcribe(self, samples, language=None, keywords=None):
        self.seen.append((len(samples), language, keywords))
        if self.fail:
            raise RuntimeError(self.fail)
        return {"text": self.text, "language": self.language}


def _cfg(**over):
    cfg = {"language": None, "keywords": [], "paste_method": "auto"}
    cfg.update(over)
    return cfg


class PipelineTest(unittest.TestCase):
    def test_short_clip_discarded_without_side_effects(self):
        calls = []
        res = pipeline.transcribe_samples([0.0] * 100, sample_rate=16000,
                                          cfg=_cfg(), engine=StubEngine())
        self.assertFalse(res["ok"])
        self.assertIn("silent", res["reason"])
        self.assertEqual(calls, [])

    def test_blank_transcript_discarded(self):
        remembered, pasted = [], []
        res = pipeline.complete(
            [0.0] * 20000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="   "),
            remember=remembered.append,
            paste=lambda t, m: pasted.append((t, m)) or PasteResult("wtype", True))
        self.assertFalse(res["ok"])
        self.assertEqual(remembered, [])
        self.assertEqual(pasted, [])

    def test_success_records_history_and_pastes(self):
        remembered, pasted = [], []
        eng = StubEngine(text="  hello world ", language="de")
        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=eng, remember=remembered.append,
            paste=lambda t, m: pasted.append((t, m)) or PasteResult("wtype", True))
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "hello world")  # stripped
        self.assertEqual(res["method"], "wtype")
        self.assertTrue(res["delivered"])
        self.assertEqual(remembered[0]["text"], "hello world")
        self.assertEqual(remembered[0]["language"], "de")
        self.assertEqual(pasted, [("hello world", "auto")])
        # language=None default passes through to the engine
        self.assertEqual(eng.seen[0][1], None)

    def test_engine_failure_is_error_result(self):
        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(fail="boom"),
            remember=lambda e: None,
            paste=lambda t, m: PasteResult("wtype", True))
        self.assertFalse(res["ok"])
        self.assertIn("boom", res["error"])

    def test_undelivered_paste_surfaced(self):
        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="hi"),
            remember=lambda e: None,
            paste=lambda t, m: PasteResult("clipboard-only", False, "no keys"))
        self.assertTrue(res["ok"])
        self.assertFalse(res["delivered"])
        self.assertEqual(res["method"], "clipboard-only")

    def test_cleanup_runs_before_history_and_paste(self):
        remembered, pasted = [], []

        def cleaner(text, language):
            self.assertEqual(text, "um hello world")
            self.assertEqual(language, "en")
            return "hello world"

        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="um hello world"),
            remember=remembered.append,
            paste=lambda t, m: pasted.append((t, m)) or PasteResult("wtype", True),
            cleanup=cleaner)
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "hello world")
        self.assertTrue(res["cleanup"]["applied"])
        self.assertEqual(remembered[0]["text"], "hello world")
        self.assertEqual(remembered[0]["cleanup"]["applied"], True)
        self.assertEqual(pasted, [("hello world", "auto")])

    def test_cleaner_object_uses_clean_method(self):
        class Cleaner:
            def clean(self, text, language):
                return "hello"

        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="um hello"),
            remember=lambda e: None,
            paste=lambda t, m: PasteResult("wtype", True),
            cleanup=Cleaner())
        self.assertEqual(res["text"], "hello")
        self.assertTrue(res["cleanup"]["applied"])

    def test_cleanup_not_called_without_a_transcript(self):
        calls = []

        def cleaner(text, language):
            calls.append(text)
            return text

        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="   "),
            remember=lambda e: None,
            paste=lambda t, m: PasteResult("wtype", True),
            cleanup=cleaner)
        self.assertFalse(res["ok"])
        self.assertEqual(calls, [])

    def test_cleanup_failure_falls_back_to_raw_and_pastes(self):
        remembered, pasted = [], []

        def broken(text, language):
            raise RuntimeError("model exploded")

        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="raw words"),
            remember=remembered.append,
            paste=lambda t, m: pasted.append((t, m)) or PasteResult("wtype", True),
            cleanup=broken)
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "raw words")
        self.assertFalse(res["cleanup"]["applied"])
        self.assertIn("model exploded", res["cleanup"]["error"])
        self.assertEqual(pasted, [("raw words", "auto")])

    def test_cleanup_result_object_is_coerced(self):
        from whistle_dictate.cleanup import CleanupResult
        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="um hi"),
            remember=lambda e: None,
            paste=lambda t, m: PasteResult("wtype", True),
            cleanup=lambda text, language: CleanupResult("hi", True, "en"))
        self.assertEqual(res["text"], "hi")
        self.assertEqual(res["cleanup"], {"applied": True, "language": "en"})

    def test_cleanup_empty_result_keeps_raw(self):
        res = pipeline.complete(
            [0.1] * 32000, sample_rate=16000, cfg=_cfg(),
            engine=StubEngine(text="keep me"),
            remember=lambda e: None,
            paste=lambda t, m: PasteResult("wtype", True),
            cleanup=lambda text, language: "   ")
        self.assertEqual(res["text"], "keep me")
        self.assertFalse(res["cleanup"]["applied"])
        self.assertIn("empty", res["cleanup"]["reason"])

    def test_constructors(self):
        from whistle_dictate import pipeline as p
        self.assertEqual(p.empty_clip(),
                         {"ok": False, "reason": "discarded: silent clip"})
        self.assertEqual(p.empty_clip("custom"),
                         {"ok": False, "reason": "custom"})
        err = p.load_error(ValueError("x"))
        self.assertFalse(err["ok"])
        self.assertIn("model load failed", err["error"])


if __name__ == "__main__":
    unittest.main()
