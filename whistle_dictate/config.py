"""Config + paths. Mirrors Hex's layout (XDG) but Python-simple."""
from __future__ import annotations
import os
import sys
from pathlib import Path
import tomllib

APP = "whistle-dictate"

def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP

def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP

def state_dir() -> Path:
    # pidfile + result/state files live in the runtime dir (fresh per login)
    base = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    return Path(base) / APP

DEFAULTS = {
    "language": None,          # None = auto-detect; else en/de/fr/es/it/nl/pl
    "keywords": [],            # vocabulary biasing, e.g. ["Siobhan", "Krzysztof"]
    "paste_method": "auto",    # auto | wtype | clipboard | hyprland | stdout
    "transcriber": "auto",     # auto | whistle (local) | groq (cloud Whisper)
    "allow_cloud": True,       # false = never contact Groq; local Whistle only
    "audio_source": "sounddevice",  # mic backend; only "sounddevice" today
    "notifier": "auto",        # auto | noctalia | noop (short OSD feedback)
    "sample_rate": 16000,
    "channels": 1,
    "mic": None,               # None = system default; else sounddevice index or name substring
    "sensitivity": 1.0,        # spectrum gate: >1 opens easier, <1 stricter (0.3..3)
    "overlay": True,           # true = auto card (gtk on Linux); false/"noop" = headless
    "groq_api_key": None,      # or GROQ_API_KEY env; https://console.groq.com/keys
    "groq_model": "whisper-large-v3-turbo",  # or "whisper-large-v3" (best accuracy)
    "groq_base_url": "https://api.groq.com/openai/v1",
    "groq_timeout": 30.0,      # seconds for the cloud request before local fallback
    "online_check_timeout": 1.5,  # seconds for the start-press connectivity probe
}

def load_config() -> dict:
    cfg = dict(DEFAULTS)
    p = config_dir() / "config.toml"
    if p.exists():
        try:
            with p.open("rb") as f:
                user = tomllib.load(f)
            for k, v in user.items():
                if k in cfg:
                    cfg[k] = v
                else:
                    print(f"whistle-dictate: ignoring unknown config key {k!r} in {p}",
                          file=sys.stderr, flush=True)
        except Exception:
            pass
    _validate(cfg, p)
    return cfg


SENSITIVITY_MIN, SENSITIVITY_MAX = 0.3, 3.0


def _validate(cfg: dict, path) -> None:
    """Clamp/coerce known keys so a bad value degrades visibly, not silently."""
    try:
        s = float(cfg.get("sensitivity", 1.0))
    except (TypeError, ValueError):
        print(f"whistle-dictate: bad sensitivity {cfg.get('sensitivity')!r} in {path}; using 1.0",
              file=sys.stderr, flush=True)
        s = 1.0
    if not SENSITIVITY_MIN <= s <= SENSITIVITY_MAX:
        print(f"whistle-dictate: sensitivity {s} out of range "
              f"{SENSITIVITY_MIN}..{SENSITIVITY_MAX}; clamping",
              file=sys.stderr, flush=True)
        s = max(SENSITIVITY_MIN, min(SENSITIVITY_MAX, s))
    cfg["sensitivity"] = s
    ov = cfg.get("overlay", True)
    if not isinstance(ov, (bool, str)):
        print(f"whistle-dictate: overlay must be true/false or a backend name in {path}; using true",
              file=sys.stderr, flush=True)
        cfg["overlay"] = True
    for key in ("transcriber", "audio_source", "notifier", "paste_method"):
        v = cfg.get(key)
        if v is not None and not isinstance(v, str):
            print(f"whistle-dictate: {key} must be a string in {path}; using default",
                  file=sys.stderr, flush=True)
            cfg[key] = DEFAULTS[key]
    # Hard privacy switch: only a real bool enables the cloud. Anything else
    # fails closed (local-only), because a typo must never send audio out.
    ac = cfg.get("allow_cloud", True)
    if not isinstance(ac, bool):
        print(f"whistle-dictate: allow_cloud must be true/false in {path}; "
              f"using false (local-only)", file=sys.stderr, flush=True)
        ac = False
    cfg["allow_cloud"] = ac
    if not ac and cfg.get("transcriber") == "groq":
        print(f"whistle-dictate: transcriber = \"groq\" ignored: allow_cloud = false "
              f"in {path}; using local whistle", file=sys.stderr, flush=True)
    # Groq cloud settings: coerce, never print the key itself.
    gm = cfg.get("groq_model")
    if gm is not None and (not isinstance(gm, str) or not gm.strip()):
        print(f"whistle-dictate: groq_model must be a non-empty string in {path}; using default",
              file=sys.stderr, flush=True)
        cfg["groq_model"] = DEFAULTS["groq_model"]
    gb = cfg.get("groq_base_url")
    if gb is not None and (not isinstance(gb, str) or not gb.strip()):
        print(f"whistle-dictate: groq_base_url must be a non-empty string in {path}; using default",
              file=sys.stderr, flush=True)
        cfg["groq_base_url"] = DEFAULTS["groq_base_url"]
    for key in ("groq_timeout", "online_check_timeout"):
        try:
            v = float(cfg.get(key, DEFAULTS[key]))
        except (TypeError, ValueError):
            print(f"whistle-dictate: bad {key} {cfg.get(key)!r} in {path}; using default",
                  file=sys.stderr, flush=True)
            v = float(DEFAULTS[key])
        lo, hi = (1.0, 300.0) if key == "groq_timeout" else (0.2, 10.0)
        cfg[key] = max(lo, min(hi, v))
    gk = cfg.get("groq_api_key")
    if gk is not None and (not isinstance(gk, str) or not gk.strip()):
        if isinstance(gk, str):
            cfg["groq_api_key"] = None
        else:
            print(f"whistle-dictate: groq_api_key must be a string in {path}; using env",
                  file=sys.stderr, flush=True)
            cfg["groq_api_key"] = None


def sample_rate(cfg: dict) -> int:
    """Validated sample rate (single home for the 16000 default)."""
    return int(cfg.get("sample_rate", 16000))


def paste_method(cfg: dict) -> str:
    """Validated paste method (single home for the 'auto' default)."""
    return cfg.get("paste_method", "auto") or "auto"


def transcriber_name(cfg: dict) -> str:
    """Validated transcriber name (single home for the 'auto' default)."""
    return cfg.get("transcriber", "auto") or "auto"


def allow_cloud(cfg: dict) -> bool:
    """Hard privacy switch: False = never send audio to Groq (local only).

    Missing means allowed (back-compat); a non-bool value fails closed.
    """
    v = (cfg or {}).get("allow_cloud", True)
    return v if isinstance(v, bool) else False


def audio_source_name(cfg: dict) -> str:
    """Validated audio source name (single home for 'sounddevice')."""
    return cfg.get("audio_source", "sounddevice") or "sounddevice"


def notifier_name(cfg: dict) -> str:
    """Validated notifier name (single home for the 'auto' default)."""
    return cfg.get("notifier", "auto") or "auto"


def sensitivity(cfg: dict) -> float:
    """Validated gate sensitivity (already clamped by _validate)."""
    return float(cfg.get("sensitivity", 1.0))


def groq_api_key(cfg: dict) -> str | None:
    """Groq key: config file wins, GROQ_API_KEY env fills in. None = local-only."""
    v = (cfg or {}).get("groq_api_key")
    if isinstance(v, str) and v.strip():
        return v.strip()
    env = os.environ.get("GROQ_API_KEY", "").strip()
    return env or None


def groq_model(cfg: dict) -> str:
    """Validated Groq model id (single home for the turbo default)."""
    m = (cfg or {}).get("groq_model", "whisper-large-v3-turbo")
    if isinstance(m, str) and m.strip():
        return m.strip()
    return "whisper-large-v3-turbo"


def groq_base_url(cfg: dict) -> str:
    """Validated Groq base URL (single home, trailing slash stripped)."""
    b = (cfg or {}).get("groq_base_url", "https://api.groq.com/openai/v1")
    if isinstance(b, str) and b.strip():
        return b.strip().rstrip("/")
    return "https://api.groq.com/openai/v1"


def groq_timeout(cfg: dict) -> float:
    """Validated Groq request timeout (single home for the 30s default)."""
    try:
        return max(1.0, min(300.0, float((cfg or {}).get("groq_timeout", 30.0))))
    except (TypeError, ValueError):
        return 30.0


def online_check_timeout(cfg: dict) -> float:
    """Validated connectivity-probe timeout (single home for the 1.5s default)."""
    try:
        return max(0.2, min(10.0, float((cfg or {}).get("online_check_timeout", 1.5))))
    except (TypeError, ValueError):
        return 1.5

def ensure_dirs() -> tuple[Path, Path, Path]:
    c, d, s = config_dir(), data_dir(), state_dir()
    c.mkdir(parents=True, exist_ok=True)
    d.mkdir(parents=True, exist_ok=True)
    s.mkdir(parents=True, exist_ok=True)
    # seed example config if missing
    example = c / "config.toml"
    if not example.exists():
        example.write_text(
            '# None = auto-detect. Whistle langs: en, de, fr, es, it, nl, pl\n'
            '# language = "en"\n'
            '# vocabulary biasing (Hex calls this Vocabulary)\n'
            '# keywords = ["Siobhan", "Krzysztof"]\n'
            '# paste_method = "auto"  # auto | wtype | clipboard | hyprland | stdout\n'
            '# transcriber = "auto"  # auto (Groq cloud when online, local fallback) | whistle (local-only) | groq (cloud-only)\n'
            '# allow_cloud = false  # hard privacy switch: never send audio to Groq; local only\n'
            '# groq_api_key = "gsk_..."  # or export GROQ_API_KEY; https://console.groq.com/keys\n'
            '# groq_model = "whisper-large-v3-turbo"  # or "whisper-large-v3" for best accuracy\n'
            '# groq_timeout = 30.0  # cloud request seconds before local fallback\n'
            '# online_check_timeout = 1.5  # start-press connectivity probe seconds\n'
            '# audio_source = "sounddevice"  # mic backend (only "sounddevice" today)\n'
            '# notifier = "auto"  # auto | noctalia | noop\n'
            '# mic = null  # pin input: sounddevice index or name substring (see `whistle-dictate devices`)\n'
            '# sensitivity = 1.0  # spectrum gate strictness for noisy rooms\n'
            '# overlay = true  # floating card (gtk on Linux); false = headless\n'
        )
    return c, d, s
