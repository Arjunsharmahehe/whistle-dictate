"""Tests for the auto (Groq-when-online, Whistle fallback) transcriber."""
import unittest

from whistle_dictate.transcribers.base import TranscriptionResult


def _samples(n=32000):
    import numpy as np
    return (0.1 * np.ones(n, dtype=np.float32))


class StubLocal:
    name = "whistle"
    sample_rate = 16000

    def __init__(self, text="local heard"):
        self.text = text
        self.calls = 0

    def transcribe(self, samples, language=None, keywords=None,
                   word_timestamps=False):
        self.calls += 1
        return TranscriptionResult(text=self.text, language="en")


class StubRemote:
    name = "groq"
    sample_rate = 16000

    def __init__(self, text="cloud heard", fail=None):
        self.text = text
        self.fail = fail
        self.calls = 0

    def transcribe(self, samples, language=None, keywords=None,
                   word_timestamps=False):
        self.calls += 1
        if self.fail:
            raise RuntimeError(self.fail)
        return TranscriptionResult(text=self.text, language="en")


def _auto(local, remote=None, online=True, key="gsk_x"):
    from whistle_dictate.transcribers.auto import AutoTranscriber
    cfg = {"allow_cloud": True, "groq_api_key": key,
           "groq_model": "whisper-large-v3-turbo",
           "groq_base_url": "https://api.groq.com/openai/v1",
           "groq_timeout": 5.0, "online_check_timeout": 0.5}
    if key is None:
        cfg.pop("groq_api_key")
    return AutoTranscriber(cfg=cfg, local=local, remote=remote,
                           online_check=lambda timeout=None: online)


class AutoTest(unittest.TestCase):
    def test_factory_lists_all_three(self):
        from whistle_dictate import transcribers
        self.assertEqual(set(transcribers.available()),
                         {"auto", "whistle", "groq"})

    def test_unknown_still_raises(self):
        from whistle_dictate import transcribers
        with self.assertRaises(ValueError):
            transcribers.create("sapi-never-exists")

    def test_online_uses_cloud(self):
        local, remote = StubLocal(), StubRemote("cloud heard")
        res = _auto(local, remote, online=True).transcribe(_samples())
        self.assertEqual(res.text, "cloud heard")
        self.assertEqual(res.extra.get("engine"), "groq")
        self.assertEqual(local.calls, 0)

    def test_offline_uses_local_without_touching_cloud(self):
        local, remote = StubLocal(), StubRemote()
        res = _auto(local, remote, online=False).transcribe(_samples())
        self.assertEqual(res.text, "local heard")
        self.assertEqual(res.extra.get("engine"), "whistle")
        self.assertTrue(res.extra.get("fallback"))
        self.assertEqual(remote.calls, 0)
        self.assertEqual(local.calls, 1)

    def test_cloud_failure_falls_back_to_local(self):
        local = StubLocal("backup")
        remote = StubRemote(fail="timeout")
        res = _auto(local, remote, online=True).transcribe(_samples())
        self.assertEqual(res.text, "backup")
        self.assertEqual(res.extra.get("engine"), "whistle")
        self.assertTrue(res.extra.get("fallback"))
        self.assertIn("timeout", res.extra.get("fallback_error", ""))

    def test_empty_cloud_falls_back_to_local(self):
        local = StubLocal("backup")
        remote = StubRemote(text="   ")
        res = _auto(local, remote, online=True).transcribe(_samples())
        self.assertEqual(res.text, "backup")
        self.assertTrue(res.extra.get("fallback"))

    def test_no_key_never_probes_or_calls_cloud(self):
        probed = []
        from whistle_dictate.transcribers.auto import AutoTranscriber
        local = StubLocal()
        auto = AutoTranscriber(
            cfg={}, local=local, remote=None,
            online_check=lambda timeout=None: probed.append(1) or True)
        res = auto.transcribe(_samples())
        self.assertEqual(res.text, "local heard")
        self.assertEqual(probed, [])  # no probe wasted without a key

    def test_allow_cloud_false_never_probes_or_calls_cloud(self):
        probed = []
        from whistle_dictate.transcribers.auto import AutoTranscriber
        local, remote = StubLocal(), StubRemote()
        auto = AutoTranscriber(
            cfg={"allow_cloud": False, "groq_api_key": "gsk_x"},
            local=local, remote=remote,
            online_check=lambda timeout=None: probed.append(1) or True)
        self.assertTrue(auto._should_preload_local())
        res = auto.transcribe(_samples())
        self.assertEqual(res.text, "local heard")
        self.assertEqual(res.extra.get("engine"), "whistle")
        self.assertFalse(res.extra.get("fallback", False))
        self.assertEqual(remote.calls, 0)
        self.assertEqual(probed, [])  # hard switch: not even a probe

    def test_get_transcriber_forces_local_when_cloud_disabled(self):
        from unittest.mock import patch
        from whistle_dictate import transcribers
        fake = StubLocal()
        transcribers._default = None
        try:
            with patch.object(transcribers, "create", return_value=fake) as create:
                eng = transcribers.get_transcriber(
                    {"transcriber": "groq", "allow_cloud": False,
                     "groq_api_key": "gsk_x"})
            self.assertIs(eng, fake)
            create.assert_called_once()
            self.assertEqual(create.call_args.args[0], "whistle")
        finally:
            transcribers._default = None

    def test_unknown_raises_even_when_cloud_disabled(self):
        from whistle_dictate import transcribers
        with self.assertRaises(ValueError):
            transcribers.get_transcriber(
                {"transcriber": "sapi-never-exists", "allow_cloud": False})

    def test_get_transcriber_caches_by_key(self):
        from whistle_dictate import transcribers
        transcribers._default = None
        try:
            a = transcribers.get_transcriber({"transcriber": "auto",
                                              "allow_cloud": True,
                                              "groq_api_key": "gsk_1"})
            b = transcribers.get_transcriber({"transcriber": "auto",
                                              "allow_cloud": True,
                                              "groq_api_key": "gsk_1"})
            c = transcribers.get_transcriber({"transcriber": "auto",
                                              "allow_cloud": True,
                                              "groq_api_key": "gsk_2"})
            self.assertIs(a, b)
            self.assertIsNot(a, c)
        finally:
            transcribers._default = None


if __name__ == "__main__":
    unittest.main()
