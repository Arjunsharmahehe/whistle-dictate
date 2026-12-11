"""Internet connectivity probe (stdlib only).

Used on `start` (first Alt+Space press) to decide the transcription path when
`allow_cloud = true`: online + Groq key -> Groq Whisper API for higher accuracy;
offline (or API failure) -> local Whistle fallback, nothing leaves the machine.
With `allow_cloud = false` (the default) no probe is attempted at all.

Design notes:
- stdlib `socket` only, no DNS-then-HTTP double cost. A TCP connect to a
  well-known IP avoids DNS as a failure mode for the probe itself.
- Never raises and never blocks long: short timeout, tried in order.
- `WHISTLE_DICTATE_FORCE_ONLINE=1` / `WHISTLE_DICTATE_FORCE_OFFLINE=1`
  override the probe (tests, airplane-mode debugging, forced local-only).
"""
from __future__ import annotations
import os
import socket

# Well-known, highly-available endpoints. Port 53 (DNS) accepts TCP and is
# rarely firewalled outbound; api.groq.com:443 last so a Groq outage does not
# read as "offline" when the generic internet is fine.
_DEFAULT_HOSTS: tuple[tuple[str, int], ...] = (
    ("1.1.1.1", 53),
    ("8.8.8.8", 53),
    ("api.groq.com", 443),
)


def is_online(timeout: float = 1.5,
              hosts: tuple[tuple[str, int], ...] | None = None) -> bool:
    """True when a TCP connect succeeds within `timeout` seconds per host."""
    if os.environ.get("WHISTLE_DICTATE_FORCE_OFFLINE") == "1":
        return False
    if os.environ.get("WHISTLE_DICTATE_FORCE_ONLINE") == "1":
        return True
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = 1.5
    timeout = max(0.2, min(10.0, timeout))
    for host, port in (hosts or _DEFAULT_HOSTS):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
        except Exception:
            continue
    return False
