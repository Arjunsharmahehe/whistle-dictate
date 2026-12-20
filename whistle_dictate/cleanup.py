"""Built-in Unfiller cleanup between transcription and paste.

Unfiller is a deletion-only disfluency tagger: it marks filler, repetition,
false-start and correction spans, then renders the surviving words. It never
rewrites or reorders text. The runtime and pruned ONNX int8 model are bundled
with whistle-dictate and load lazily, so startup does not import torch,
transformers or onnxruntime.

Cleanup is enabled by default; set ``cleanup = false`` in config.toml to
disable it. Override the bundled model with ``cleanup_model`` or
``UNFILLER_ONNX_DIR``.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path

from . import config

SUPPORTED_LANGUAGES = frozenset({"en", "de", "fr", "hi"})
BUNDLED_MODEL = Path(__file__).resolve().parent / "models" / "unfiller"


class CleanupUnavailable(RuntimeError):
    """The cleaner is enabled but its bundled runtime or model is missing."""


@dataclass(frozen=True)
class CleanupResult:
    text: str
    applied: bool
    language: str | None = None
    reason: str | None = None

    def as_dict(self) -> dict:
        out = {"applied": self.applied}
        if self.language:
            out["language"] = self.language
        if self.reason:
            out["reason"] = self.reason
        return out


def _expand(path: str | Path) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(path)))).resolve()


def _candidate_model_dirs(cfg: dict) -> list[Path]:
    configured = config.cleanup_model(cfg)
    if configured:
        return [_expand(configured)]
    env = os.environ.get("UNFILLER_ONNX_DIR", "").strip()
    if env:
        return [_expand(env)]
    return [BUNDLED_MODEL]


def resolve_model_dir(cfg: dict) -> Path | None:
    """First existing export directory, or None."""
    for candidate in _candidate_model_dirs(cfg):
        if (candidate / "runtime.json").is_file():
            return candidate
    return None


def _unfiller_module():
    """Import the bundled Torch-free ONNX runtime lazily."""
    try:
        return importlib.import_module(f"{__package__}._unfiller.onnx_runtime")
    except ImportError as error:
        raise CleanupUnavailable(
            "bundled Unfiller runtime is missing; reinstall whistle-dictate"
        ) from error


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _runtime_available() -> bool:
    return _has_module("onnxruntime") and _has_module("tokenizers")


def _threads() -> int:
    return max(1, min(4, os.cpu_count() or 1))


class UnfillerCleaner:
    """Lazy ONNX Unfiller tagger with a fail-open cleanup contract."""

    def __init__(self, cfg: dict) -> None:
        model_dir = resolve_model_dir(cfg)
        if model_dir is None:
            candidates = ", ".join(str(path) for path in _candidate_model_dirs(cfg))
            raise CleanupUnavailable(
                "cleanup is enabled but no Unfiller ONNX export was found. "
                f"Looked in: {candidates}. Set cleanup_model or UNFILLER_ONNX_DIR."
            )
        if not _runtime_available():
            raise CleanupUnavailable(
                "cleanup is enabled but its runtime dependencies are missing; "
                "run `uv sync` (needs onnxruntime and tokenizers)"
            )
        tokenizer = config.cleanup_tokenizer(cfg)
        if (
            tokenizer == "full"
            and not (model_dir / "tokenizer" / "tokenizer.json").is_file()
        ):
            raise CleanupUnavailable(
                "cleanup_tokenizer = 'full' needs a model directory with a "
                "full tokenizer; the bundled model ships the pruned tokenizer"
            )
        module = _unfiller_module()
        if not hasattr(module, "OnnxTagger") or not hasattr(module, "clean_text"):
            raise CleanupUnavailable(
                "bundled Unfiller runtime is incomplete; reinstall whistle-dictate"
            )
        self.model_dir = model_dir
        self.profile = config.cleanup_profile(cfg)
        self.fallback_language = cfg.get("language")
        self._tagger = module.OnnxTagger(
            model_dir,
            threads=_threads(),
            tokenizer=tokenizer,
        )
        self._clean_text = module.clean_text

    def clean(self, text: str, language: str | None = None) -> CleanupResult:
        if not text.strip():
            return CleanupResult(text, False, language, "empty transcript")
        lang = language or self.fallback_language
        if not lang:
            return CleanupResult(text, False, language, "language unknown")
        lang = str(lang).lower()
        if lang not in SUPPORTED_LANGUAGES:
            return CleanupResult(text, False, lang, "unsupported language")
        try:
            cleaned = self._clean_text(
                self._tagger, text, lang, strict=self.profile == "strict"
            )
        except Exception as error:  # fail open: raw text is better than no paste
            return CleanupResult(text, False, lang, f"error: {error}")
        if not cleaned.strip():
            return CleanupResult(text, False, lang, "empty cleanup result")
        return CleanupResult(cleaned, cleaned != text, lang)


def cleanup_enabled(cfg: dict) -> bool:
    return config.cleanup_enabled(cfg)


def get_cleaner(cfg: dict) -> UnfillerCleaner | None:
    """Build the cleaner, or None when ``cleanup = false`` disables it."""
    if not config.cleanup_enabled(cfg):
        return None
    return UnfillerCleaner(cfg)


def cleanup_status(cfg: dict) -> dict:
    """Cheap status payload for ``whistle-dictate status`` (no model load)."""
    enabled = config.cleanup_enabled(cfg)
    model_dir = resolve_model_dir(cfg) if enabled else None
    return {
        "enabled": enabled,
        "model": str(model_dir) if model_dir else None,
        "profile": config.cleanup_profile(cfg),
        "tokenizer": config.cleanup_tokenizer(cfg),
        "onnxruntime": _has_module("onnxruntime"),
        "tokenizers": _has_module("tokenizers"),
        "runtime": _runtime_available(),
    }
