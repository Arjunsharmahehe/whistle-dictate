"""Tests for the connectivity probe (no real network)."""
import unittest

from whistle_dictate import net


class NetTest(unittest.TestCase):
    def test_force_offline_wins(self):
        import os
        os.environ["WHISTLE_DICTATE_FORCE_OFFLINE"] = "1"
        try:
            self.assertFalse(net.is_online())
        finally:
            del os.environ["WHISTLE_DICTATE_FORCE_OFFLINE"]

    def test_force_online_wins(self):
        import os
        os.environ["WHISTLE_DICTATE_FORCE_ONLINE"] = "1"
        try:
            self.assertTrue(net.is_online())
        finally:
            del os.environ["WHISTLE_DICTATE_FORCE_ONLINE"]

    def test_all_hosts_down_is_offline(self):
        self.assertFalse(net.is_online(timeout=0.2,
                                       hosts=(("127.0.0.1", 9),)))

    def test_bad_timeout_coerced(self):
        # Never raises, just falls back to the default timeout.
        self.assertFalse(net.is_online(timeout="bogus",
                                       hosts=(("127.0.0.1", 9),)))

    def test_one_reachable_host_is_online(self):
        import socket
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            self.assertTrue(net.is_online(timeout=1.0,
                                          hosts=(("127.0.0.1", port),)))
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
