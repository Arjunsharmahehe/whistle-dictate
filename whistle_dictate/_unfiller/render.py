"""Deletion-only rendering and normalized comparison helpers."""

from __future__ import annotations

import unicodedata

from .schema import DELETE, Record


def normalize_word(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def render(record: Record, labels: list[int], *, strip: bool = True) -> str:
    """Delete labelled atoms and return the surviving text.

    Each deleted atom takes its trailing whitespace with it, so no extra spaces
    are introduced. Surviving atoms are never reordered or rewritten.
    """

    if len(labels) != len(record.atoms):
        raise ValueError(f"{record.id}: expected {len(record.atoms)} labels, got {len(labels)}")

    pieces = [record.leading]
    last_char: str | None = None
    keep = [label != DELETE for label in labels]

    for index, (atom, kept) in enumerate(zip(record.atoms, keep, strict=True)):
        if kept:
            pieces.append(atom.text)
            pieces.append(atom.space)
            if atom.text:
                last_char = atom.text[-1]
            if atom.space:
                last_char = atom.space[-1]
            continue
        if not atom.space:
            continue
        next_kept_word = next(
            (
                candidate
                for candidate, candidate_kept in zip(
                    record.atoms[index + 1 :], keep[index + 1 :], strict=True
                )
                if candidate_kept and candidate.is_word
            ),
            None,
        )
        if next_kept_word is not None and last_char is not None and not last_char.isspace():
            pieces.append(atom.space)
            last_char = atom.space[-1]

    text = "".join(pieces)
    return text.strip() if strip else text


def word_key(record: Record, labels: list[int]) -> tuple[str, ...]:
    """Normalized word sequence used for exact-match comparison.

    Punctuation is ignored, matching DISCO's word-level fluent sentences.
    """

    return tuple(
        normalize_word(atom.text)
        for atom, label in zip(record.atoms, labels, strict=True)
        if atom.is_word and label != DELETE
    )


def matches_gold(record: Record, predicted_labels: list[int]) -> bool:
    return word_key(record, predicted_labels) == word_key(record, record.labels)
