"""Dictation pipeline: samples in, result out.

This is the record→transcribe→cleanup→history→paste decision chain that used
to live inline in `cmd__record`, wired directly to the `get_whistle()` global,
the real `paste_text`, and real history. Nothing here touches the mic, the
model, or Hyprland: every side effect arrives as an injected callable, so the
whole flow — including every discard and fallback path — runs in tests with a
stub engine in milliseconds.

Conventions:
- `engine`: a `Transcriber` (see `transcribers/base.py`) or anything with
  `.transcribe(samples, language, keywords)` returning either a
  `TranscriptionResult` or the legacy `{"text", "language", ...}` dict
  (a `WhistleTranscriber`, or a stub in tests).
- `cleanup(text, language)`: optional text filter returning a string or a
  `CleanupResult` (real: `cleanup.UnfillerCleaner`). Failures keep raw text.
- `remember(entry)`: records one history entry (real: `history.append`).
- `paste(text, method)`: returns a `PasteResult` (real: `paste.paste_text`,
  or `paste_backends.paste_with`).
- result dicts keep the on-disk shape the CLI already uses:
  `{"ok": True, "text", "method", "delivered", "language"}` or
  `{"ok": False, "reason"}` / `{"ok": False, "error"}`.
"""
from __future__ import annotations

from .config import paste_method as _paste_method

MIN_SAMPLES = 1600


def empty_clip(reason: str = "discarded: silent clip") -> dict:
    """Result constructor: nothing worth transcribing was recorded."""
    return {"ok": False, "reason": reason}


def load_error(err) -> dict:
    """Result constructor: the engine itself failed to load."""
    return {"ok": False, "error": f"model load failed: {err}"}


def _coerce_result(res) -> dict:
    """Accept TranscriptionResult or legacy dict; always return a plain dict."""
    if res is None:
        return {}
    if hasattr(res, "to_dict") and callable(getattr(res, "to_dict")):
        try:
            return dict(res.to_dict())
        except Exception:
            pass
    if isinstance(res, dict):
        return res
    try:
        return {"text": str(res)}
    except Exception:
        return {}


def transcribe_samples(samples, *, sample_rate: int, cfg: dict, engine) -> dict:
    """Transcribe, mapping every expected failure to a result dict (no raise)."""
    if samples is None or len(samples) < MIN_SAMPLES:
        return empty_clip()
    try:
        res = _coerce_result(engine.transcribe(
            samples, language=cfg.get("language"),
            keywords=cfg.get("keywords") or None))
    except Exception as e:
        return {"ok": False, "error": str(e)}
    text = (res.get("text") or "").strip()
    if not text:
        return empty_clip()
    extra = res.get("extra") or {}
    return {"ok": True, "text": text, "language": res.get("language"),
            "duration_s": round(len(samples) / sample_rate, 2),
            "ttft_ms": res.get("ttft_ms"), "decode_tps": res.get("decode_tps"),
            "engine": extra.get("engine"),
            "fallback": extra.get("fallback", False),
            "fallback_error": extra.get("fallback_error")}


def _apply_cleanup(cleanup, text: str, language: str | None) -> tuple[str, dict | None]:
    """Apply the built-in cleaner, failing open to the raw transcript."""
    if cleanup is None:
        return text, None
    try:
        function = getattr(cleanup, "clean", cleanup)
        outcome = function(text, language)
    except Exception as error:
        return text, {"applied": False, "error": str(error)}
    if isinstance(outcome, str):
        cleaned = outcome
        info = {"applied": cleaned != text}
    elif hasattr(outcome, "text"):
        cleaned = outcome.text
        info = outcome.as_dict() if hasattr(outcome, "as_dict") else {
            "applied": cleaned != text}
    else:
        return text, {"applied": False, "error": "cleanup returned no text"}
    if not cleaned.strip():
        return text, {**info, "applied": False, "reason": "empty cleanup result"}
    return cleaned, info


def complete(samples, *, sample_rate: int, cfg: dict, engine,
             remember, paste, cleanup=None) -> dict:
    """Full chain: transcribe → cleanup → history → paste.

    ``cleanup`` is an optional ``callable(text, language)``. It runs after the
    transcriber and before history/paste, so the raw transcript is never what
    gets typed. A cleanup failure keeps the raw text and is reported in the
    result; it never blocks a dictation.
    """
    res = transcribe_samples(samples, sample_rate=sample_rate, cfg=cfg,
                             engine=engine)
    if not res.get("ok"):
        return res
    text, cleanup_info = _apply_cleanup(cleanup, res["text"], res.get("language"))
    entry = {"text": text, "language": res.get("language"),
             "duration_s": res.get("duration_s"),
             "ttft_ms": res.get("ttft_ms"),
             "decode_tps": res.get("decode_tps"),
             "engine": res.get("engine")}
    if cleanup_info is not None:
        entry["cleanup"] = cleanup_info
    remember(entry)
    pr = paste(text, _paste_method(cfg))
    result = {"ok": True, "text": text, "method": pr.method,
              "delivered": pr.delivered, "language": res.get("language"),
              "engine": res.get("engine"), "fallback": res.get("fallback", False)}
    if cleanup_info is not None:
        result["cleanup"] = cleanup_info
    return result
