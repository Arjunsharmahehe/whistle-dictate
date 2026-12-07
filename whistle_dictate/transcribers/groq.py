"""Groq Whisper transcriber: cloud fallback for higher accuracy.

OpenAI-compatible endpoint behind `https://api.groq.com/openai/v1`:
POST /audio/transcriptions with multipart audio + `model`.

Stdlib only (`urllib` + `wave`) so `import whistle_dictate` stays light and
no new dependency is needed. Audio is 16 kHz mono float32 in memory, encoded
to 16-bit PCM WAV bytes for upload — dictations are seconds long (~32 KB/s),
well under Groq's 25 MB free-tier limit.

Config (see `config.py`):
- `groq_api_key` (or `GROQ_API_KEY` env) — required, never logged.
- `groq_model` — default `whisper-large-v3-turbo` (fast, cheap); use
  `whisper-large-v3` for best accuracy.
- `groq_timeout` — seconds for the HTTPS request (default 30).
- `groq_base_url` — override for tests/proxies.

Any failure (no key, timeout, HTTP error, bad JSON, empty transcript)
raises — `AutoTranscriber` catches it and falls back to local Whistle.
"""
from __future__ import annotations
import io
import json
import os
import urllib.request
import urllib.error
import uuid
import wave

from .base import TranscriptionResult

GROQ_DEFAULT_MODEL = "whisper-large-v3-turbo"
GROQ_ACCURATE_MODEL = "whisper-large-v3"
GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_DEFAULT_TIMEOUT = 30.0


def _user_agent() -> str:
    """Honest app UA. Cloudflare in front of api.groq.com 403s (error 1010)
    the stdlib default `Python-urllib/*` UA, so identify the app instead."""
    try:
        from importlib.metadata import version
        ver = version("whistle-dictate")
    except Exception:
        ver = "0.1.0"
    return f"whistle-dictate/{ver}"


def _api_key(explicit: str | None = None) -> str | None:
    key = (explicit or "").strip() if explicit else ""
    if not key:
        key = (os.environ.get("GROQ_API_KEY") or "").strip()
    return key or None


def samples_to_wav_bytes(samples, sample_rate: int = 16000) -> bytes:
    """Encode mono float32 (-1..1) samples to 16-bit PCM WAV bytes."""
    import numpy as np
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    x = np.clip(x, -1.0, 1.0)
    pcm = (x * 32767.0).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm)
    return buf.getvalue()


def _encode_multipart(fields: dict, file_bytes: bytes,
                      filename: str = "dictation.wav") -> tuple[bytes, str]:
    """Build multipart/form-data body. Returns (body, content_type)."""
    boundary = uuid.uuid4().hex
    buf = io.BytesIO()
    for name, value in fields.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            for v in value:
                buf.write(f"--{boundary}\r\n".encode())
                buf.write(
                    f'Content-Disposition: form-data; name="{name}[]"\r\n\r\n'.encode())
                buf.write(f"{v}\r\n".encode())
            continue
        buf.write(f"--{boundary}\r\n".encode())
        buf.write(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        buf.write(f"{value}\r\n".encode())
    buf.write(f"--{boundary}\r\n".encode())
    buf.write(
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode())
    buf.write(b"Content-Type: audio/wav\r\n\r\n")
    buf.write(file_bytes)
    buf.write(f"\r\n--{boundary}--\r\n".encode())
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


class GroqTranscriber:
    """Cloud Whisper transcription via the Groq API."""

    name = "groq"
    sample_rate = 16000

    def __init__(self, api_key: str | None = None,
                 model: str | None = None,
                 base_url: str | None = None,
                 timeout: float | None = None):
        key = _api_key(api_key)
        if not key:
            raise ValueError(
                "Groq API key missing: set groq_api_key in config.toml "
                "or GROQ_API_KEY env (https://console.groq.com/keys)")
        self.api_key = key
        self.model = (model or GROQ_DEFAULT_MODEL).strip() or GROQ_DEFAULT_MODEL
        base = (base_url or GROQ_DEFAULT_BASE_URL).strip() or GROQ_DEFAULT_BASE_URL
        self.base_url = base.rstrip("/")
        try:
            self.timeout = float(timeout) if timeout is not None else GROQ_DEFAULT_TIMEOUT
        except (TypeError, ValueError):
            self.timeout = GROQ_DEFAULT_TIMEOUT
        self.timeout = max(1.0, min(300.0, self.timeout))

    def _post(self, wav_bytes: bytes, fields: dict) -> dict:
        body, content_type = _encode_multipart(fields, wav_bytes)
        url = f"{self.base_url}/audio/transcriptions"
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": content_type,
            "User-Agent": _user_agent(),
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", 200)
                raw = resp.read()
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            raise RuntimeError(f"Groq API HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Groq API unreachable: {e.reason}") from e
        if status >= 400:
            raise RuntimeError(f"Groq API HTTP {status}")
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise RuntimeError(f"Groq API bad JSON response: {e}") from e
        if isinstance(data, str):
            return {"text": data}
        if not isinstance(data, dict):
            raise RuntimeError("Groq API unexpected response shape")
        return data

    def transcribe(self, samples, language: str | None = None,
                   keywords: list[str] | None = None,
                   word_timestamps: bool = False) -> TranscriptionResult:
        wav = samples_to_wav_bytes(samples, self.sample_rate)
        # ~32 KB/s at 16k mono 16-bit; guard against absurd uploads.
        if len(wav) > 100 * 1024 * 1024:
            raise RuntimeError("clip too large for Groq API (100 MB cap)")
        fields: dict = {
            "model": self.model,
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if language:
            fields["language"] = language
        if keywords:
            prompt = ", ".join(k.strip() for k in keywords if k and k.strip())
            if prompt:
                fields["prompt"] = prompt[:200]
        if word_timestamps:
            fields["timestamp_granularities"] = ["word", "segment"]
        data = self._post(wav, fields)
        text = str(data.get("text") or "").strip()
        if not text:
            raise RuntimeError("Groq API returned empty transcript")
        words = data.get("words")
        return TranscriptionResult(
            text=text,
            language=data.get("language") or language,
            words=words,
            extra={"engine": "groq", "model": self.model},
        )
