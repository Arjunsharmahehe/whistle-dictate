"""Shared decode policy for interactive, script and ONNX text cleanup.

Every production path should threshold model marginals and apply the safety
guard through these helpers so calibration cannot drift between ``clean_text``,
``scripts/decode.py`` and ``scripts/eval_all.py``.
"""

from __future__ import annotations

from collections.abc import Mapping

from .guards import GuardStats, apply_guards, is_marker_atom
from .schema import DELETE, KEEP, Record

THRESHOLD = 0.5
MARKER_THRESHOLD = 0.45
# High-confidence override for spans the lexical guard would otherwise veto.
# Chosen on dev plus the prompt/hard/developer quality holdouts (test was not
# used for selection). The guard itself still refuses to override protected or
# literal atoms, marker hard negatives and multiword discourse markers.
GUARD_CONFIDENCE_BY_LANG = {
    "en": 0.995,
    "de": 0.98,
    "fr": 0.99,
    "hi": 0.95,
}
# Fallback for languages without a calibrated per-language value.
GUARD_CONFIDENCE = 0.995
# Content words deleted with a marginal below the per-language value are
# restored. French is set slightly higher (dev-calibrated, no measured change
# outside dev fr): mid-confidence French content deletions skew imprecise.
CONTENT_THRESHOLDS = {"en": 0.7, "de": 0.7, "fr": 0.8, "hi": 0.9}
LANGUAGES = ("en", "de", "fr", "hi")
DEFAULT_GUARD = "safe"


def parse_threshold_map(value: str, *, name: str = "content threshold") -> dict[str, float]:
    """Parse ``lang=value`` comma-separated threshold overrides."""

    thresholds: dict[str, float] = {}
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"invalid {name} entry {item!r}; expected lang=value")
        language, raw = item.split("=", 1)
        thresholds[language.strip()] = float(raw)
    return thresholds


def parse_content_map(value: str) -> dict[str, float]:
    """Parse ``en=0.7,de=0.7,...`` into a language -> threshold mapping."""

    return parse_threshold_map(value)


def parse_guard_confidence_map(value: str) -> dict[str, float]:
    """Parse ``en=0.995,de=0.98,...`` into guard-confidence overrides."""

    return parse_threshold_map(value, name="guard confidence")


def resolve_guard_confidence(
    lang: str,
    guard_confidence: float | None = None,
    guard_confidence_map: Mapping[str, float] | None = None,
) -> float | None:
    """Resolve a global override, a per-language map, or calibrated defaults."""

    if guard_confidence is not None:
        return guard_confidence
    if guard_confidence_map is not None:
        return guard_confidence_map.get(lang, GUARD_CONFIDENCE)
    return GUARD_CONFIDENCE_BY_LANG.get(lang, GUARD_CONFIDENCE)


def labels_from_probabilities(
    record: Record,
    probabilities: list[float],
    lang: str | None = None,
    *,
    threshold: float = THRESHOLD,
    marker_threshold: float | None = MARKER_THRESHOLD,
) -> list[int]:
    """Threshold CRF marginals into KEEP/DELETE labels before the guard."""

    language = lang or record.lang
    labels: list[int] = []
    for atom, value in zip(record.atoms, probabilities, strict=True):
        delete = value >= threshold or (
            marker_threshold is not None
            and value >= marker_threshold
            and is_marker_atom(atom, language)
        )
        labels.append(DELETE if delete else KEEP)
    return labels


def _content_confidence_threshold(
    lang: str,
    content_confidence: float | None,
    content_confidence_map: Mapping[str, float] | None,
) -> float | None:
    if content_confidence_map is not None:
        return content_confidence_map.get(lang, content_confidence)
    return content_confidence


def guard_labels(
    record: Record,
    labels: list[int],
    probabilities: list[float] | None = None,
    *,
    guard: str = DEFAULT_GUARD,
    stats: GuardStats | None = None,
    guard_confidence: float | None = None,
    guard_confidence_map: Mapping[str, float] | None = None,
    content_confidence: float | None = None,
    content_confidence_map: Mapping[str, float] | None = None,
    marker_threshold: float | None = MARKER_THRESHOLD,
    lang: str | None = None,
) -> list[int]:
    """Apply the configured safety guard to already-thresholded labels."""

    if guard == "none":
        return list(labels)
    language = lang or record.lang
    return apply_guards(
        record,
        labels,
        mode=guard,
        stats=stats,
        confidence=probabilities,
        confidence_threshold=resolve_guard_confidence(
            language, guard_confidence, guard_confidence_map
        ),
        content_confidence_threshold=_content_confidence_threshold(
            language, content_confidence, content_confidence_map
        ),
        marker_confidence_threshold=marker_threshold,
    )


def decode_record(
    record: Record,
    probabilities: list[float],
    *,
    labels: list[int] | None = None,
    lang: str | None = None,
    threshold: float = THRESHOLD,
    marker_threshold: float | None = MARKER_THRESHOLD,
    guard: str = DEFAULT_GUARD,
    guard_confidence: float | None = None,
    guard_confidence_map: Mapping[str, float] | None = None,
    content_confidence: float | None = None,
    content_confidence_map: Mapping[str, float] | None = None,
    stats: GuardStats | None = None,
) -> list[int]:
    """Run the full production decode policy for one record.

    ``labels`` may be supplied when a caller decoded a path (for example CRF
    Viterbi) instead of thresholding marginals; the guard still receives the
    marginals for confidence checks.
    """

    language = lang or record.lang
    if labels is None:
        labels = labels_from_probabilities(
            record,
            probabilities,
            language,
            threshold=threshold,
            marker_threshold=marker_threshold,
        )
    return guard_labels(
        record,
        labels,
        probabilities,
        guard=guard,
        stats=stats,
        guard_confidence=guard_confidence,
        guard_confidence_map=guard_confidence_map,
        content_confidence=content_confidence,
        content_confidence_map=content_confidence_map,
        marker_threshold=marker_threshold,
        lang=language,
    )
