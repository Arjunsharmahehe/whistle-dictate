"""Tests for the CLI adapter's result rendering (single home)."""
import argparse
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from whistle_dictate.cli import format_result


class FormatResultTest(unittest.TestCase):
    def test_failure(self):
        self.assertEqual(
            format_result({"ok": False, "reason": "discarded: silent clip"},
                          paste=True, print_text=False),
            "discarded: silent clip")
        self.assertEqual(
            format_result({"ok": False, "error": "boom"},
                          paste=True, print_text=False), "boom")

    def test_print_mode(self):
        self.assertEqual(
            format_result({"ok": True, "text": "hi", "method": "wtype"},
                          paste=False, print_text=False), "hi")

    def test_pasted(self):
        self.assertEqual(
            format_result({"ok": True, "text": "hi", "method": "wtype",
                           "delivered": True},
                          paste=True, print_text=False),
            "pasted via wtype: hi")

    def test_cleanup_error_is_reported(self):
        msg = format_result({"ok": True, "text": "raw", "method": "wtype",
                             "delivered": True,
                             "cleanup": {"applied": False, "error": "boom"}},
                            paste=True, print_text=False)
        self.assertIn("cleanup skipped: boom", msg)

    def test_undelivered_flagged(self):
        msg = format_result({"ok": True, "text": "hi", "method": "clipboard-only",
                             "delivered": False},
                            paste=True, print_text=False)
        self.assertIn("pasted via clipboard-only: hi", msg)
        self.assertIn("Ctrl+V", msg)


class CleanupSwitchTest(unittest.TestCase):
    def test_status_reports_cleanup_on_by_default(self):
        from whistle_dictate import cli, cleanup
        cfg = {"allow_cloud": False, "transcriber": "auto"}
        out = io.StringIO()
        with patch.object(cli, "load_config", return_value=cfg), \
             patch.object(cli.session, "is_recording", return_value=None), \
             redirect_stdout(out):
            rc = cli.cmd_status(argparse.Namespace(json=True))
        self.assertEqual(rc, 0)
        st = json.loads(out.getvalue())
        self.assertTrue(st["cleanup"]["enabled"])
        self.assertEqual(st["cleanup"]["model"], str(cleanup.BUNDLED_MODEL))

    def test_status_reports_cleanup_disabled_in_config(self):
        from whistle_dictate import cli
        cfg = {"allow_cloud": False, "transcriber": "auto", "cleanup": False}
        out = io.StringIO()
        with patch.object(cli, "load_config", return_value=cfg), \
             patch.object(cli.session, "is_recording", return_value=None), \
             redirect_stdout(out):
            rc = cli.cmd_status(argparse.Namespace(json=True))
        self.assertEqual(rc, 0)
        st = json.loads(out.getvalue())
        self.assertFalse(st["cleanup"]["enabled"])
        self.assertIsNone(st["cleanup"]["model"])


class CloudSwitchTest(unittest.TestCase):
    """`allow_cloud = false` must keep even `status`/`warm` off the wire."""

    def test_status_does_not_probe_when_cloud_disabled(self):
        from whistle_dictate import cli
        cfg = {"allow_cloud": False, "transcriber": "auto", "cleanup": False}
        out = io.StringIO()
        with patch.object(cli, "load_config", return_value=cfg), \
             patch.object(cli.session, "is_recording", return_value=None), \
             patch("whistle_dictate.net.is_online",
                   side_effect=AssertionError("probe must not run")), \
             redirect_stdout(out):
            rc = cli.cmd_status(argparse.Namespace(json=True))
        self.assertEqual(rc, 0)
        st = json.loads(out.getvalue())
        self.assertIsNone(st["network"]["online"])
        self.assertFalse(st["network"]["probed"])
        self.assertFalse(st["groq"]["allowed"])
        self.assertEqual(st["groq"]["effective"], "whistle")
        self.assertEqual(st["backends"]["transcriber_effective"], "whistle")
        self.assertFalse(st["cleanup"]["enabled"])
        self.assertIsNone(st["cleanup"]["model"])

    def test_warm_does_not_probe_when_cloud_disabled(self):
        from whistle_dictate import cli
        cfg = {"allow_cloud": False, "transcriber": "auto", "cleanup": False}
        out = io.StringIO()
        with patch.object(cli, "load_config", return_value=cfg), \
             patch.object(cli, "ensure_dirs"), \
             patch("whistle_dictate.transcribers.create"), \
             patch("whistle_dictate.net.is_online",
                   side_effect=AssertionError("probe must not run")), \
             redirect_stdout(out):
            rc = cli.cmd_warm(argparse.Namespace())
        self.assertEqual(rc, 0)
        self.assertIn("local-only", out.getvalue())


if __name__ == "__main__":
    unittest.main()
