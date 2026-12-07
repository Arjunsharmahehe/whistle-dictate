"""Tests for the Groq cloud transcriber (no real network/key)."""
import io
import json
import unittest
import urllib.error


def _samples(n=16000):
    import numpy as np
    return (0.1 * np.ones(n, dtype=np.float32))


class FakeResp:
    status = 200

    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class GroqTest(unittest.TestCase):
    def setUp(self):
        import os
        self._had = os.environ.get("GROQ_API_KEY")
        os.environ.pop("GROQ_API_KEY", None)

    def tearDown(self):
        import os
        if self._had is not None:
            os.environ["GROQ_API_KEY"] = self._had

    def test_missing_key_raises_helpfully(self):
        from whistle_dictate.transcribers.groq import GroqTranscriber
        with self.assertRaises(ValueError) as cm:
            GroqTranscriber(api_key=None)
        self.assertIn("GROQ_API_KEY", str(cm.exception))

    def test_env_key_accepted(self):
        import os
        from whistle_dictate.transcribers.groq import GroqTranscriber
        os.environ["GROQ_API_KEY"] = "gsk_test"
        eng = GroqTranscriber()
        self.assertEqual(eng.model, "whisper-large-v3-turbo")

    def test_wav_bytes_are_valid_wav(self):
        import wave
        from whistle_dictate.transcribers.groq import samples_to_wav_bytes
        raw = samples_to_wav_bytes(_samples(8000))
        with wave.open(io.BytesIO(raw), "rb") as w:
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getframerate(), 16000)
            self.assertEqual(w.getnframes(), 8000)

    def test_success_parses_text_and_language(self):
        import urllib.request
        from whistle_dictate.transcribers.groq import GroqTranscriber
        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["auth"] = req.get_header("Authorization")
            seen["timeout"] = timeout
            ctype = req.get_header("Content-type")
            seen["multipart"] = "multipart/form-data" in (ctype or "")
            seen["ua"] = req.get_header("User-agent")
            return FakeResp({"text": "  hello cloud  ", "language": "en"})

        orig = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        try:
            eng = GroqTranscriber(api_key="gsk_x")
            res = eng.transcribe(_samples(), language="en", keywords=["Ada"])
        finally:
            urllib.request.urlopen = orig
        self.assertEqual(res.text.strip(), "hello cloud")
        self.assertEqual(res.language, "en")
        self.assertTrue(seen["auth"].startswith("Bearer "))
        self.assertTrue(seen["multipart"])
        # Cloudflare 403s (error 1010) the stdlib Python-urllib/* UA.
        self.assertTrue((seen["ua"] or "").startswith("whistle-dictate/"))
        self.assertNotIn("Python-urllib", seen["ua"] or "")

    def test_empty_transcript_raises_for_fallback(self):
        import urllib.request
        from whistle_dictate.transcribers.groq import GroqTranscriber

        orig = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=None: FakeResp(
            {"text": "   "})
        try:
            with self.assertRaises(RuntimeError):
                GroqTranscriber(api_key="gsk_x").transcribe(_samples())
        finally:
            urllib.request.urlopen = orig

    def test_http_error_raises(self):
        import urllib.request
        from whistle_dictate.transcribers.groq import GroqTranscriber

        def boom(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "bad key",
                                         {}, io.BytesIO(b'{"error":"bad"}'))

        orig = urllib.request.urlopen
        urllib.request.urlopen = boom
        try:
            with self.assertRaises(RuntimeError) as cm:
                GroqTranscriber(api_key="gsk_bad").transcribe(_samples())
            self.assertIn("401", str(cm.exception))
        finally:
            urllib.request.urlopen = orig


if __name__ == "__main__":
    unittest.main()
