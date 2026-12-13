"""Opt-in Unfiller cleanup between transcription and paste.

Unfiller is a deletion-only disfluency tagger: it marks filler, repetition,
false-start and correction spans, then renders the surviving words. It never
rewrites or reorders text. This adapter loads the exported ONNX int8 encoder
plus its NumPy CRF decoder lazily, so a normal whistle-dictate install does not
import torch, transformers or onnxruntime.

Enable it with ``cleanup = true`` in config.toml. The default model path is the
sibling checkout at ``../unfiller/models/minilm-prompt-v1/onnx``; override with
``cleanup_model`` or ``UNFILLER_ONNX_DIR``.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from . import config

SUPPORTED_LANGUAGES = frozenset({"en", "de", "fr", "hi"})
DEFAULT_MODEL = Path("models/minilm-prompt-v1/onnx")


class CleanupUnavailable(RuntimeError):
    """The opt-in cleaner is enabled but its runtime/model is missing."""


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
    here = Path(__file__).resolve()
    roots = [
        here.parents[2],  # Projects/personal when checked out as a sibling repo
        here.parents[1],
        Path.cwd(),
        Path.cwd().parent,
        Path.home() / "Projects" / "personal",
    ]
    candidates: list[Path] = []
    for root in roots:
        candidate = (root / "unfiller" / DEFAULT_MODEL).resolve()
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def resolve_model_dir(cfg: dict) -> Path | None:
    """First existing export directory, or None."""
    for candidate in _candidate_model_dirs(cfg):
        if (candidate / "runtime.json").is_file():
            return candidate
    return None


def _unfiller_module(model_dir: Path):
    """Import unfiller from an installed package or the sibling checkout."""
    try:
        return importlib.import_module("unfiller.onnx_runtime")
    except ImportError:
        pass
    for parent in (model_dir, *model_dir.parents):
        source = parent / "src" / "unfiller"
        if (source / "onnx_runtime.py").is_file():
            sys.path.insert(0, str(parent / "src"))
            importlib.invalidate_caches()
            return importlib.import_module("unfiller.onnx_runtime")
    raise CleanupUnavailable(
        "unfiller is not installed; set cleanup_model to an Unfiller ONNX "
        "export or install the unfiller package"
    )


def _runtime_available() -> bool:
    return importlib.util.find_spec("onnxruntime") is not None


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
                "cleanup is enabled but onnxruntime is not installed; run "
                '`uv sync --extra cleanup` (or `pip install ".[cleanup]"`)'
            )
        module = _unfiller_module(model_dir)
        if not hasattr(module, "OnnxTagger") or not hasattr(module, "clean_text"):
            raise CleanupUnavailable(
                "the Unfiller checkout is too old for cleanup; update it or "
                "reinstall the unfiller package"
            )
        self.model_dir = model_dir
        self.profile = config.cleanup_profile(cfg)
        self.fallback_language = cfg.get("language")
        self._tagger = module.OnnxTagger(
            model_dir,
            threads=_threads(),
            tokenizer=config.cleanup_tokenizer(cfg),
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
    """Build the opt-in cleaner, or None when ``cleanup`` is off."""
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
        "onnxruntime": _runtime_available(),
    }
