"""Lossless atomization.

An atom is a word or punctuation token with exact character offsets and the
whitespace that follows it. Rendering the kept atoms reproduces a byte-exact
subsequence of the source, which is the core safety property of Unfiller.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace

URL_RE = re.compile(r"(?:https?://|www\.)[^\s]+", re.IGNORECASE)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PATH_RE = re.compile(r"(?:~|\.{1,2})?/[A-Za-z0-9_.\-/]+")

# Developer text adds token classes that must never be deleted, even when the
# tagger is confident. These are deliberately broad: keeping a real word is
# recoverable, deleting ``--force`` or a path is not.
_PROTECTED_PATTERNS = (
    # CLI flags: --force, --no-cache, -rf, --color=always
    re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*(?:=\S+)?"),
    # Environment variables and assignments: DEBUG=1, API_KEY=...
    re.compile(r"\b[A-Za-z_][\w.]*=\S+"),
    # Function calls: foo(), obj.method(), fn(arg)
    re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\([^()\s]*\)"),
    # snake_case, SCREAMING_SNAKE_CASE
    re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b"),
    # camelCase and PascalCase mixed identifiers
    re.compile(r"\b[a-z][a-z0-9]*(?:[A-Z][A-Za-z0-9]*)+\b"),
    re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+\b"),
    # Relative paths and dotted modules: src/unfiller/guards.py, os.path.join
    re.compile(r"\b[A-Za-z_][\w.-]*(?:/[\w.-]+)+(?:\.\w+)?/?"),
    # Hostnames/IPs with ports: localhost:8080, 10.0.0.1:443
    re.compile(r"\b[\w.-]+:\d{2,5}\b"),
    # Ticket/issue ids: JIRA-2297, GH-123
    re.compile(r"\b[A-Z][A-Z0-9]{1,}-\d+\b"),
    # C++, C#, F#, 0x1F, x86_64-style code tokens
    re.compile(r"(?<!\w)[A-Za-z]\+{1,2}(?!\w)"),
    re.compile(r"(?<!\w)[A-Za-z]#(?!\w)"),
    re.compile(r"(?<!\w)0x[0-9A-Fa-f]+(?!\w)"),
    # Versions: v2.3.1, 1.2.0-rc1
    re.compile(r"\bv?\d+(?:\.\d+){1,3}(?:[-+][\w.]+)?\b", re.IGNORECASE),
    # Source-code file names
    re.compile(
        r"\b[\w.-]+\.(?:py|pyi|js|mjs|cjs|ts|tsx|jsx|go|rs|java|kt|kts|c|h|cc|cpp|hpp"
        r"|cs|rb|php|swift|sh|bash|zsh|fish|toml|yaml|yml|json|jsonl|md|txt|log|csv"
        r"|sql|html|css|scss|sass|lock|ini|cfg|conf|env|dockerfile)\b",
        re.IGNORECASE,
    ),
)

_QUOTE_PATTERNS = (
    re.compile(r'"[^"\n]*"'),
    re.compile(r"“[^”\n]*”"),
    re.compile(r"„[^“\n]*“"),
    re.compile(r"‘[^’\n]*’"),
    re.compile(r"«[^»\n]*»"),
    re.compile(r"‹[^›\n]*›"),
    # Single quotes only when they are delimiters, not apostrophes.
    re.compile(r"(?<![\w])'[^'\n]+'(?![\w])"),
)
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")

_TRAILING_URL_PUNCT = ".,;:!?)]}\"'»”’"
_APOSTROPHES = "'’ʼ"
_WORD_HYPHENS = "-\u2011"
_DIGIT_SEPARATORS = ".,:"
_FORMAT_MARKS = "\u200c\u200d"


@dataclass(frozen=True)
class Atom:
    """A single atom with the exact bytes around it.

    ``space`` is the whitespace between this atom and the next one. It belongs
    to this atom so that deleting an atom also removes its trailing separator.
    """

    text: str
    start: int
    end: int
    kind: str = "word"
    space: str = ""
    protected: bool = False
    marker: bool = False
    literal: bool = False

    def to_dict(self) -> dict:
        data = {
            "text": self.text,
            "start": self.start,
            "end": self.end,
            "kind": self.kind,
            "space": self.space,
        }
        if self.protected:
            data["protected"] = True
        if self.marker:
            data["marker"] = True
        if self.literal:
            data["literal"] = True
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Atom:
        return cls(
            text=str(data["text"]),
            start=int(data["start"]),
            end=int(data["end"]),
            kind=str(data.get("kind", "word")),
            space=str(data.get("space", "")),
            protected=bool(data.get("protected", False)),
            marker=bool(data.get("marker", False)),
            literal=bool(data.get("literal", False)),
        )

    @property
    def is_word(self) -> bool:
        return self.kind == "word"


def _is_word_char(char: str) -> bool:
    return char == "_" or char in _FORMAT_MARKS or unicodedata.category(char)[0] in {"L", "N", "M"}


def _looks_protected(text: str) -> bool:
    """Conservative protected-span heuristic.

    Numbers, URLs, emails, paths and acronyms must survive cleanup. Names are
    handled by the evaluation heuristic, not marked here, because casing is not
    reliable in German or at sentence start.
    """

    return any(char.isdigit() for char in text) or (
        len(text) > 1 and text.isupper() and any(char.isalpha() for char in text)
    )


def _literal_ranges(text: str) -> list[tuple[int, int]]:
    """Ranges inside quotes, backticks or fenced code.

    These are metalinguistic mentions, not disfluencies. Deleting a quoted
    ``"um"`` changes what the speaker said.
    """

    ranges: list[tuple[int, int]] = []
    fenced: list[tuple[int, int]] = []
    for match in _FENCED_CODE_RE.finditer(text):
        fenced.append((match.start(), match.end()))
    ranges.extend(fenced)

    covered = list(fenced)
    for match in _INLINE_CODE_RE.finditer(text):
        if any(start <= match.start() < end for start, end in covered):
            continue
        ranges.append((match.start(), match.end()))

    for pattern in _QUOTE_PATTERNS:
        ranges.extend((match.start(), match.end()) for match in pattern.finditer(text))
    return ranges


def _protected_ranges(text: str) -> list[tuple[int, int]]:
    """Return character ranges that must be kept verbatim."""

    ranges: list[tuple[int, int]] = []
    for pattern in _PROTECTED_PATTERNS:
        ranges.extend((match.start(), match.end()) for match in pattern.finditer(text))
    ranges.extend(_literal_ranges(text))
    return ranges


def _mark_protected(atoms: list[Atom], text: str) -> list[Atom]:
    ranges = _protected_ranges(text)
    literal_ranges = _literal_ranges(text)
    if not ranges:
        return atoms
    marked: list[Atom] = []
    for atom in atoms:
        literal = any(atom.start < end and atom.end > start for start, end in literal_ranges)
        protected = (
            atom.protected
            or literal
            or any(atom.start < end and atom.end > start for start, end in ranges)
        )
        if protected or literal:
            marked.append(replace(atom, protected=protected, literal=literal))
        else:
            marked.append(atom)
    return marked


def _consume_word(text: str, start: int) -> int:
    i = start
    n = len(text)
    while i < n:
        char = text[i]
        if _is_word_char(char):
            i += 1
            continue
        if char in _APOSTROPHES and i > start and i + 1 < n and _is_word_char(text[i + 1]):
            i += 1
            continue
        if char in _WORD_HYPHENS and i > start and i + 1 < n and _is_word_char(text[i + 1]):
            i += 1
            continue
        if (
            char in _DIGIT_SEPARATORS
            and i > start
            and i + 1 < n
            and text[i - 1].isdigit()
            and text[i + 1].isdigit()
        ):
            i += 1
            continue
        break
    return i


def atomize(text: str) -> tuple[list[Atom], str]:
    """Split ``text`` into atoms and return ``(atoms, leading_whitespace)``.

    Whitespace between atoms is stored on the preceding atom. Punctuation is
    kept separate from words, even when it is attached in the source, so the
    renderer can delete ``friday,`` without touching ``friday``.
    """

    atoms: list[Atom] = []
    i = 0
    n = len(text)
    leading = ""

    while i < n:
        if text[i].isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            if atoms:
                previous = atoms[-1]
                atoms[-1] = Atom(
                    text=previous.text,
                    start=previous.start,
                    end=previous.end,
                    kind=previous.kind,
                    space=text[i:j],
                    protected=previous.protected,
                    marker=previous.marker,
                    literal=previous.literal,
                )
            else:
                leading = text[i:j]
            i = j
            continue

        start = i
        match = URL_RE.match(text, i) or EMAIL_RE.match(text, i)
        if match:
            end = match.end()
            while end > start and text[end - 1] in _TRAILING_URL_PUNCT:
                end -= 1
            token = text[start:end]
            atoms.append(
                Atom(
                    text=token,
                    start=start,
                    end=end,
                    kind="word",
                    protected=True,
                )
            )
            i = end
            continue

        if (i == 0 or text[i - 1].isspace()) and text[i] in "/.~":
            match = PATH_RE.match(text, i)
            if match:
                end = match.end()
                token = text[start:end]
                atoms.append(
                    Atom(
                        text=token,
                        start=start,
                        end=end,
                        kind="word",
                        protected=True,
                    )
                )
                i = end
                continue

        char = text[i]
        if _is_word_char(char):
            end = _consume_word(text, start)
            token = text[start:end]
            atoms.append(
                Atom(
                    text=token,
                    start=start,
                    end=end,
                    kind="word",
                    protected=_looks_protected(token),
                )
            )
            i = end
            continue

        if char in "-\u2010\u2011\u2012\u2013\u2014":
            j = i + 1
            while j < n and text[j] in "-\u2010\u2011\u2012\u2013\u2014":
                j += 1
            atoms.append(Atom(text=text[start:j], start=start, end=j, kind="punct"))
            i = j
            continue

        atoms.append(Atom(text=char, start=start, end=start + 1, kind="punct"))
        i += 1

    return _mark_protected(atoms, text), leading


def is_char_subsequence(needle: str, haystack: str) -> bool:
    """Return True when ``needle`` can be obtained by deleting from ``haystack``."""

    j = 0
    for char in haystack:
        if j < len(needle) and needle[j] == char:
            j += 1
    return j == len(needle)
