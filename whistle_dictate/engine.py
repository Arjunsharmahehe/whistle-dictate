"""Whistle engine behind a seam (back-compat shim).

New code should use `whistle_dictate.transcribers` (the `Transcriber`
protocol + `get_transcriber` factory). This module stays so existing
imports (`engine.get_whistle`, `engine.WhistleEngine`,
`engine.transcribe_audio`) keep working on Hyprland unchanged.
"""
from __future__ import annotations

import threading

from .transcribers.base import Transcriber, TranscriptionResult
from .transcribers.whistle import WhistleEngine, WhistleTranscriber
from .transcribers import available, create, get_transcriber, transcribe_audio

_lock = threading.Lock()
_whistle = None


def get_whistle(cfg: dict | None = None):
    """Back-compat: always the shared local Whistle engine (never auto/groq)."""
    global _whistle
    with _lock:
        if _whistle is None:
            _whistle = create("whistle")
        return _whistle


__all__ = ["Transcriber", "TranscriptionResult", "WhistleEngine",
           "WhistleTranscriber", "available", "create", "get_transcriber",
           "get_whistle", "transcribe_audio"]
