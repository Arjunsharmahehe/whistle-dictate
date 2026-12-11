"""Auto transcriber: Groq cloud when opted in, local Whistle fallback.

Decision tree per `transcribe()` (and mirrored in `__init__` preload):
0. `allow_cloud = false` (default) -> local Whistle, no key read, no probe.
1. No Groq key -> local Whistle immediately (no network probe wasted).
2. Offline (`net.is_online` False) -> local Whistle immediately.
3. Online + key -> try Groq; on ANY failure (timeout, HTTP error, bad JSON,
   empty transcript) fall back to local Whistle.

The `transcribe()` result carries `extra["engine"]` ("groq" or "whistle")
and, on fallback, `extra["fallback"]=True` plus a truncated
`extra["fallback_error"]` — so `status`/history can show what path was used
without ever failing the dictation.

`__init__` preloads the local model in the background worker when it knows
local will be needed (no key, or offline). When online + key it stays cheap
(no 100 MB load) and the local model loads lazily only if Groq fails.
"""
from __future__ import annotations
import threading

from .base import TranscriptionResult

_local_lock = threading.Lock()


def _annotate(result, engine: str, fallback: bool = False,
              fallback_error: str | None = None):
    """Tag a result with the engine path used. Never raises."""
    try:
        extra = {"engine": engine}
        if fallback:
            extra["fallback"] = True
            if fallback_error:
                extra["fallback_error"] = str(fallback_error)[:200]
        if isinstance(result, TranscriptionResult):
            from dataclasses import replace
            merged = {**(result.extra or {}), **extra}
            return replace(result, extra=merged)
        if isinstance(result, dict):
            out = dict(result)
            ex = dict(out.get("extra") or {})
            ex.update(extra)
            out["extra"] = ex
            return out
    except Exception:
        pass
    return result


class AutoTranscriber:
    """Groq-first, Whistle-always transcriber."""

    name = "auto"
    sample_rate = 16000

    def __init__(self, cfg: dict | None = None, local=None, remote=None,
                 online_check=None):
        from .. import config as _config
        from .. import net as _net
        self.cfg = dict(cfg or {})
        self._local = local
        self._remote = remote
        self._online_check = online_check or _net.is_online
        self._remote_init_error: str | None = None

        # Resolve Groq settings (config file wins, env GROQ_API_KEY fills in).
        # `allow_cloud = false` (the default) is a hard switch: no key, no
        # remote, no probe.
        self._cloud_allowed = _config.allow_cloud(self.cfg)
        if self._cloud_allowed:
            try:
                self._groq_key = _config.groq_api_key(self.cfg)
            except Exception:
                self._groq_key = None
        else:
            self._groq_key = None
        try:
            self._online_timeout = float(
                self.cfg.get("online_check_timeout", 1.5))
        except (TypeError, ValueError):
            self._online_timeout = 1.5

        # Preload the local model now when we know we will need it: this
        # __init__ runs in the worker's background loader thread while the
        # user is still speaking, so the model is hot by stop time.
        if self._local is None and self._should_preload_local():
            try:
                self._get_local()
            except Exception:
                pass  # load errors surface at transcribe() time as result dicts

    def _should_preload_local(self) -> bool:
        if not self._cloud_allowed or not self._groq_key:
            return True
        try:
            online = bool(self._online_check(timeout=self._online_timeout))
        except Exception:
            return True  # probe broken -> assume offline, have local ready
        return not online

    def _get_local(self):
        if self._local is None:
            with _local_lock:
                if self._local is None:
                    from . import create as _create
                    self._local = _create("whistle")
        return self._local

    def _get_remote(self):
        if not self._cloud_allowed:
            return None
        if self._remote is not None:
            return self._remote
        if self._remote_init_error is not None:
            return None
        if not self._groq_key:
            return None
        try:
            from . import create as _create
            from .. import config as _config
            self._remote = _create(
                "groq",
                api_key=self._groq_key,
                model=_config.groq_model(self.cfg),
                base_url=_config.groq_base_url(self.cfg),
                timeout=_config.groq_timeout(self.cfg),
            )
        except Exception as e:
            self._remote_init_error = str(e)
            return None
        return self._remote

    def _is_online(self) -> bool:
        try:
            return bool(self._online_check(timeout=self._online_timeout))
        except Exception:
            return False

    def transcribe(self, samples, language: str | None = None,
                   keywords: list[str] | None = None,
                   word_timestamps: bool = False):
        remote = self._get_remote()
        if remote is None:
            return _annotate(
                self._get_local().transcribe(
                    samples, language=language, keywords=keywords,
                    word_timestamps=word_timestamps),
                "whistle", fallback=False)
        if not self._is_online():
            return _annotate(
                self._get_local().transcribe(
                    samples, language=language, keywords=keywords,
                    word_timestamps=word_timestamps),
                "whistle", fallback=True,
                fallback_error="offline — local fallback")
        try:
            res = remote.transcribe(
                samples, language=language, keywords=keywords,
                word_timestamps=word_timestamps)
            # Empty cloud transcript -> try local before giving up; local may
            # hear short clips the API discards.
            text = (res.text if isinstance(res, TranscriptionResult)
                    else res.get("text", "") if isinstance(res, dict) else str(res))
            if not (text or "").strip():
                raise RuntimeError("empty cloud transcript")
            return _annotate(res, "groq")
        except Exception as e:
            local_res = self._get_local().transcribe(
                samples, language=language, keywords=keywords,
                word_timestamps=word_timestamps)
            return _annotate(local_res, "whistle", fallback=True,
                             fallback_error=e)
