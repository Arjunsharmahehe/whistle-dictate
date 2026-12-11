"""Transcriber factory: name -> implementation.

`get_transcriber(cfg)` is the single home for engine selection:
- "auto" (default): Groq Whisper cloud when `allow_cloud = true`, online, and
  a key is present; otherwise local Whistle. Any cloud failure falls back to
  local, so dictation never fails for network reasons.
- "whistle": local-only (nothing leaves the machine).
- "groq": cloud-only (raises without a key; no silent fallback).
- `allow_cloud = false` (default) overrides all of the above: local Whistle
  only, and no connectivity probe is attempted (hard privacy switch).

Unknown names raise with the available list so future Windows/Mac engines
fail visibly instead of silently falling back.
"""
from __future__ import annotations
import threading

from .base import Transcriber, TranscriptionResult

_AVAILABLE = ("auto", "whistle", "groq")
_lock = threading.Lock()
_default = None
_default_key: tuple | None = None


def available() -> tuple[str, ...]:
    return _AVAILABLE


def effective_name(cfg: dict | None = None) -> str:
    """Configured transcriber after the `allow_cloud = false` override."""
    from .. import config as _config
    if not _config.allow_cloud(cfg or {}):
        return "whistle"
    return str(_config.transcriber_name(cfg or {})).lower()


def create(name: str | None = None, cfg: dict | None = None, **kwargs) -> Transcriber:
    """Build a transcriber by name (no caching)."""
    kind = (name or "auto").lower()
    if kind == "whistle":
        from .whistle import WhistleTranscriber
        return WhistleTranscriber(**kwargs) if kwargs else WhistleTranscriber()
    if kind == "groq":
        from .groq import GroqTranscriber
        merged = dict(cfg or {})
        merged.update(kwargs)
        from .. import config as _config
        return GroqTranscriber(
            api_key=merged.get("api_key", merged.get("groq_api_key",
                              _config.groq_api_key(merged))),
            model=merged.get("model", _config.groq_model(merged)),
            base_url=merged.get("base_url", _config.groq_base_url(merged)),
            timeout=merged.get("timeout", _config.groq_timeout(merged)),
        )
    if kind == "auto":
        from .auto import AutoTranscriber
        merged = dict(cfg or {})
        local = kwargs.pop("local", None)
        remote = kwargs.pop("remote", None)
        online_check = kwargs.pop("online_check", None)
        merged.update(kwargs)
        return AutoTranscriber(cfg=merged, local=local, remote=remote,
                               online_check=online_check)
    raise ValueError(f"unknown transcriber {name!r} (available: {', '.join(_AVAILABLE)})")


def _cache_key(name: str, cfg: dict | None) -> tuple:
    cfg = cfg or {}
    if name == "groq":
        from .. import config as _config
        return (name, _config.groq_api_key(cfg), _config.groq_model(cfg),
                _config.groq_base_url(cfg))
    if name == "auto":
        from .. import config as _config
        return (name, _config.groq_api_key(cfg), _config.groq_model(cfg))
    return (name,)


def get_transcriber(cfg: dict | None = None) -> Transcriber:
    """Shared default engine for production (loaded once, then hot)."""
    global _default, _default_key
    cfg = cfg or {}
    configured = str(cfg.get("transcriber", "auto") or "auto").lower()
    if configured not in _AVAILABLE:
        raise ValueError(f"unknown transcriber {configured!r} "
                         f"(available: {', '.join(_AVAILABLE)})")
    name = effective_name(cfg)
    key = _cache_key(name, cfg)
    with _lock:
        if _default is None or getattr(_default, "name", "") != name or _default_key != key:
            if name == "auto":
                from .auto import AutoTranscriber
                _default = AutoTranscriber(cfg=cfg)
            else:
                _default = create(name, cfg=cfg)
            _default_key = key
        return _default


def transcribe_audio(samples, language=None, keywords=None,
                     word_timestamps=False, engine=None,
                     cfg: dict | None = None) -> dict:
    """Transcribe samples. Pass `engine=` (a Transcriber) in tests."""
    eng = engine or get_transcriber(cfg)
    kw = keywords or None
    res = eng.transcribe(samples, language=language, keywords=kw,
                         word_timestamps=word_timestamps)
    if isinstance(res, TranscriptionResult):
        return res.to_dict()
    return dict(res) if isinstance(res, dict) else {"text": str(res)}


__all__ = ["Transcriber", "TranscriptionResult", "available", "create",
           "effective_name", "get_transcriber", "transcribe_audio"]
