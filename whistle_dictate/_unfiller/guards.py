"""Deterministic safety guards for predicted deletion spans.

The model proposes; the guard disposes. A deletion is kept only when it looks
like one of the phenomena the taxonomy permits:

- an unambiguous filler;
- an ambiguous marker in a clearly parenthetical or sentence-initial position;
- a repeated word/phrase (either copy);
- a stutter/false start (prefix or dash);
- a correction containing a recognised cue.

Anything else is vetoed. A missed filler is recoverable; a deleted content word
is not.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from .content import COMMON_STOPWORDS, is_content_atom, is_nonlexical_filler
from .schema import DELETE, KEEP, Record

# Markers that are only deleted in an explicitly parenthetical position.
PARENTHETICAL_MARKERS: dict[str, frozenset[str]] = {
    "en": frozenset("like so actually basically right okay well".split()),
    "de": frozenset("also halt eben ja ne quasi so".split()),
    "fr": frozenset("ben bah donc genre voilà quoi bon alors hein bref style enfin".split()),
    "hi": frozenset("मतलब यानी तो अरे वो क्या अच्छा देखिए सुनिए दरअसल".split()),
}

# Markers that may be deleted at the start of a sentence when followed by a comma.
SENTENCE_INITIAL_MARKERS: dict[str, frozenset[str]] = {
    "en": frozenset("so actually basically right well".split()),
    "de": frozenset("also".split()),
    "fr": frozenset("bon alors donc ben bah".split()),
    "hi": frozenset("तो".split()),
}

# Sentence-initial discourse markers the model may propose deleting, but which
# are too ambiguous for an unconditional lexical rule. Keeping these separate
# from SENTENCE_INITIAL_MARKERS preserves the model veto on pronoun/literal uses.
MODEL_SENTENCE_INITIAL_MARKERS: dict[str, frozenset[str]] = {
    "en": frozenset(),
    "de": frozenset(),
    "fr": frozenset(),
    "hi": frozenset("अरे वो मतलब अच्छा देखिए सुनिए दरअसल".split()),
}

MULTIWORD_MARKERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": (
        ("you", "know"),
        ("i", "mean"),
        ("i", "guess"),
        ("sort", "of"),
        ("kind", "of"),
        ("you", "see"),
    ),
    "de": (("weißt", "du"), ("ich", "meine")),
    "fr": (("tu", "vois"), ("je", "veux", "dire"), ("en", "fait")),
    "hi": (("आपको", "पता", "है"),),
}

CORRECTION_CUES: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": (
        ("no", "wait", "scrap", "that"),
        ("no", "wait", "scratch", "that"),
        ("no", "wait", "nevermind"),
        ("no", "wait", "never", "mind"),
        ("wait", "scrap", "that"),
        ("wait", "scratch", "that"),
        ("wait", "nevermind"),
        ("wait", "never", "mind"),
        ("no", "wait"),
        ("sorry", "i", "meant"),
        ("sorry", "i", "mean"),
        ("i", "meant"),
        ("i", "mean"),
        ("scrap", "that"),
        ("scratch", "that"),
        ("nevermind",),
        ("never", "mind"),
        ("wait",),
        ("sorry",),
        ("rather",),
        ("actually",),
        ("no",),
    ),
    "de": (
        ("nein", "warte"),
        ("warte",),
        ("sorry",),
        ("ich", "meine"),
        ("eher",),
        ("eigentlich",),
    ),
    "fr": (
        ("non", "attends"),
        ("pardon",),
        ("je", "veux", "dire"),
        ("plutôt",),
    ),
    "hi": (
        ("नहीं", "रुको"),
        ("नही", "रुको"),
    ),
}

# ASR often drops the tail word (``that``) from a restart. These cues are kept
# out of STRUCTURAL_CUES so they cannot authorise a model-proposed span: bare
# ``scrap`` is also an ordinary verb, so a separate rule checks the clause
# around it before deleting anything.
TAILLESS_RESTART_CUES: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": (
        ("no", "scrap"),
        ("no", "scratch"),
        ("scrap",),
        ("scratch",),
    ),
}

# Cues the structural rule may use, including ambiguous words that need the
# comma/frame checks. Only CORRECTION_CUES can authorise a model-proposed span.
STRUCTURAL_CUES: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": CORRECTION_CUES["en"],
    "de": CORRECTION_CUES["de"] + (("warte",), ("eigentlich",), ("eher",)),
    "fr": CORRECTION_CUES["fr"] + (("attends",),),
    "hi": CORRECTION_CUES["hi"] + (("मतलब",), ("रुको",), ("बल्कि",), ("माफ", "करो")),
}

# Ambiguous cues only count when the corrected phrase is comma-delimited on
# the left; a right comma alone is often ordinary speech (``बस यहीं रुको,``).
REQUIRE_LEFT_COMMA: dict[str, frozenset[tuple[str, ...]]] = {
    "en": frozenset({("sorry",)}),
    "de": frozenset({("warte",), ("sorry",)}),
    "fr": frozenset({("attends",)}),
    "hi": frozenset(
        {
            ("रुको",),
            ("मतलब",),
            ("बल्कि",),
            ("माफ", "करो"),
        }
    ),
}

# Explicit repair cues safe enough for the precision-first ``strict`` mode.
# Bare ``wait``/``sorry``/``actually`` are deliberately excluded: in developer
# dictation they are far more often real words than correction markers.
STRONG_CORRECTION_CUES: dict[str, frozenset[tuple[str, ...]]] = {
    "en": frozenset(
        {
            ("no", "wait", "scrap", "that"),
            ("no", "wait", "scratch", "that"),
            ("no", "wait", "nevermind"),
            ("no", "wait", "never", "mind"),
            ("no", "wait"),
            ("wait", "scrap", "that"),
            ("wait", "scratch", "that"),
            ("wait", "nevermind"),
            ("wait", "never", "mind"),
            ("scrap", "that"),
            ("scratch", "that"),
            ("nevermind",),
            ("never", "mind"),
            ("sorry", "i", "meant"),
            ("sorry", "i", "mean"),
            ("i", "meant"),
        }
    ),
    "de": frozenset({("nein", "warte"), ("ich", "meine")}),
    "fr": frozenset({("non", "attends"), ("je", "veux", "dire")}),
    "hi": frozenset({("नहीं", "रुको"), ("नही", "रुको"), ("मतलब",)}),
}

# Cues that abandon the whole preceding clause and restart.
RESTART_CUES: dict[str, frozenset[tuple[str, ...]]] = {
    "en": frozenset(
        {
            ("no", "wait", "scrap", "that"),
            ("no", "wait", "scratch", "that"),
            ("no", "wait", "nevermind"),
            ("no", "wait", "never", "mind"),
            ("wait", "scrap", "that"),
            ("wait", "scratch", "that"),
            ("wait", "nevermind"),
            ("wait", "never", "mind"),
            ("no", "wait"),
            ("scrap", "that"),
            ("scratch", "that"),
            ("nevermind",),
            ("never", "mind"),
            ("no",),
        }
    ),
    "de": frozenset({("nein", "warte")}),
    "fr": frozenset({("non", "attends")}),
    "hi": frozenset({("नहीं", "रुको"), ("नही", "रुको"), ("माफ", "करो")}),
}

# Vague repair cues only justify the minimal corrected phrase. A shared frame
# (``at two`` -> ``at three``) still gives the rule a precise start.
MINIMAL_CUES: dict[str, frozenset[tuple[str, ...]]] = {
    "en": frozenset(
        {
            ("wait",),
            ("sorry",),
            ("rather",),
            ("actually",),
            ("i", "mean"),
        }
    ),
    "de": frozenset({("warte",), ("sorry",), ("ich", "meine")}),
    "fr": frozenset({("attends",), ("pardon",), ("je", "veux", "dire")}),
    "hi": frozenset({("रुको",), ("बल्कि",), ("माफ", "करो")}),
}

QUANTIFIERS = frozenset(
    """
    one two three four five six seven eight nine ten eleven twelve
    both all half each every some few several many most
    """.split()
)

# A determiner followed by a subordinator cannot start a clause. This catches
# dictation false starts such as ``the when this program returns true``.
FALSE_START_CONJUNCTIONS = frozenset(
    "when if because that which who whom whose where while although though "
    "since unless until after before as".split()
)
SUBJECT_STARTERS = frozenset(
    """
    i you we they he she it this that these those the a an my your our their
    his her its
    """.split()
)

PRONOUN_STARTERS = frozenset(
    """
    i i'm i've i'd i'll we we're we've we'd we'll you you're you've you'd you'll
    he he's he'd he'll she she's she'd she'll they they're they've they'd
    they'll it it's it'd it'll this that's
    """.split()
)

CLAUSE_PRONOUNS = frozenset("i you we they he she it".split())
CLAUSE_CONJUNCTIONS: dict[str, frozenset[str]] = {
    "en": frozenset("but and so because although though while yet or".split()),
    "de": frozenset("aber und weil obwohl doch oder".split()),
    "fr": frozenset("mais et parce car donc pourtant ou".split()),
    "hi": frozenset("लेकिन और क्योंकि पर या".split()),
}

FRAME_PRONOUNS = frozenset(
    """
    i you we they he she it ich du er sie es wir ihr je tu il elle on nous
    vous ils elles मैं हम तुम वह ये
    """.split()
)
FRAME_DETERMINERS = frozenset(
    """
    the a an der die das den dem des ein eine einen einem einer
    le la les un une des du
    """.split()
)

FR_AUXILIARIES = frozenset(
    """
    suis es est sommes êtes sont étais était étions étiez étaient
    serai seras sera serons serez seront serais serait serions seriez
    seraient
    """.split()
)
THAT_VERBS = frozenset(
    """
    is was are were has had have happened happens sounds seemed seems
    means meant works worked helps helped changes changed matters applied
    exists existed came comes went goes will would can could should
    """.split()
)

QUOTES = frozenset({'"', "'", "“", "”", "‘", "’", "«", "»", "„", "‚"})
LITERAL_MARKS = QUOTES | {"`"}

# Fillers that are safe to remove even when the model missed them. ``mm`` is
# excluded because it is also a unit. Sets are language-specific: German ``er``
# is the pronoun "he", not a filler.
SAFE_FILLER_WORDS: dict[str, frozenset[str]] = {
    "en": frozenset("um uhm uh uhh erm er ah eh hmm mhm".split()),
    "de": frozenset("äh ähm ähem ehm hm hmm mhm öh".split()),
    "fr": frozenset("euh heu hum hmm euhm".split()),
    "hi": frozenset("उम उम्म उम्म्म अह हम्म हम्म्म एह ओह अं".split()),
}
# Prompt dictation carries instructions. Deleting a negation or a scope word
# reverses the instruction ("do not touch ..." -> "do touch ..."), so these are
# hard-kept unless a rule explicitly deletes them as part of a correction cue
# ("no wait", "never mind") or a repetition.
PROMPT_CRITICAL_WORDS: dict[str, frozenset[str]] = {
    "en": frozenset(
        """
        no not never none nothing nobody neither nor without unless except
        excluding only solely cannot can't don't doesn't didn't isn't aren't
        wasn't weren't won't wouldn't couldn't shouldn't mustn't haven't
        hasn't hadn't and or but
        """.split()
    ),
    "de": frozenset(
        """
        nicht kein keine keinen keiner keinem keines nie niemals nichts
        niemand weder ohne außer nur und oder aber sondern
        """.split()
    ),
    "fr": frozenset(
        """
        ne pas jamais rien personne ni sans sauf aucun aucune seulement
        n' et ou mais
        """.split()
    ),
    "hi": frozenset(
        """
        नहीं नही न मत बिना सिर्फ केवल और या लेकिन
        """.split()
    ),
}

COMPARISON_OPENERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": (
        ("like",),
        ("unlike",),
        ("compared", "to"),
        ("similar", "to"),
        ("as", "with"),
    ),
    "de": (("wie",), ("anders", "als"), ("verglichen", "mit")),
    "fr": (("comme",), ("contrairement", "à"), ("par", "rapport", "à")),
    "hi": (("जैसे",), ("की", "तरह")),
}

I_MEAN_OBJECTS = frozenset(
    """
    that this it the a an my your his her their our these those
    """.split()
)

LITERAL_MEAN_OBJECTS: dict[str, frozenset[str]] = {
    "en": I_MEAN_OBJECTS,
    "de": frozenset("dass ob wie warum der die das den dem es er sie wir ich man".split()),
    "fr": frozenset(
        "que qui quoi comment pourquoi le la les un une ce cette il elle on je".split()
    ),
    "hi": frozenset(),
}

# Single-word repeats that are often deliberate emphasis or grammar. The model
# may still catch them; the deterministic rule does not touch them.
REPEAT_RULE_SKIP = frozenset(
    """
    that had very really so yes well now okay right long far much many
    बार धीरे जल्दी रोज़ थोड़ा कभी कोई एक
    """.split()
)

# Fixed reduplications carry meaning ("little by little", "again and again")
# and must survive even when the model marks one copy as a stutter.
LEXICAL_REDUPLICATIONS: dict[str, tuple[tuple[str, ...], ...]] = {
    "en": (
        ("again", "and", "again"),
        ("step", "by", "step"),
        ("bit", "by", "bit"),
        ("day", "by", "day"),
        ("little", "by", "little"),
        ("side", "by", "side"),
        ("face", "to", "face"),
    ),
    "de": (
        ("nach", "und", "nach"),
        ("schritt", "für", "schritt"),
        ("stück", "für", "stück"),
    ),
    "fr": (
        ("petit", "à", "petit"),
        ("peu", "à", "peu"),
        ("mot", "à", "mot"),
        ("pas", "à", "pas"),
        ("jour", "après", "jour"),
    ),
    "hi": (
        ("बार", "बार"),
        ("धीरे", "धीरे"),
        ("जल्दी", "जल्दी"),
        ("रोज़", "रोज़"),
        ("थोड़ा", "थोड़ा"),
        ("कभी", "कभी"),
        ("कोई", "कोई"),
        ("एक", "एक"),
    ),
}

HINDI_REDUPLICATIONS = frozenset(
    """
    छोटे पास एक धीरे जल्दी अलग रोज़ बड़े अच्छे साफ़ पूरा नया पुराना
    ऊपर नीचे आगे पीछे कम ज़्यादा
    """.split()
)

DASHES = {"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "…"}
COMMAS = {",", ";"}
TERMINAL = {".", "?", "!"}

PREPOSITIONS: dict[str, frozenset[str]] = {
    "en": frozenset({"on", "in", "at", "for", "by", "with", "from", "to"}),
    "de": frozenset({"am", "im", "um", "für", "mit", "von", "zu"}),
    "fr": frozenset({"le", "la", "les", "à", "en", "pour", "avec", "de"}),
    "hi": frozenset({"को", "में", "पर", "से"}),
}
REPAIR_PRONOUNS: dict[str, frozenset[str]] = {
    "en": frozenset({"it's", "it", "that's", "this", "this's"}),
    "de": frozenset({"es", "das", "er", "sie"}),
    "fr": frozenset({"c'est", "il", "elle", "ça"}),
    "hi": frozenset({"यह", "वह"}),
}


@dataclass
class GuardStats:
    spans_seen: int = 0
    spans_kept: int = 0
    spans_trimmed: int = 0
    spans_vetoed: int = 0
    words_kept: int = 0
    words_vetoed: int = 0
    words_restored: int = 0
    content_restored: int = 0
    corrections_expanded: int = 0
    correction_rules: int = 0
    false_start_rules: int = 0
    punctuation_restored: int = 0
    punctuation_trimmed: int = 0
    rule_deletions: int = 0
    repetition_rules: int = 0
    protected_restored: int = 0
    strict_restored: int = 0

    def as_dict(self) -> dict:
        return {
            "spans_seen": self.spans_seen,
            "spans_kept": self.spans_kept,
            "spans_trimmed": self.spans_trimmed,
            "spans_vetoed": self.spans_vetoed,
            "words_kept": self.words_kept,
            "words_vetoed": self.words_vetoed,
            "words_restored": self.words_restored,
            "content_restored": self.content_restored,
            "corrections_expanded": self.corrections_expanded,
            "correction_rules": self.correction_rules,
            "false_start_rules": self.false_start_rules,
            "punctuation_restored": self.punctuation_restored,
            "punctuation_trimmed": self.punctuation_trimmed,
            "rule_deletions": self.rule_deletions,
            "repetition_rules": self.repetition_rules,
            "protected_restored": self.protected_restored,
            "strict_restored": self.strict_restored,
        }


def _contains(sequence: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    if not phrase or len(phrase) > len(sequence):
        return False
    return any(
        sequence[start : start + len(phrase)] == phrase
        for start in range(len(sequence) - len(phrase) + 1)
    )


def _sentence_initial(record: Record, start: int) -> bool:
    for atom in reversed(record.atoms[:start]):
        if atom.is_word:
            return False
        if atom.text in {".", "?", "!"}:
            return True
    return True


def _is_clause_comma(record: Record, start: int, end: int, side: int) -> bool:
    candidates = [start - 1, start] if side < 0 else [end - 1, end]
    for index in candidates:
        if 0 <= index < len(record.atoms):
            atom = record.atoms[index]
            if atom.kind == "punct" and atom.text in COMMAS:
                return True
    return False


def _is_contrastive_actually(record: Record, end_atom: int, words: tuple[str, ...]) -> bool:
    """``I was tired, actually, I went home`` uses ``actually`` as contrast."""

    return (
        len(words) == 1
        and words[0] in {"actually", "rather"}
        and _next_word(record, end_atom) in CLAUSE_PRONOUNS
    )


METALINGUISTIC_MENTION_WORDS = frozenset(
    """
    word term called
    """.split()
)
METALINGUISTIC_CONTEXT_WORDS = frozenset(
    """
    word term filler fillers
    """.split()
)


def _metalinguistic_filler_indices(
    record: Record,
    words: list[str],
    word_positions: list[int],
    lang: str,
) -> set[int]:
    """Nonlexical fillers mentioned as words, not used as hesitation."""

    protected: set[int] = set()
    for word_index, word in enumerate(words):
        if not is_nonlexical_filler(word, lang):
            continue
        if word_index > 0 and words[word_index - 1] in METALINGUISTIC_MENTION_WORDS:
            protected.add(word_index)
            continue
        if word_index > 0 and words[word_index - 1] in {"like", "or", "and"}:
            sentence_start = word_index - 1
            while sentence_start > 0:
                atom_index = word_positions[sentence_start]
                if any(
                    atom.kind == "punct" and atom.text in TERMINAL
                    for atom in record.atoms[word_positions[sentence_start - 1] : atom_index]
                ):
                    break
                sentence_start -= 1
            if any(
                candidate in METALINGUISTIC_CONTEXT_WORDS
                for candidate in words[sentence_start:word_index]
            ):
                protected.add(word_index)
    return protected


def _sentence_marker_requires_filler_follower(lang: str, word: str) -> bool:
    """``Well,`` and German ``Also,`` are only fillers before another filler."""

    return (lang == "en" and word == "well") or (lang == "de" and word == "also")


def _is_filler(
    record: Record,
    words: tuple[str, ...],
    start_atom: int,
    end_atom: int,
) -> bool:
    lang = record.lang
    if words and all(is_nonlexical_filler(word, lang) for word in words):
        return True

    left_comma = _is_clause_comma(record, start_atom, end_atom, -1)
    right_comma = _is_clause_comma(record, start_atom, end_atom, 1)

    matched_markers = [
        phrase for phrase in MULTIWORD_MARKERS.get(lang, ()) if _contains(words, phrase)
    ]
    if matched_markers:
        # Sentence-final "you know," is meaningful to the user, not filler.
        if not any(atom.is_word for atom in record.atoms[end_atom:]):
            return False
        if all(phrase == ("en", "fait") for phrase in matched_markers):
            return left_comma and right_comma
        return left_comma or right_comma

    marker_cluster = bool(words) and all(
        is_nonlexical_filler(word, lang) or word in PARENTHETICAL_MARKERS.get(lang, frozenset())
        for word in words
    )
    if marker_cluster and left_comma and right_comma:
        return not _is_contrastive_actually(record, end_atom, words)
    if (
        marker_cluster
        and words[0] in MODEL_SENTENCE_INITIAL_MARKERS.get(lang, frozenset())
        and _sentence_initial(record, start_atom)
        and right_comma
    ):
        return True
    if marker_cluster and words[0] in SENTENCE_INITIAL_MARKERS.get(lang, frozenset()):
        next_word = next(
            (atom.text.casefold() for atom in record.atoms[end_atom:] if atom.is_word),
            None,
        )
        if words[0] == "so" and next_word == "what":
            return False
        if words[0] == "actually":
            # Sentence-initial "Actually, ..." is usually a real contrast.
            return False
        if _sentence_initial(record, start_atom) and right_comma:
            next_after_marker = next(
                (atom.text.casefold() for atom in record.atoms[start_atom + 1 :] if atom.is_word),
                None,
            )
            if _sentence_marker_requires_filler_follower(lang, words[0]):
                return bool(next_after_marker and is_nonlexical_filler(next_after_marker, lang))
            return True

    if len(words) != 1:
        return False
    word = words[0]
    if word == "so":
        next_word = next(
            (atom.text.casefold() for atom in record.atoms[end_atom:] if atom.is_word),
            None,
        )
        if next_word == "what":
            return False
    if word not in PARENTHETICAL_MARKERS.get(lang, frozenset()):
        return False
    if left_comma and right_comma:
        return not _is_contrastive_actually(record, end_atom, words)
    if word in SENTENCE_INITIAL_MARKERS.get(lang, frozenset()):
        if word == "actually":
            return False
        if not (_sentence_initial(record, start_atom) and right_comma):
            return False
        if _sentence_marker_requires_filler_follower(lang, word):
            next_after_marker = next(
                (atom.text.casefold() for atom in record.atoms[start_atom + 1 :] if atom.is_word),
                None,
            )
            return bool(next_after_marker and is_nonlexical_filler(next_after_marker, lang))
        return True
    return False


def _is_grammatical_repetition(
    words: list[str],
    start_word: int,
    end_word: int,
    lang: str,
    *,
    record: Record | None = None,
    word_positions: list[int] | None = None,
) -> bool:
    """Keep reflexive/auxiliary repeats that are grammar, not stutter."""

    if end_word - start_word != 1:
        return False
    word = words[start_word]
    if (
        lang == "de"
        and word in {"der", "die", "das"}
        and end_word < len(words)
        and words[end_word] == word
        and record is not None
        and word_positions is not None
    ):
        first_atom = word_positions[start_word]
        if (
            first_atom > 0
            and record.atoms[first_atom - 1].kind == "punct"
            and record.atoms[first_atom - 1].text == ","
        ):
            # ``Die Leute, die die Straße putzen`` is relative pronoun + article.
            return True
    if lang == "fr" and word in {"nous", "vous"}:
        if start_word > 0 and words[start_word - 1] == word:
            after = words[end_word] if end_word < len(words) else None
            return after in FR_AUXILIARIES
        if end_word < len(words) and words[end_word] == word:
            after = words[end_word + 1] if end_word + 1 < len(words) else None
            return after in FR_AUXILIARIES
        return False
    if lang == "en" and word == "had":
        return (start_word > 0 and words[start_word - 1] == "had") or (
            end_word < len(words) and words[end_word] == "had"
        )
    if lang == "en" and word == "that":
        if start_word > 0 and words[start_word - 1] == "that":
            after = words[end_word] if end_word < len(words) else None
            return after in THAT_VERBS
        if end_word < len(words) and words[end_word] == "that":
            after = words[end_word + 1] if end_word + 1 < len(words) else None
            return after in THAT_VERBS
    if lang == "hi" and word in HINDI_REDUPLICATIONS:
        return (start_word > 0 and words[start_word - 1] == word) or (
            end_word < len(words) and words[end_word] == word
        )
    return False


def _adjacent_repeat_flags(run_indices: list[int], words: list[str]) -> set[int]:
    """Keep the later copy of each adjacent repeated word in a run."""

    return {
        index - 1
        for index in run_indices
        if index > 0 and index - 1 in run_indices and words[index] == words[index - 1]
    }


def _protect_lead_word(
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    start_word: int,
    lang: str,
) -> None:
    if start_word <= 0:
        return
    previous = words[start_word - 1]
    if previous in CONTENT_VERBS or _is_marker_word(previous, lang):
        labels[word_positions[start_word - 1]] = KEEP


def _is_repetition(
    words: tuple[str, ...],
    previous: tuple[str, ...],
    following: tuple[str, ...],
) -> bool:
    if not words:
        return False
    if len(previous) >= len(words) and previous[-len(words) :] == words:
        return True
    return len(following) >= len(words) and following[: len(words)] == words


def _is_stutter(words: tuple[str, ...], following: tuple[str, ...], span_atoms) -> bool:
    if any(
        atom.kind == "punct" and atom.text in DASHES and not atom.protected for atom in span_atoms
    ):
        return True
    return bool(words and following and len(words[-1]) >= 2 and following[0].startswith(words[-1]))


def _has_cue(words: tuple[str, ...], span_atoms) -> bool:
    return any(
        atom.kind == "punct" and atom.text in DASHES and not atom.protected for atom in span_atoms
    )


def _has_correction_cue(lang: str, words: tuple[str, ...]) -> bool:
    return any(_contains(words, phrase) for phrase in CORRECTION_CUES.get(lang, ()))


def _literal_correction_cue(
    record: Record,
    words: list[str],
    word_positions: list[int],
    start_word: int,
    deleted: tuple[str, ...],
    lang: str,
) -> bool:
    """A cue that is actually literal contrast or a literal "I mean ..."."""

    mean_phrases = {
        ("i", "mean"),
        ("ich", "meine"),
        ("je", "veux", "dire"),
    }
    literal_objects = LITERAL_MEAN_OBJECTS.get(lang, frozenset())
    for phrase in CORRECTION_CUES.get(lang, ()):
        if len(phrase) > len(deleted):
            continue
        for position in range(len(deleted) - len(phrase) + 1):
            if deleted[position : position + len(phrase)] != phrase:
                continue
            absolute = start_word + position
            if phrase == ("actually",) and _sentence_initial(record, word_positions[absolute]):
                return True
            if phrase == ("wait",) and _sentence_initial(record, word_positions[absolute]):
                # "Wait, the test ..." is discourse, not a repair cue.
                return True
            if phrase in mean_phrases:
                next_word = (
                    words[absolute + len(phrase)] if absolute + len(phrase) < len(words) else None
                )
                if next_word in literal_objects:
                    return True
    return False


def _correction_trim_flags(
    run: tuple[str, ...], run_indices: list[int], lang: str
) -> tuple[set[int], int | None]:
    """Allow only the local wrong phrase and cue in a model-proposed run.

    A model span that contains ``actually`` or ``I mean`` is not automatically
    a correction. Keep the cue plus at most two content words before it; the
    correction rule contributes its own precise span separately.
    """

    cue_positions: set[int] = set()
    cue_end: int | None = None
    for phrase in CORRECTION_CUES.get(lang, ()):
        if len(phrase) > len(run):
            continue
        for start in range(len(run) - len(phrase) + 1):
            if run[start : start + len(phrase)] != phrase:
                continue
            cue_positions.update(range(start, start + len(phrase)))
            end = start + len(phrase)
            cue_end = end if cue_end is None else max(cue_end, end)
    if not cue_positions:
        return set(), None
    first_cue = min(cue_positions)
    content_before = [index for index in range(first_cue) if not _is_marker_word(run[index], lang)]
    allowed_start = (
        content_before[-2]
        if len(content_before) >= 2
        else (content_before[0] if content_before else first_cue)
    )
    while allowed_start > 0 and _is_marker_word(run[allowed_start - 1], lang):
        allowed_start -= 1
    last_cue = max(cue_positions)
    allowed_local = cue_positions | set(range(allowed_start, last_cue + 1))
    return {run_indices[index] for index in allowed_local}, cue_end


def _atom_span_for(
    word_positions: list[int],
    labels: list[int],
    word_start: int,
    word_end: int,
    atoms,
) -> tuple[int, int]:
    start = word_positions[word_start]
    end = word_positions[word_end - 1] + 1
    while start > 0 and labels[start - 1] == DELETE and not atoms[start - 1].is_word:
        start -= 1
    while end < len(atoms) and labels[end] == DELETE and not atoms[end].is_word:
        end += 1
    return start, end


def _is_marker_word(word: str, lang: str) -> bool:
    return (
        is_nonlexical_filler(word, lang)
        or word in PARENTHETICAL_MARKERS.get(lang, frozenset())
        or word in COMMON_STOPWORDS.get(lang, frozenset())
    )


def _without_markers(words: tuple[str, ...], lang: str) -> tuple[str, ...]:
    return tuple(word for word in words if not _is_marker_word(word, lang))


def _one_edit_apart(left: str, right: str) -> bool:
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) > len(right):
        left, right = right, left
    i = j = edits = 0
    while i < len(left) and j < len(right):
        if left[i] == right[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(left) == len(right):
            i += 1
            j += 1
        else:
            j += 1
    return True


def _common_prefix(left: str, right: str) -> int:
    length = 0
    for left_char, right_char in zip(left, right, strict=False):
        if left_char != right_char:
            break
        length += 1
    return length


def _similar(left: str, right: str) -> bool:
    if left == right:
        return True
    shorter = min(len(left), len(right))
    if shorter >= 3 and (left.startswith(right) or right.startswith(left)):
        return True
    if shorter >= 4 and (left in right or right in left):
        return True
    prefix = _common_prefix(left, right)
    if prefix >= 4 and prefix >= 0.6 * shorter:
        return True
    return shorter >= 3 and _one_edit_apart(left, right)


def _period_flags(
    run_indices: list[int],
    words: list[str],
    lang: str,
    rule_added: frozenset[int] = frozenset(),
) -> set[int] | None:
    sequence = [
        (word_index, words[word_index])
        for word_index in run_indices
        if not is_nonlexical_filler(words[word_index], lang)
    ]
    if len(sequence) < 2:
        return None
    for period in range(1, len(sequence) // 2 + 1):
        if len(sequence) % period:
            continue
        if all(
            sequence[index][1] == sequence[index - period][1]
            for index in range(period, len(sequence))
        ):
            first_word = sequence[0][1]
            next_index = run_indices[-1] + 1
            next_word = words[next_index] if next_index < len(words) else None
            completes_fragment = bool(
                next_word is not None
                and next_word != first_word
                and next_word.startswith(first_word)
                and not _is_marker_word(first_word, lang)
                and not is_nonlexical_filler(first_word, lang)
            )
            if next_word == first_word or completes_fragment:
                # The run is only a prefix of a longer repetition or partial
                # stutter whose completion survives; delete every copy in it.
                return set(run_indices)
            periods = [
                sequence[start : start + period] for start in range(0, len(sequence), period)
            ]
            # Keep the last copy (the repair copy), unless that copy was only
            # rule-added while an earlier copy was model-predicted: preserve
            # the model's choice instead of moving its deletion.
            kept = periods[-1]
            for copy in periods:
                copy_words = {word_index for word_index, _ in copy}
                if copy_words and copy_words <= rule_added:
                    kept = copy
                    break
            kept_indices = {word_index for word_index, _ in kept}
            return {word_index for word_index, _ in sequence if word_index not in kept_indices}
    return None


def _core_pairs(run_indices: list[int], words: list[str], lang: str) -> list[tuple[int, str]]:
    return [
        (word_index, words[word_index])
        for word_index in run_indices
        if not _is_marker_word(words[word_index], lang)
    ]


def _repeat_flags(
    core_pairs: list[tuple[int, str]],
    run_indices: list[int],
    words: list[str],
    start_word: int,
    end_word: int,
    lang: str,
) -> set[int] | None:
    deleted_raw = tuple(words[start_word:end_word])
    previous_raw = tuple(words[max(0, start_word - 6) : start_word])
    following_raw = tuple(words[end_word : end_word + 6])
    deleted = tuple(word for word in deleted_raw if not is_nonlexical_filler(word, lang))
    previous = tuple(word for word in previous_raw if not is_nonlexical_filler(word, lang))
    following = tuple(word for word in following_raw if not is_nonlexical_filler(word, lang))

    if deleted and (
        following[: len(deleted)] == deleted
        or previous[-len(deleted) :] == deleted
        or (len(deleted) >= 2 and _contains(following, deleted))
    ):
        return set(run_indices)
    if not core_pairs:
        return None

    core = [word for _, word in core_pairs]
    if following[: len(core)] == core or previous[-len(core) :] == core:
        return set(run_indices)
    if len(core) >= 2 and _contains(following, tuple(core)):
        return set(run_indices)

    for length in range(len(core) - 1, 0, -1):
        if following[:length] == core[-length:]:
            return {word_index for word_index, _ in core_pairs[-length:]}
    for length in range(len(core) - 1, 0, -1):
        if previous[-length:] == core[:length]:
            return {word_index for word_index, _ in core_pairs[:length]}
    return None


def _following_clause_words(
    record: Record,
    word_positions: list[int],
    end_word: int,
    lang: str,
    limit: int = 8,
) -> tuple[tuple[int, str], ...]:
    """Words after a span with their word indices, stopping at a boundary."""

    if end_word >= len(word_positions):
        return ()
    context: list[tuple[int, str]] = []
    word_index = end_word
    for atom_index in range(word_positions[end_word], len(record.atoms)):
        atom = record.atoms[atom_index]
        if atom.text in {"&&", ";", "|", "{", "}"}:
            break
        if atom.kind == "punct":
            if atom.text in TERMINAL or atom.text in COMMAS:
                break
            continue
        if not atom.is_word:
            continue
        word = atom.text.casefold()
        if not is_nonlexical_filler(word, lang):
            context.append((word_index, word))
        word_index += 1
        if len(context) >= limit:
            break
    return tuple(context)


def _marker_flags(run_indices: list[int], words: list[str], lang: str) -> set[int]:
    """Word indices that belong to a multiword discourse marker in a run."""

    flags: set[int] = set()
    sequence = [words[index] for index in run_indices]
    for phrase in MULTIWORD_MARKERS.get(lang, ()):
        length = len(phrase)
        if length > len(sequence):
            continue
        for start in range(len(sequence) - length + 1):
            if tuple(sequence[start : start + length]) == phrase:
                flags.update(run_indices[start : start + length])
    return flags


CURRENCY_UNITS = frozenset(
    """
    euro euros dollar dollars pound pounds cent cents rupee rupees
    rupaye rupya ruble rubles yen yuan franc francs
    """.split()
)
HINDI_RELATIVE_WORDS = frozenset("जो जिस जिसका जिसकी जिसके जिसे जिसने जिसमें जिन्हें".split())
HINDI_CORRELATIVE_WORDS = frozenset("उस उसी उन उन्हीं वह वही".split())


def _is_grammatical_exact_repeat(
    words: list[str],
    first_word: int,
    second_word: int,
    lang: str,
) -> bool:
    """An exact repeated token that is grammar, not a restart.

    Handles Hindi correlative relative clauses (``फर्निचर ... जिसका ... उस
    फर्निचर``), repeated currency units after numbers (``120 Euro ... 80
    Euro``) and Hindi initial strings (``पी ई पी``).
    """

    word = words[first_word]
    if word in CURRENCY_UNITS:
        previous = words[first_word - 1] if first_word > 0 else ""
        candidate_previous = words[second_word - 1] if second_word > 0 else ""
        if any(character.isdigit() for character in previous) and any(
            character.isdigit() for character in candidate_previous
        ):
            return True
    if lang == "hi":
        between = words[first_word + 1 : second_word]
        if any(candidate in HINDI_RELATIVE_WORDS for candidate in between) and any(
            candidate in HINDI_CORRELATIVE_WORDS for candidate in between
        ):
            return True
        span = words[first_word : second_word + 1]
        if len(span) >= 3 and all(len(candidate) <= 2 for candidate in span):
            return True
    return False


def _fragment_similar(left: str, right: str) -> bool:
    """Stricter similarity for unattached guard deletions.

    Prefix/containment pairs are partial-word stutters (``co co covert``).
    Inflectional relatives such as ``failing ... fails`` are ordinary grammar
    and must not authorise deleting a content word without a repeat or cue.
    """

    if left == right:
        return True
    shorter = min(len(left), len(right))
    if shorter >= 3 and (left.startswith(right) or right.startswith(left)):
        return True
    return shorter >= 4 and (left in right or right in left)


def _similar_flags(
    record: Record,
    word_positions: list[int],
    core_pairs: list[tuple[int, str]],
    words: list[str],
    end_word: int,
    lang: str,
) -> set[int]:
    # A partial-word repair is local. A same word across ``.``/``&&`` is not
    # evidence (``docker build ... && docker rm`` is not a stutter).
    following = _following_clause_words(record, word_positions, end_word, lang)
    flags: set[int] = set()
    for word_index, word in core_pairs:
        for candidate_word_index, candidate in following:
            if not _fragment_similar(word, candidate):
                continue
            if candidate == word and _is_grammatical_exact_repeat(
                words, word_index, candidate_word_index, lang
            ):
                continue
            flags.add(word_index)
            break
    return flags


def _cue_start(words: tuple[str, ...], lang: str) -> int | None:
    for phrase in CORRECTION_CUES.get(lang, ()):
        for index in range(len(words) - len(phrase) + 1):
            if words[index : index + len(phrase)] == phrase:
                return index
    return None


def _extend_repeated_preposition(
    record: Record,
    word_positions: list[int],
    words: list[str],
    start_word: int,
    end_word: int,
    end_atom: int,
    lang: str,
) -> int:
    """Drop a repair subject when the repair repeats the frame.

    "the meetings on Thursday. Now wait, it's on Friday." should become
    "the meetings on Friday.", not "the meetings it's on Friday."

    The predicted span starts with a preposition ("on") and the repair is
    "it's on Friday". Deleting "it's" lets the surviving preposition carry the
    frame. This is a right extension, so the subject/frame is never over-deleted.
    """

    if words[start_word] not in PREPOSITIONS.get(lang, frozenset()):
        return end_atom
    if end_word + 1 >= len(words):
        return end_atom
    if words[end_word] not in REPAIR_PRONOUNS.get(lang, frozenset()):
        return end_atom
    if words[end_word + 1] != words[start_word]:
        return end_atom
    return word_positions[end_word + 1]


@lru_cache(maxsize=8192)
def _is_marker_atom_word(word: str, lang: str) -> bool:
    return is_nonlexical_filler(word, lang) or word in PARENTHETICAL_MARKERS.get(lang, frozenset())


def is_marker_atom(atom, lang: str) -> bool:
    if not atom.is_word:
        return False
    return _is_marker_atom_word(atom.text.casefold(), lang)


def _trim_marker_punctuation(record: Record, labels: list[int], lang: str) -> int:
    """Remove commas that belong to a deleted marker.

    A sentence-initial ``So,`` loses its comma. A parenthetical ``, like,``
    loses both. A list ``apples, um, oranges`` keeps the first comma.
    """

    trimmed = 0
    word_positions = [index for index, atom in enumerate(record.atoms) if atom.is_word]
    for index, atom in enumerate(record.atoms):
        if not atom.is_word or labels[index] != DELETE:
            continue
        word = atom.text.casefold()
        left = index - 1
        right = index + 1
        if word in PARENTHETICAL_MARKERS.get(lang, frozenset()):
            for neighbour in (left, right):
                if (
                    0 <= neighbour < len(record.atoms)
                    and record.atoms[neighbour].kind == "punct"
                    and record.atoms[neighbour].text in COMMAS
                    and labels[neighbour] != DELETE
                ):
                    labels[neighbour] = DELETE
                    trimmed += 1
        elif is_nonlexical_filler(word, lang):
            if (
                0 <= right < len(record.atoms)
                and record.atoms[right].kind == "punct"
                and record.atoms[right].text in COMMAS
                and labels[right] != DELETE
            ):
                labels[right] = DELETE
                trimmed += 1
            previous_word = next(
                (position for position in reversed(word_positions) if position < index),
                None,
            )
            if (
                previous_word is not None
                and labels[previous_word] == DELETE
                and 0 <= left < len(record.atoms)
                and record.atoms[left].kind == "punct"
                and record.atoms[left].text in COMMAS
                and labels[left] != DELETE
            ):
                labels[left] = DELETE
                trimmed += 1

    words = [record.atoms[index].text.casefold() for index in word_positions]
    for phrase in MULTIWORD_MARKERS.get(lang, ()):
        if len(phrase) > len(words):
            continue
        for start in range(len(words) - len(phrase) + 1):
            if tuple(words[start : start + len(phrase)]) != phrase:
                continue
            if not all(
                labels[word_positions[index]] == DELETE
                for index in range(start, start + len(phrase))
            ):
                continue
            next_word = words[start + len(phrase)] if start + len(phrase) < len(words) else None
            for side, neighbour in (
                ("left", word_positions[start] - 1),
                ("right", word_positions[start + len(phrase) - 1] + 1),
            ):
                if side == "left" and next_word in CLAUSE_CONJUNCTIONS.get(lang, frozenset()):
                    continue
                if (
                    0 <= neighbour < len(record.atoms)
                    and record.atoms[neighbour].kind == "punct"
                    and record.atoms[neighbour].text in COMMAS
                    and labels[neighbour] != DELETE
                ):
                    labels[neighbour] = DELETE
                    trimmed += 1
    return trimmed


def _restore_orphan_punctuation(record: Record, labels: list[int]) -> int:
    """Keep punctuation runs that sit between two surviving atoms.

    Restoring a content word after decoding must not leave ``like, really``
    rendered as ``likereally``. A run of deleted punctuation (for example
    ``...``) is restored as a unit only when the atoms on both sides survive;
    crossing a deleted word would leave stray commas around a removed filler
    or correction span.
    """

    restored = 0
    atoms = record.atoms
    index = 0
    while index < len(atoms):
        if atoms[index].is_word or labels[index] != DELETE:
            index += 1
            continue
        start = index
        while index < len(atoms) and not atoms[index].is_word and labels[index] == DELETE:
            index += 1
        left_kept = start == 0 or labels[start - 1] == KEEP
        right_kept = index == len(atoms) or labels[index] == KEEP
        if left_kept and right_kept:
            for atom_index in range(start, index):
                labels[atom_index] = KEEP
                restored += 1
    return restored


def _next_word(record: Record, end_atom: int) -> str | None:
    return next(
        (atom.text.casefold() for atom in record.atoms[end_atom:] if atom.is_word),
        None,
    )


def _apply_filler_rules(record: Record, labels: list[int], lang: str) -> tuple[list[int], int]:
    """Add high-precision filler deletions the model may have missed.

    Parenthetical ``, like,`` and sentence-initial ``So,`` are strong lexical
    signals. The model can be uncertain on short or oddly punctuated inputs;
    these rules make it consistent without touching hard negatives such as
    ``So, what do we do?`` or quotative ``she was like, ...``.
    """

    labels = list(labels)
    words = [atom.text.casefold() for atom in record.atoms if atom.is_word]
    word_positions = [index for index, atom in enumerate(record.atoms) if atom.is_word]
    meta_fillers = _metalinguistic_filler_indices(record, words, word_positions, lang)
    additions = 0

    # Sentence-final ``actually`` is an afterthought, not a contrast adverb.
    # Remove its trailing punctuation too: ``8 a.m. actually.`` should not
    # leave a dangling full stop.
    if lang == "en" and len(words) >= 2 and words[-1] == "actually":
        end_atom = word_positions[-1] + 1
        while end_atom < len(record.atoms) and not record.atoms[end_atom].is_word:
            end_atom += 1
        trailing = record.atoms[word_positions[-1] : end_atom]
        if all(not atom.protected and not atom.literal for atom in trailing):
            for atom_index in range(word_positions[-1], end_atom):
                if labels[atom_index] != DELETE:
                    labels[atom_index] = DELETE
                    additions += 1

    for word_index, word in enumerate(words):
        start_atom = word_positions[word_index]
        end_atom = start_atom + 1
        atom = record.atoms[start_atom]
        if (
            word in SAFE_FILLER_WORDS.get(lang, frozenset())
            and word_index not in meta_fillers
            and not atom.protected
            and not atom.literal
            and labels[start_atom] != DELETE
        ):
            labels[start_atom] = DELETE
            additions += 1
            continue
        if word in PARENTHETICAL_MARKERS.get(lang, frozenset()):
            left_comma = _is_clause_comma(record, start_atom, end_atom, -1)
            right_comma = _is_clause_comma(record, start_atom, end_atom, 1)
            if left_comma and right_comma:
                if _is_contrastive_actually(record, end_atom, (word,)):
                    continue
                if labels[start_atom] != DELETE:
                    labels[start_atom] = DELETE
                    additions += 1
                continue
            follower = words[word_index + 1] if word_index + 1 < len(words) else None
            requires_filler = _sentence_marker_requires_filler_follower(lang, word)
            if (
                word in SENTENCE_INITIAL_MARKERS.get(lang, frozenset())
                and _sentence_initial(record, start_atom)
                and right_comma
                and not (word == "so" and _next_word(record, end_atom) == "what")
                and word != "actually"
                and not (
                    requires_filler and not (follower and is_nonlexical_filler(follower, lang))
                )
                and labels[start_atom] != DELETE
            ):
                labels[start_atom] = DELETE
                additions += 1
            elif (
                word in SENTENCE_INITIAL_MARKERS.get(lang, frozenset())
                and _sentence_initial(record, start_atom)
                and word_index + 1 < len(words)
                and is_nonlexical_filler(words[word_index + 1], lang)
            ):
                filler_start = word_positions[word_index + 1]
                if _is_clause_comma(record, filler_start, filler_start + 1, 1):
                    for target in (start_atom, filler_start):
                        if labels[target] != DELETE:
                            labels[target] = DELETE
                            additions += 1

    for phrase in MULTIWORD_MARKERS.get(lang, ()):
        if len(phrase) > len(words):
            continue
        for start in range(len(words) - len(phrase) + 1):
            if tuple(words[start : start + len(phrase)]) != phrase:
                continue
            start_atom = word_positions[start]
            end_atom = word_positions[start + len(phrase) - 1] + 1
            if any(
                record.atoms[word_positions[index]].literal
                for index in range(start, start + len(phrase))
            ):
                continue
            has_following_word = any(atom.is_word for atom in record.atoms[end_atom:])
            left_comma = _is_clause_comma(record, start_atom, end_atom, -1)
            right_comma = _is_clause_comma(record, start_atom, end_atom, 1)
            if phrase == ("i", "mean") and not (left_comma and right_comma):
                next_word = words[start + len(phrase)] if start + len(phrase) < len(words) else None
                if next_word in I_MEAN_OBJECTS:
                    continue
            if has_following_word and left_comma and right_comma:
                for index in range(start, start + len(phrase)):
                    if labels[word_positions[index]] != DELETE:
                        labels[word_positions[index]] = DELETE
                        additions += 1
    return labels, additions


def _find_correction_cues(words: list[str], lang: str) -> list[tuple[int, int, tuple[str, ...]]]:
    """Return non-overlapping cues, longest phrase first at each position."""

    matches: list[tuple[int, int, tuple[str, ...]]] = []
    for phrase in STRUCTURAL_CUES.get(lang, ()):
        if len(phrase) >= len(words):
            continue
        for start in range(1, len(words) - len(phrase) + 1):
            if tuple(words[start : start + len(phrase)]) != phrase:
                continue
            matches.append((start, start + len(phrase), phrase))
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, tuple[str, ...]]] = []
    for start, end, phrase in matches:
        if selected and start < selected[-1][1]:
            continue
        selected.append((start, end, phrase))
    return selected


def _next_correction_cue_start(words: list[str], start: int, lang: str) -> int | None:
    best: int | None = None
    for phrase in STRUCTURAL_CUES.get(lang, ()):
        if len(phrase) > len(words) - start:
            continue
        for index in range(start, len(words) - len(phrase) + 1):
            if tuple(words[index : index + len(phrase)]) == phrase:
                best = index if best is None else min(best, index)
                break
    return best


def _aligned_wrong_start(previous: list[str], repair: list[str]) -> int | None:
    """Align a value repair by its shared suffix.

    ``नौ बजे है`` -> ``दस बजे है`` starts at ``नौ``; ``पाँच सौ रुपये`` ->
    ``छह सौ रुपये`` starts at ``पाँच``. Requiring a shared suffix keeps this
    away from unrelated clauses.
    """

    if not previous or not repair or len(previous) < len(repair):
        return None
    common = 0
    while common < len(repair) and previous[-1 - common] == repair[-1 - common]:
        common += 1
    if common < 2:
        return None
    return len(previous) - len(repair)


def _latest_occurrence(sequence: list[str], phrase: tuple[str, ...]) -> int | None:
    length = len(phrase)
    if length == 0 or length > len(sequence):
        return None
    for start in range(len(sequence) - length, -1, -1):
        if tuple(sequence[start : start + length]) == phrase:
            return start
    return None


def _mark_deleted_range(
    labels: list[int],
    start_atom: int,
    end_atom: int,
    exempt_atoms: set[int],
) -> int:
    added = 0
    for index in range(start_atom, end_atom):
        if labels[index] != DELETE:
            labels[index] = DELETE
            added += 1
        exempt_atoms.add(index)
    return added


def _has_terminal_between(record: Record, start_atom: int, end_atom: int) -> bool:
    return any(
        atom.kind == "punct" and atom.text in TERMINAL for atom in record.atoms[start_atom:end_atom]
    )


def _inside_quotes(record: Record, start_atom: int, end_atom: int) -> bool:
    left = record.atoms[start_atom - 1] if start_atom > 0 else None
    right = record.atoms[end_atom] if end_atom < len(record.atoms) else None
    return bool(
        left
        and right
        and left.kind == "punct"
        and right.kind == "punct"
        and left.text in QUOTES
        and right.text in QUOTES
    )


PARTIAL_PREFIX_WORDS = frozenset({"to", "the", "a", "an", "of", "for", "with", "and", "or"})


def _restore_before_partial_stutter(record: Record, labels: list[int]) -> int:
    """Keep the words an over-broad run took before ``sta- started``.

    The fragment and a spaced dash are the stutter; the words before it are
    the sentence the speaker was already in.
    """

    word_positions = [index for index, atom in enumerate(record.atoms) if atom.is_word]
    word_index_by_atom = {atom: index for index, atom in enumerate(word_positions)}
    restored = 0
    for atom_index, atom in enumerate(record.atoms):
        if atom.kind != "punct" or atom.text not in DASHES or not atom.space:
            continue
        left = atom_index - 1
        if left < 0 or not record.atoms[left].is_word:
            continue
        fragment = word_index_by_atom.get(left)
        if fragment is None or labels[left] != DELETE:
            continue
        left_text = record.atoms[left].text.casefold()
        if len(left_text) < 2:
            continue
        probe = atom_index + 1
        skipped_determiner = False
        while (
            probe < len(record.atoms)
            and record.atoms[probe].is_word
            and record.atoms[probe].text.casefold() in {"the", "a", "an"}
        ):
            skipped_determiner = True
            probe += 1
        if probe >= len(record.atoms) or not record.atoms[probe].is_word:
            continue
        completed = record.atoms[probe].text.casefold()
        if completed == left_text:
            continue
        if not (completed.startswith(left_text) or _similar(left_text, completed)):
            continue
        if labels[probe] != KEEP:
            labels[probe] = KEEP
            restored += 1
        position = fragment - 1
        while position >= 0 and labels[word_positions[position]] == DELETE:
            if skipped_determiner and record.atoms[word_positions[position]].text.casefold() in {
                "the",
                "a",
                "an",
            }:
                break
            labels[word_positions[position]] = KEEP
            restored += 1
            position -= 1
    return restored


def _protect_dash_neighbours(record: Record, labels: list[int]) -> int:
    """Keep the command or flag around a spaced hyphen.

    ``kill -9`` and ``ssh -i`` are commands, not disfluencies. Em dashes are
    prose pauses and are left to the model and the filler rules.
    """

    word_positions = [index for index, atom in enumerate(record.atoms) if atom.is_word]
    restored = 0
    for atom_index, atom in enumerate(record.atoms):
        if atom.text != "-" or atom.kind != "punct" or atom.space:
            continue
        if atom.protected:
            continue
        right = next((p for p in word_positions if p > atom_index), None)
        left = next((p for p in reversed(word_positions) if p < atom_index), None)
        if right is None:
            continue
        if labels[atom_index] == DELETE:
            labels[atom_index] = KEEP
            restored += 1
        if labels[right] == DELETE:
            labels[right] = KEEP
            restored += 1
        if left is not None and labels[left] == DELETE:
            labels[left] = KEEP
            restored += 1
    return restored


def _trim_partial_word_repairs(record: Record, labels: list[int]) -> tuple[int, int, set[int]]:
    """For ``ref- refresh`` delete the fragment, not the completed word."""

    word_positions = [index for index, atom in enumerate(record.atoms) if atom.is_word]
    deleted = 0
    restored = 0
    fragment_atoms: set[int] = set()
    for index, atom in enumerate(record.atoms):
        if atom.kind != "punct" or atom.text not in DASHES:
            continue
        # A spaced dash is an ASR stutter marker. ``co-founder`` has no space
        # and stays a single hyphenated word.
        if not atom.space:
            continue
        left = next(
            (position for position in reversed(word_positions) if position < index),
            None,
        )
        right = next(
            (position for position in word_positions if position > index),
            None,
        )
        if left is None or right is None:
            continue
        # ``rm -rf`` is a command plus a flag, not a partial-word stutter.
        # Protected atoms are never evidence for deleting their neighbours.
        if (
            record.atoms[index].protected
            or record.atoms[left].literal
            or record.atoms[right].protected
            or record.atoms[right].literal
        ):
            continue
        left_text = record.atoms[left].text.casefold()
        right_text = record.atoms[right].text.casefold()
        if len(left_text) < 2 or not (
            right_text.startswith(left_text) or _similar(left_text, right_text)
        ):
            continue
        for position in (left, index):
            fragment_atoms.add(position)
            if labels[position] != DELETE:
                labels[position] = DELETE
                deleted += 1
        if labels[right] != KEEP:
            labels[right] = KEEP
            restored += 1
        previous_word = next(
            (position for position in reversed(word_positions) if position < left),
            None,
        )
        if (
            previous_word is not None
            and labels[previous_word] == DELETE
            and record.atoms[previous_word].text.casefold() in PARTIAL_PREFIX_WORDS
        ):
            labels[previous_word] = KEEP
            restored += 1
    return deleted, restored, fragment_atoms


def _apply_repetition_rule(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    exempt_atoms: set[int],
) -> int:
    """Delete the first copy of an immediately repeated word or phrase.

    ``the the parser`` and ``we need to we need to update`` are unambiguous in
    ASR output. Deliberate emphasis (``very very``) and grammar (``had had``,
    ``that that``) are skipped.
    """

    added = 0
    index = 0
    while index < len(words) - 1:
        matched = False
        max_length = min(5, (len(words) - index) // 2)
        for length in range(max_length, 0, -1):
            first = tuple(words[index : index + length])
            second = tuple(words[index + length : index + 2 * length])
            if first != second:
                continue
            if length == 1:
                if first[0] in REPEAT_RULE_SKIP:
                    continue
                if _is_grammatical_repetition(
                    words,
                    index,
                    index + 1,
                    record.lang,
                    record=record,
                    word_positions=word_positions,
                ):
                    continue
                second_atom = record.atoms[word_positions[index + 1]]
                first_atom = record.atoms[word_positions[index]]
                if second_atom.text.isupper() and second_atom.text != first_atom.text:
                    # ``at AT&T`` is a preposition plus an acronym.
                    continue
                if (
                    word_positions[index + 1] + 1 < len(record.atoms)
                    and not record.atoms[word_positions[index + 1] + 1].space
                    and record.atoms[word_positions[index + 1] + 1].text in {"&", "-", "."}
                ):
                    continue
            if length > 1:
                first_atom = record.atoms[word_positions[index]]
                second_atom = record.atoms[word_positions[index + length]]
                if (
                    first_atom.text[:1].isupper()
                    and second_atom.text[:1].isupper()
                    and first_atom.text != second_atom.text
                ):
                    # ``NO - SCALPEL ... No - Scalpel ...`` is a title and
                    # subtitle, not a stutter.
                    continue
            if any(
                record.atoms[word_positions[word_index]].protected
                or record.atoms[word_positions[word_index]].literal
                for word_index in range(index, index + length)
            ):
                continue
            start_atom = word_positions[index]
            end_atom = word_positions[index + length - 1] + 1
            end_atom = _comma_after(record, end_atom)
            added += _mark_deleted_range(labels, start_atom, end_atom, exempt_atoms)
            index += length
            matched = True
            break
        if not matched:
            index += 1
    return added


def _comma_after(record: Record, end_atom: int) -> int:
    if (
        end_atom < len(record.atoms)
        and record.atoms[end_atom].kind == "punct"
        and record.atoms[end_atom].text in COMMAS
    ):
        return end_atom + 1
    return end_atom


CONTENT_VERBS = frozenset(
    """
    take took taken get got make made send sent build built want wanted need
    needed keep kept give gave put set run ran write wrote read call called
    bring brought buy bought start started stop stopped move moved try tried
    transfer transferred update updated book booked email emailed add added
    remove removed delete deleted schedule scheduled reschedule rescheduled
    cancel cancelled order ordered check checked review reviewed fix fixed
    create created mark marked upload uploaded download downloaded install
    installed enable enabled disable disabled turn turned look looked find
    found show showed tell told ask asked apply applied choose chose pick
    picked reserve reserved confirm confirmed submit submitted file filed
    log logged record recorded save saved share shared print printed sign
    signed approve approved reject rejected assign assigned
    """.split()
)

# Imperative verbs that introduce an object a restart may replace. These are
# only used to avoid eating the verb in ``Use staging, no wait, production``;
# general phrase-start detection stays conservative.
IMPERATIVE_LEAD_VERBS = CONTENT_VERBS | frozenset(
    """
    use change modify preserve ensure avoid include exclude replace rename
    refactor document test verify deploy commit merge push pull touch edit
    open close squash rebase stash cherry-pick bump pin wire hook swap trim
    strip drop raise lower tighten loosen
    """.split()
)


def _last_phrase_start(words: list[str], start_word: int, lang: str) -> int:
    index = start_word
    while index > 0:
        previous = words[index - 1]
        if (
            previous in FRAME_DETERMINERS
            or previous in QUANTIFIERS
            or (not _is_marker_word(previous, lang) and previous not in CONTENT_VERBS)
        ):
            index -= 1
            continue
        break
    if index == 0 and words and words[0] in FRAME_DETERMINERS:
        index = 1
    return index


# Pronouns and auxiliaries look like content but are not replacement values.
NON_VALUE_WORDS = frozenset(
    """
    i me my we us our you your he him his she her it its it's we're you're
    they them their this that these those there here who what which
    am is are was were be been being have has had do does did will would
    shall should can could may might must
    let lets let's just
    """.split()
)

VALUE_WORDS = frozenset(
    """
    monday tuesday wednesday thursday friday saturday sunday
    january february march april may june july august september october
    november december today tomorrow yesterday
    montag dienstag mittwoch donnerstag freitag samstag sonntag
    januar februar märz april mai juni juli august september oktober
    november dezember heute morgen gestern
    lundi mardi mercredi jeudi vendredi samedi dimanche
    janvier février mars avril mai juin juillet août septembre octobre
    novembre décembre aujourd'hui demain hier
    सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार रविवार
    जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर
    नवंबर दिसंबर आज कल परसों
    एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह
    one two three four five six seven eight nine ten eleven twelve thirteen
    fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty
    fifty sixty seventy eighty ninety hundred thousand million
    percent per cent dollar dollars euro euros hour hours minute minutes
    day days week weeks month months year years degree degrees
    """.split()
)


def _is_sentence_terminal_at(record: Record, atom_index: int) -> bool:
    """A date's ``.`` or an abbreviation is not a sentence boundary."""

    atom = record.atoms[atom_index]
    if atom.kind != "punct" or atom.text not in TERMINAL:
        return False
    if atom_index == 0:
        return True
    if atom_index + 1 < len(record.atoms) and not record.atoms[atom_index + 1].space:
        # ``example.de`` and ``15.03`` use a dot inside a token.
        return False
    previous = record.atoms[atom_index - 1]
    if previous.kind == "word":
        if any(character.isdigit() for character in previous.text):
            return False
        if previous.text.casefold() in {"mr", "mrs", "ms", "dr", "prof", "st", "vs", "etc", "no"}:
            return False
    return True


COMPARATIVE_WORDS = frozenset(
    """
    better worse higher lower faster slower earlier later bigger smaller
    cheaper more less first second third fourth fifth
    """.split()
)

SLOT_WORDS = frozenset(
    """
    today tomorrow yesterday morning afternoon evening night noon midnight now
    heute morgen gestern abend nacht mittag uhr früh
    aujourd'hui demain hier matin après-midi soir nuit midi heure heures
    आज कल परसों सुबह शाम रात दोपहर बजे
    """.split()
)


def _is_slot_word(record: Record, word_positions: list[int], word_index: int) -> bool:
    """A narrow replacement value: weekday, date, time, number, name or code."""

    text = record.atoms[word_positions[word_index]].text
    folded = text.casefold()
    if folded in VALUE_WORDS or folded in SLOT_WORDS:
        return True
    if any(character.isdigit() for character in text):
        return True
    if any(character in text for character in "./:@#_-"):
        return True
    if len(text) > 1 and text.isupper() and any(character.isalpha() for character in text):
        return True
    return bool(
        record.lang != "de"
        and text[:1].isupper()
        and word_index > 0
        and not _is_marker_word(folded, record.lang)
    )


def _is_value_token(record: Record, word_positions: list[int], word_index: int) -> bool:
    atom = record.atoms[word_positions[word_index]]
    text = atom.text
    folded = text.casefold()
    if folded in NON_VALUE_WORDS:
        return False
    if any(character.isdigit() for character in text):
        return True
    if folded in VALUE_WORDS:
        return True
    if any(character in text for character in "./:@#_-"):
        return True
    if len(folded) <= 2:
        # A false-start fragment such as ``ता-`` is not a replacement value.
        return False
    return bool(
        folded
        and not _is_marker_word(folded, record.lang)
        and not is_nonlexical_filler(folded, record.lang)
    )


def _longest_common_run(
    previous: list[str], repair: list[str], lang: str
) -> tuple[int, int, int] | None:
    """Return ``(previous_start, repair_start, length)`` for the best shared run.

    Prefer the earliest position in the repair, then the longest run. That
    anchors ``… unter example.de`` against ``unter hilfe.example.de`` on
    ``unter`` rather than on the URL tail, which keeps the lead-in intact.
    """

    best: tuple[int, int, int] | None = None
    for repair_start in range(len(repair)):
        for previous_start in range(len(previous)):
            length = 0
            while (
                previous_start + length < len(previous)
                and repair_start + length < len(repair)
                and previous[previous_start + length] == repair[repair_start + length]
            ):
                length += 1
            if length == 0:
                continue
            candidate = (previous_start, repair_start, length)
            if best is None:
                best = candidate
                continue
            if repair_start < best[1] or (repair_start == best[1] and length > best[2]):
                best = candidate
    return best


def _shared_frame_allowed(
    frame: tuple[str, ...],
    previous_start: int,
    repair_start: int,
    lang: str,
) -> bool:
    """Reject accidental shared determiners/pronouns as repair frames.

    ``set the timeout to thirty, no wait, forty-five seconds in the config``
    repeats ``the`` at unrelated positions. Content words, prepositions,
    repeated copulas (``ist``/``है``) and an aligned determiner/pronoun at the
    start of both phrases remain valid frames.
    """

    if not frame:
        return False
    if any(not _is_marker_word(word, lang) for word in frame):
        return True
    if any(word in PREPOSITIONS.get(lang, frozenset()) for word in frame):
        return True
    aligned_start = previous_start == 0 and repair_start == 0
    if aligned_start and (
        frame[0] in FRAME_DETERMINERS
        or frame[0] in PRONOUN_STARTERS
        or frame[0] in REPAIR_PRONOUNS.get(lang, frozenset())
    ):
        return True
    functional = FRAME_DETERMINERS | PRONOUN_STARTERS | FRAME_PRONOUNS
    return not all(word in functional for word in frame)


def _longest_common_frame(
    previous: list[str],
    repair: list[str],
    lang: str,
) -> tuple[int, int, int] | None:
    """Like :func:`_longest_common_run`, but skip uninformative stopword runs."""

    best: tuple[int, int, int] | None = None
    for repair_start in range(len(repair)):
        for previous_start in range(len(previous)):
            length = 0
            while (
                previous_start + length < len(previous)
                and repair_start + length < len(repair)
                and previous[previous_start + length] == repair[repair_start + length]
            ):
                length += 1
            if length == 0:
                continue
            frame = tuple(repair[repair_start : repair_start + length])
            if not _shared_frame_allowed(frame, previous_start, repair_start, lang):
                continue
            candidate = (previous_start, repair_start, length)
            if best is None:
                best = candidate
                continue
            if repair_start < best[1] or (repair_start == best[1] and length > best[2]):
                best = candidate
    return best


_CLAUSE_DIRECTIVE_STARTERS = (
    IMPERATIVE_LEAD_VERBS
    | CONTENT_VERBS
    | frozenset(
        """
        please let let's don't do never can could would will should must may
        might shall i'd we'd you'd
        """.split()
    )
)


def _last_clause_start(
    record: Record,
    word_positions: list[int],
    window_start: int,
    cue_start: int,
) -> int:
    """Start of the clause immediately before a cue, after the last comma."""

    cue_atom = word_positions[cue_start]
    for atom_index in range(cue_atom - 1, -1, -1):
        atom = record.atoms[atom_index]
        if atom.kind == "punct" and atom.text in TERMINAL:
            break
        if atom.kind == "punct" and atom.text in COMMAS:
            next_word = next(
                (index for index, position in enumerate(word_positions) if position > atom_index),
                cue_start,
            )
            if next_word < cue_start:
                return max(window_start, next_word)
    return window_start


def _same_raw_words(
    record: Record,
    word_positions: list[int],
    first_word: int,
    second_word: int,
    length: int,
) -> bool:
    """True when two word ranges are textually identical, not just casefold.

    Restart copies usually match exactly (``am``/``am``). When they differ
    (``The``/``the`` at a sentence start), the earlier copy carries the
    original casing and must survive so the surviving word sequence keeps
    that casing. Punctuation between copies is not compared; the repair
    copy's punctuation is what survives.
    """

    return all(
        record.atoms[word_positions[first_word + index]].text
        == record.atoms[word_positions[second_word + index]].text
        for index in range(length)
    )


def _restart_span(
    record: Record,
    words: list[str],
    word_positions: list[int],
    cue_start: int,
    cue_end: int,
    lang: str,
) -> tuple[int, int] | None:
    """Find a local ``(wrong_start_word, repair_prefix_words)`` for a restart."""

    window_start = 0
    for atom_index in range(word_positions[cue_start] - 1, -1, -1):
        if _is_sentence_terminal_at(record, atom_index):
            window_start = next(
                (index for index, position in enumerate(word_positions) if position > atom_index),
                cue_start,
            )
            break
    window_start = max(window_start, cue_start - 25)
    previous = words[window_start:cue_start]
    repair = words[cue_end:]
    # The repair is the immediate clause, not later corrections in the same
    # sentence: ``Monday, no wait, Tuesday, and ...`` repairs only Monday.
    for atom_index in range(word_positions[cue_end], len(record.atoms)):
        atom = record.atoms[atom_index]
        if atom.kind == "punct" and (
            atom.text in COMMAS or _is_sentence_terminal_at(record, atom_index)
        ):
            limit = next(
                (index for index, position in enumerate(word_positions) if position > atom_index),
                len(words),
            )
            repair = words[cue_end:limit]
            break
    repair_preview = repair[:10]
    if not previous or not repair_preview:
        return None

    clause_start = _last_clause_start(record, word_positions, window_start, cue_start)
    previous_clause = words[clause_start:cue_start]
    repair_starts_directive = bool(
        repair_preview
        and (
            repair_preview[0] in _CLAUSE_DIRECTIVE_STARTERS
            or (
                repair_preview[0] == "please"
                and len(repair_preview) > 1
                and repair_preview[1] in _CLAUSE_DIRECTIVE_STARTERS
            )
        )
    )
    if (
        repair_starts_directive
        and previous_clause
        and previous_clause[0] in _CLAUSE_DIRECTIVE_STARTERS
    ):
        # ``Delete the section on retries, no wait, Move it ...`` replaces the
        # whole directive. Keep any earlier comma-separated clause. ``Please``
        # is a shared politeness frame: ``Please avoid X, no wait, keep Y``
        # keeps the earlier ``Please`` and drops only the old verb phrase.
        if previous_clause[0] == "please" and repair_preview[0] != "please":
            return clause_start + 1, 0
        return clause_start, 0

    common = 0
    while (
        common < min(len(previous), len(repair_preview))
        and previous[common] == repair_preview[common]
    ):
        common += 1
    if common >= 2:
        # The repair repeats the lead-in. When the copies are textually
        # identical, delete the earlier copy through the cue and keep the
        # repair copy: the repair is what survives, so the labels must mark
        # the wrong (earlier) words deleted. When they differ, keep the
        # earlier copy so the surviving word sequence keeps its casing.
        if _same_raw_words(record, word_positions, window_start, cue_end, common):
            return window_start, 0
        return window_start + common, common

    shared = _longest_common_frame(previous, repair_preview, lang)
    if shared is not None:
        previous_start, repair_start, length = shared
        last_previous = previous[previous_start - 1] if previous_start else None
        last_repair = repair_preview[repair_start - 1] if repair_start else None
        replaces_value = bool(
            last_previous is not None
            and last_repair is not None
            and _is_value_token(record, word_positions, window_start + previous_start - 1)
            and _is_value_token(record, word_positions, cue_end + repair_start - 1)
        )
        if repair_start == 0 and previous_start + length == len(previous):
            # The repair repeats the whole previous tail and extends it:
            # ``Anna Weber`` -> ``Anna Weber-Schmidt``.
            return window_start + previous_start, 0

        if replaces_value:
            back = 1
            for index in range(repair_start - 2, -1, -1):
                if not _is_value_token(record, word_positions, cue_end + index):
                    break
                back += 1
            wrong_start = max(0, previous_start - back)
            retained = previous[:wrong_start]
            repair_prefix = 0
            for size in range(min(len(retained), len(repair_preview)), 0, -1):
                if retained[-size:] == repair_preview[:size]:
                    repair_prefix = size
                    break
            if repair_prefix and _same_raw_words(
                record,
                word_positions,
                window_start + wrong_start - repair_prefix,
                cue_end,
                repair_prefix,
            ):
                # The kept lead-in ends with the same words the repair starts
                # with. When the copies are textually identical, delete the
                # earlier copies and keep the repair copies; otherwise keep
                # the lead-in copy so the surviving word sequence is unchanged.
                wrong_start -= repair_prefix
                repair_prefix = 0
            return window_start + wrong_start, repair_prefix

        # The repair repeats the frame and adds new content after it. When the
        # copies are textually identical, delete the previous copy of the
        # frame and keep the repair copy: the surviving word sequence is
        # identical either way (repair punctuation survives), but the repair
        # is the phrase that survives, so the wrong-copy labels must delete
        # the earlier one. Otherwise keep the previous copy so the surviving
        # word sequence keeps its casing.
        if _same_raw_words(
            record,
            word_positions,
            window_start + previous_start,
            cue_end + repair_start,
            length,
        ):
            wrong_start = previous_start
            repair_prefix = repair_start
        else:
            wrong_start = previous_start + length
            repair_prefix = repair_start + length
        if wrong_start < len(previous):
            return window_start + wrong_start, repair_prefix

    # Local fallback: replace the trailing value slots. A time or date repair
    # must not eat the verb and object that precede it.
    previous_slots = 0
    for index in range(len(previous) - 1, -1, -1):
        if not _is_slot_word(record, word_positions, window_start + index):
            break
        previous_slots += 1
    repair_slots = 0
    for index in range(len(repair_preview)):
        if not _is_slot_word(record, word_positions, cue_end + index):
            break
        repair_slots += 1
    replaced = min(previous_slots, repair_slots)
    if replaced:
        wrong_start = max(0, len(previous) - replaced)
    else:
        wrong_start = _last_phrase_start(previous, len(previous) - 1, lang)
        wrong_start = max(wrong_start, len(previous) - 3)
        if (
            wrong_start == 0
            and len(previous) > 1
            and previous[0] in IMPERATIVE_LEAD_VERBS
            and (not repair_preview or repair_preview[0] != previous[0])
        ):
            # ``Use staging, no wait, production`` replaces the object, not
            # the verb that introduces it.
            wrong_start = 1
    if (
        wrong_start > 0
        and repair_preview
        and repair_preview[0] in PREPOSITIONS.get(lang, frozenset())
        and previous[wrong_start - 1] in PREPOSITIONS.get(lang, frozenset())
    ):
        # ``in watch mode, no wait, with ...`` replaces the whole
        # prepositional phrase, not just its object.
        wrong_start -= 1
    retained = previous[:wrong_start]
    repair_prefix = 0
    for size in range(min(len(retained), len(repair_preview)), 0, -1):
        if retained[-size:] == repair_preview[:size]:
            repair_prefix = size
            break
    if repair_prefix and _same_raw_words(
        record,
        word_positions,
        window_start + wrong_start - repair_prefix,
        cue_end,
        repair_prefix,
    ):
        # The kept lead-in ends with the same words the repair starts with.
        # When the copies are textually identical, delete the earlier copies
        # and keep the repair copies; otherwise keep the lead-in copy so the
        # surviving word sequence is unchanged.
        wrong_start -= repair_prefix
        repair_prefix = 0
    return window_start + wrong_start, repair_prefix


def _keep_lead_in(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    end_word: int,
    repair_start: int,
    lang: str,
    exempt_atoms: set[int],
) -> int:
    """Restore non-filler lead-in words before a restart's wrong phrase.

    A repair that starts with its own verb replaces the previous action
    (``Squash the commits, sorry, Keep the commits ...``), so the abandoned
    verb is not restored. A repair that starts with a value keeps the shared
    verb (``Use staging, no wait, production``).
    """

    repair_first = words[repair_start] if repair_start < len(words) else None
    repair_replaces_verb = bool(
        repair_first and (repair_first in IMPERATIVE_LEAD_VERBS or repair_first in CONTENT_VERBS)
    )
    kept = 0
    start_word = max(0, end_word - 12)
    for word_index in range(end_word - 1, start_word - 1, -1):
        atom_index = word_positions[word_index]
        if atom_index in exempt_atoms:
            # Do not reach back across an earlier structural correction.
            break
        word = words[word_index]
        if (
            repair_replaces_verb
            and word != repair_first
            and (word in IMPERATIVE_LEAD_VERBS or word in CONTENT_VERBS)
        ):
            break
        if is_nonlexical_filler(word, lang) or _is_ambiguous_marker_word(word, lang):
            continue
        if labels[atom_index] != KEEP:
            labels[atom_index] = KEEP
            kept += 1
    return kept


def _keep_repair_clause(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    start_word: int,
    lang: str,
) -> int:
    """Restore the repair after a restart cue.

    The model often marks the repair as a repeated phrase and deletes it. A
    restart rule exists precisely because the repair is the part to keep, so
    restore its content up to the next comma, cue or sentence boundary.
    """

    if start_word >= len(words):
        return 0
    end_word = len(words)
    next_cue = _next_correction_cue_start(words, start_word, lang)
    if next_cue is not None:
        end_word = min(end_word, next_cue)
    for atom_index in range(word_positions[start_word], len(record.atoms)):
        atom = record.atoms[atom_index]
        if atom.kind == "punct" and (
            atom.text in COMMAS or _is_sentence_terminal_at(record, atom_index)
        ):
            end_word = min(
                end_word,
                next(
                    (
                        index
                        for index, position in enumerate(word_positions)
                        if position > atom_index
                    ),
                    end_word,
                ),
            )
            break
    end_word = min(end_word, start_word + 20)

    kept = 0
    for word_index in range(start_word, end_word):
        word = words[word_index]
        if is_nonlexical_filler(word, lang) or _is_ambiguous_marker_word(word, lang):
            continue
        atom_index = word_positions[word_index]
        if labels[atom_index] != KEEP:
            labels[atom_index] = KEEP
            kept += 1
    return kept


def _apply_restart_correction(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    cue_start: int,
    cue_end: int,
    lang: str,
    exempt_atoms: set[int],
) -> int:
    span = _restart_span(record, words, word_positions, cue_start, cue_end, lang)
    if span is not None:
        wrong_start, repair_prefix = span
    else:
        repair = words[cue_end:]
        if not repair:
            return 0
        predicted_start = cue_start
        while predicted_start > 0 and labels[word_positions[predicted_start - 1]] == DELETE:
            predicted_start -= 1
        if predicted_start < cue_start and cue_start - predicted_start <= 15:
            wrong_start = predicted_start
        else:
            content_start = next(
                (
                    index
                    for index in range(cue_start - 1, -1, -1)
                    if not _is_marker_word(words[index], lang)
                ),
                None,
            )
            if content_start is None or cue_start - content_start > 15:
                return 0
            wrong_start = _last_phrase_start(words, content_start, lang)
        common = 0
        while common < min(wrong_start, len(repair)) and words[common] == repair[common]:
            common += 1
        if (
            common == 0
            and wrong_start > 0
            and wrong_start < len(words)
            and words[wrong_start - 1] == repair[0]
        ):
            if wrong_start - 1 == 0 and words[0] in FRAME_DETERMINERS:
                common = 1
            else:
                wrong_start -= 1
        repair_prefix = common

    if 0 < wrong_start <= len(words):
        previous_word = wrong_start - 1
        if not any(
            start <= previous_word < end for start, end, _ in _find_correction_cues(words, lang)
        ):
            labels[word_positions[previous_word]] = KEEP
        _keep_lead_in(
            record,
            labels,
            words,
            word_positions,
            wrong_start,
            cue_end + repair_prefix,
            lang,
            exempt_atoms,
        )
    tail_start = cue_end + repair_prefix
    if tail_start < len(words):
        labels[word_positions[tail_start]] = KEEP
        _keep_repair_clause(record, labels, words, word_positions, tail_start, lang)
    start_atom = (
        word_positions[wrong_start] if wrong_start < len(words) else word_positions[cue_start]
    )
    end_atom = _comma_after(
        record, word_positions[min(cue_end + repair_prefix - 1, len(words) - 1)] + 1
    )
    if end_atom <= start_atom:
        return 0
    return _mark_deleted_range(labels, start_atom, end_atom, exempt_atoms)


def _extend_phrase_start(words: list[str], content_start: int, lang: str) -> int:
    """Include a determiner-led phrase without crossing a preposition/pronoun.

    ``the staging database`` -> start at ``the``; ``send it to Priya`` -> keep
    ``send it to`` and replace only ``Priya``.
    """

    index = content_start
    while index > 0:
        previous = words[index - 1]
        if previous in FRAME_DETERMINERS:
            return index - 1
        if (
            previous in PREPOSITIONS.get(lang, frozenset())
            or previous in PRONOUN_STARTERS
            or previous in CONTENT_VERBS
            or _is_marker_word(previous, lang)
        ):
            break
        index -= 1
    return index


_TAILLESS_STUCK_TAILS = frozenset(
    """
    to should would could can may might must will shall want wanted need needed
    going have has had trying try like said says told asked
    """.split()
)
_FRESH_CLAUSE_OPENERS = (
    IMPERATIVE_LEAD_VERBS | PRONOUN_STARTERS | frozenset({"then", "please", "let's"})
)


def _find_tailless_restart_cues(
    words: list[str], lang: str
) -> list[tuple[int, int, tuple[str, ...]]]:
    """Find tail-dropped restart cues, longest phrase first at each position."""

    matches: list[tuple[int, int, tuple[str, ...]]] = []
    for phrase in TAILLESS_RESTART_CUES.get(lang, ()):
        if len(phrase) >= len(words):
            continue
        for start in range(1, len(words) - len(phrase) + 1):
            if tuple(words[start : start + len(phrase)]) != phrase:
                continue
            matches.append((start, start + len(phrase), phrase))
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, tuple[str, ...]]] = []
    for start, end, phrase in matches:
        if selected and start < selected[-1][1]:
            continue
        selected.append((start, end, phrase))
    return selected


def _tailless_restart_allowed(
    record: Record,
    words: list[str],
    word_positions: list[int],
    cue_start: int,
    cue_end: int,
    lang: str,
) -> bool:
    """Guard a bare ``scrap``/``scratch`` restart against the ordinary verb.

    ``… library management no scrap build …`` is a restart. ``we should scrap
    the old plan`` is not: the left side is a lead-in, not content, and the
    right side starts with a determiner. ``no scrap metal`` is a noun phrase,
    not a restart.
    """

    if lang != "en" or cue_start < 2 or cue_end >= len(words):
        return False
    cue_atoms = record.atoms[word_positions[cue_start] : word_positions[cue_end - 1] + 1]
    if any(atom.protected or atom.literal for atom in cue_atoms):
        return False
    previous = words[max(0, cue_start - 12) : cue_start]
    repair = words[cue_end:]
    if len(previous) < 2 or not repair:
        return False
    if previous[-1] in _TAILLESS_STUCK_TAILS:
        return False
    if not any(
        not _is_marker_word(word, lang) and not is_nonlexical_filler(word, lang)
        for word in previous
    ):
        return False
    return repair[0] in _FRESH_CLAUSE_OPENERS


def _apply_tailless_restart_rule(
    record: Record,
    labels: list[int],
    lang: str,
    word_positions: list[int],
    words: list[str],
    exempt_atoms: set[int],
) -> tuple[int, int]:
    """Apply restarts whose cue lost its final ``that`` to ASR."""

    added = 0
    applied = 0
    for cue_start, cue_end, _phrase in _find_tailless_restart_cues(words, lang):
        if not _tailless_restart_allowed(record, words, word_positions, cue_start, cue_end, lang):
            continue
        count = _apply_restart_correction(
            record,
            labels,
            words,
            word_positions,
            cue_start,
            cue_end,
            lang,
            exempt_atoms,
        )
        if count:
            added += count
            applied += 1
    return added, applied


def _repair_clause_end(
    record: Record,
    word_positions: list[int],
    start_word: int,
    limit_word: int,
) -> int:
    """Cap a repair at the next comma or sentence terminal."""

    if start_word >= limit_word:
        return limit_word
    seen_word = False
    for atom_index in range(word_positions[start_word], len(record.atoms)):
        atom = record.atoms[atom_index]
        if (
            atom.kind == "punct"
            and (atom.text in COMMAS or atom.text in TERMINAL)
            and (seen_word or atom.text in TERMINAL)
        ):
            boundary = next(
                (index for index, position in enumerate(word_positions) if position > atom_index),
                limit_word,
            )
            return min(boundary, limit_word)
        if atom.is_word:
            seen_word = True
    return limit_word


def _apply_correction_at(
    record: Record,
    labels: list[int],
    lang: str,
    word_positions: list[int],
    words: list[str],
    exempt_atoms: set[int],
    cue_start: int,
    cue_end: int,
    phrase: tuple[str, ...],
) -> int:
    """Apply one correction cue and return the number of atoms deleted."""

    if cue_start <= 0 or cue_end >= len(words):
        return 0

    cue_start_atom = word_positions[cue_start]
    cue_end_atom = word_positions[cue_end - 1] + 1
    before_comma = _is_clause_comma(record, cue_start_atom, cue_end_atom, -1)
    after_comma = _is_clause_comma(record, cue_start_atom, cue_end_atom, 1)
    strong = phrase in STRONG_CORRECTION_CUES.get(lang, frozenset())
    if phrase in REQUIRE_LEFT_COMMA.get(lang, frozenset()):
        if not before_comma:
            return 0
    elif not (before_comma or after_comma) and not strong:
        # ASR output is often unpunctuated. Only explicit repairs may fire
        # without a comma; ambiguous cues still need punctuation.
        return 0

    if (
        lang == "hi"
        and phrase == ("बल्कि",)
        # ``नहीं ... बल्कि ...`` is the correlative "not X but rather Y",
        # not a spoken self-repair.
        and any(
            word in {"नहीं", "नही", "न", "मत"} for word in words[max(0, cue_start - 8) : cue_start]
        )
    ):
        return 0

    if phrase == ("no",):
        # Bare ``no`` is a repair only when the replacement is a value
        # (``Tuesday, no, Thursday``) or shares a word with the wrong phrase
        # (``the staging config, no, the production config``). Otherwise it is
        # an interjection: ``... , no, really.``
        shared = _longest_common_frame(
            words[max(0, cue_start - 10) : cue_start],
            words[cue_end : cue_end + 6],
            lang,
        )
        if not _is_slot_word(record, word_positions, cue_end) and shared is None:
            return 0

    if phrase in RESTART_CUES.get(lang, frozenset()):
        if before_comma and after_comma:
            restart = _restart_span(record, words, word_positions, cue_start, cue_end, lang)
            # English restarts have a local fallback. Other languages fall
            # through to suffix alignment when no shared frame exists, which
            # is what value repairs such as ``नौ बजे`` -> ``दस बजे`` need.
            if restart is not None or lang == "en":
                return _apply_restart_correction(
                    record,
                    labels,
                    words,
                    word_positions,
                    cue_start,
                    cue_end,
                    lang,
                    exempt_atoms,
                )
        elif not strong:
            return 0
        # Unpunctuated explicit restarts fall through to the local phrase
        # replacement below, which is less likely to eat the lead-in.

    if _is_marker_word(words[cue_start - 1], lang):
        # The wrong phrase may end in a function word ("… है, नहीं रुको").
        # Look back a few words for content; otherwise this is a bare cue.
        content_before = next(
            (
                index
                for index in range(cue_start - 2, -1, -1)
                if not _is_marker_word(words[index], lang)
            ),
            None,
        )
        if content_before is None or cue_start - content_before > 4:
            return 0

    previous = words[:cue_start]
    next_cue = _next_correction_cue_start(words, cue_end, lang)
    repair_end = next_cue if next_cue is not None else len(words)
    repair_end = _repair_clause_end(record, word_positions, cue_end, repair_end)
    repair = words[cue_end:repair_end]
    if not previous or not repair:
        return 0

    # "I'm sorry, I'm late" is an apology, not a replacement.
    if phrase == ("sorry",) and repair[0] in PRONOUN_STARTERS:
        return 0

    # "… on Thursday. Now wait, it's on Friday." -> keep the earlier "on".
    if (
        repair[0] in REPAIR_PRONOUNS.get(lang, frozenset())
        and len(repair) > 1
        and repair[1] in PREPOSITIONS.get(lang, frozenset())
    ):
        frame_start = _latest_occurrence(previous, (repair[1],))
        if frame_start is not None:
            pronoun_start = next(
                (index for index in range(frame_start) if previous[index] == repair[0]),
                None,
            )
            if pronoun_start is not None:
                # The lead-in already has the pronoun; keep the repair copy.
                start_atom = word_positions[pronoun_start]
                end_atom = _comma_after(record, word_positions[cue_end - 1] + 1)
            else:
                # Keep the earlier frame and drop the repair's extra pronoun.
                start_atom = word_positions[frame_start]
                end_atom = _comma_after(record, word_positions[cue_end] + 1)
            _protect_lead_word(labels, words, word_positions, frame_start, lang)
            return _mark_deleted_range(labels, start_atom, end_atom, exempt_atoms)

    # A repair that repeats a frame starts at that frame and keeps the repair.
    max_frame = min(5, len(repair))
    for length in range(max_frame, 0, -1):
        frame = tuple(repair[:length])
        frame_start = _latest_occurrence(previous, frame)
        if frame_start is None:
            continue
        distance = cue_start - frame_start
        if len(frame) == 1:
            word = frame[0]
            if (
                word in QUANTIFIERS
                or (word in FRAME_PRONOUNS and word not in PREPOSITIONS.get(lang, frozenset()))
                or word in PRONOUN_STARTERS
                or distance > 6
            ):
                continue
            if word in FRAME_DETERMINERS:
                if frame_start == 0:
                    continue
            elif _is_marker_word(word, lang) and word not in PREPOSITIONS.get(lang, frozenset()):
                continue
        elif distance > 20:
            continue
        if (
            len(frame) > 1
            and not any(word in PREPOSITIONS.get(lang, frozenset()) for word in frame)
            and all(_is_marker_word(word, lang) for word in frame)
        ):
            # Pronouns and auxiliaries alone are not a repair frame.
            continue
        if phrase in MINIMAL_CUES.get(lang, frozenset()) and _has_terminal_between(
            record, word_positions[frame_start], cue_start_atom
        ):
            continue
        _protect_lead_word(labels, words, word_positions, frame_start, lang)
        start_atom = word_positions[frame_start]
        end_atom = _comma_after(record, word_positions[cue_end - 1] + 1)
        return _mark_deleted_range(labels, start_atom, end_atom, exempt_atoms)

    aligned_start = _aligned_wrong_start(previous, repair)
    # Bare discourse cues need a repeated frame or a value alignment; only
    # explicit repairs take the minimal corrected phrase without one.
    if aligned_start is None and phrase in MINIMAL_CUES.get(lang, frozenset()):
        previous_slots = 0
        for index in range(len(previous) - 1, -1, -1):
            if not _is_slot_word(record, word_positions, index):
                break
            previous_slots += 1
        repair_slots = 0
        for index in range(len(repair)):
            if not _is_slot_word(record, word_positions, cue_end + index):
                break
            repair_slots += 1
        replaced = min(previous_slots, repair_slots)
        if replaced:
            aligned_start = len(previous) - replaced
            if cue_start - aligned_start > 6:
                return 0
        else:
            # A single replaced content word (``better, I mean, worse``) is
            # still a local repair; a pronoun or determiner is not.
            if repair[0] in PRONOUN_STARTERS or _is_marker_word(repair[0], lang):
                return 0
            content_start = next(
                (
                    index
                    for index in range(len(previous) - 1, -1, -1)
                    if not _is_marker_word(previous[index], lang)
                ),
                None,
            )
            if content_start is None or cue_start - content_start > 4:
                return 0
            if previous[content_start] not in COMPARATIVE_WORDS and not _is_slot_word(
                record, word_positions, content_start
            ):
                return 0
            aligned_start = content_start
    content_start = aligned_start
    if content_start is None:
        content_start = next(
            (
                index
                for index in range(len(previous) - 1, -1, -1)
                if not _is_marker_word(previous[index], lang)
            ),
            None,
        )
    if content_start is None:
        return 0
    if aligned_start is None:
        while content_start > 0 and previous[content_start - 1] in QUANTIFIERS:
            content_start -= 1
    if cue_start - content_start > 20:
        return 0
    if phrase in MINIMAL_CUES.get(lang, frozenset()) and _has_terminal_between(
        record, word_positions[content_start], cue_start_atom
    ):
        return 0

    # If the repair repeats the kept lead-in ("The meeting, no wait, the call"),
    # drop the duplicated repair prefix.
    common = 0
    while common < min(content_start, len(repair)) and previous[common] == repair[common]:
        common += 1
    if repair[0] in FRAME_DETERMINERS and common == 0:
        content_start = _extend_phrase_start(previous, content_start, lang)

    _protect_lead_word(labels, words, word_positions, content_start, lang)
    start_atom = word_positions[content_start]
    repair_words = common
    end_atom = _comma_after(record, word_positions[cue_end - 1] + 1)
    if repair_words:
        end_atom = _comma_after(record, word_positions[cue_end + repair_words - 1] + 1)
    return _mark_deleted_range(labels, start_atom, end_atom, exempt_atoms)


def _apply_correction_rule(
    record: Record,
    labels: list[int],
    lang: str,
    word_positions: list[int],
    words: list[str],
    exempt_atoms: set[int],
) -> tuple[int, int]:
    """Apply every independent repair cue in the utterance.

    A long passage can contain several corrections. Handling only the first
    cue leaves later repairs untouched, so process non-overlapping cues from
    left to right.
    """

    added = 0
    applied = 0
    for cue_start, cue_end, phrase in _find_correction_cues(words, lang):
        count = _apply_correction_at(
            record,
            labels,
            lang,
            word_positions,
            words,
            exempt_atoms,
            cue_start,
            cue_end,
            phrase,
        )
        if count:
            added += count
            applied += 1
    return added, applied


def _apply_false_start_rule(
    record: Record,
    labels: list[int],
    lang: str,
    word_positions: list[int],
    words: list[str],
    exempt_atoms: set[int],
) -> int:
    """Delete a determiner+subordinator false start such as ``the when``."""

    if lang != "en" or len(words) < 3:
        return 0
    if (
        words[0] not in {"the", "a", "an"}
        or words[1] not in FALSE_START_CONJUNCTIONS
        or words[2] not in SUBJECT_STARTERS
    ):
        return 0
    end_atom = _comma_after(record, word_positions[1] + 1)
    return _mark_deleted_range(labels, word_positions[0], end_atom, exempt_atoms)


# A spoken lead-in is only deleted when the continuation proves a restart: a new
# lead-in, a repeated subject, a safe preface frame, or a repair marker inside
# the discarded phrase. This keeps hard negatives such as "I was going to write
# a test, but the integration suite already covers that path" intact.
LEAD_IN_OPENERS: tuple[tuple[str, ...], ...] = (
    ("i", "think"),
    ("i", "want"),
    ("i", "need"),
    ("i", "thought"),
    ("i", "was", "thinking"),
    ("i", "was", "going"),
    ("i", "would"),
    ("i'd", "like"),
    ("we", "need"),
    ("we", "should"),
    ("we", "could"),
    ("we", "might"),
    ("we", "have"),
    ("you", "need"),
    ("you", "should"),
    ("you", "must"),
    ("can", "you"),
    ("could", "you"),
    ("would", "you"),
    ("let", "me"),
    ("let's",),
    ("please",),
    ("start",),
    ("first",),
    ("the", "first", "step"),
    ("the", "plan"),
    ("the", "requirement"),
    ("my", "suggestion"),
    ("there", "is"),
    ("there", "are"),
    ("before", "anything"),
    ("first", "thing"),
)

# Frames that only ever introduce the instruction that follows. "I was going
# to" is deliberately absent: it also starts a complete sentence.
LEAD_IN_REPAIR_MARKERS = frozenset({"but", "instead", "actually", "wait", "rather"})

# Prefixes that may keep an unfinished ``to`` with the discarded frame. These
# are directives and their close variants, never the deliberation "I was going
# to", which also starts a complete sentence.
LEAD_IN_SAFE_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("i", "want"),
    ("i", "need"),
    ("i'd", "like"),
    ("i", "was", "thinking"),
    ("we", "need"),
    ("we", "should"),
    ("we", "could"),
    ("we", "might"),
    ("you", "need"),
    ("you", "should"),
    ("you", "must"),
    ("the", "plan"),
    ("the", "requirement"),
    ("the", "first", "step"),
    ("my", "suggestion"),
    ("there", "is"),
    ("there", "are"),
    ("before", "anything"),
    ("first", "thing"),
)

LEAD_IN_IMPERATIVES = IMPERATIVE_LEAD_VERBS | frozenset(
    """
    reproduce paste freeze watch cache generate migrate measure rerun revert
    deploy configure validate benchmark profile listen wait
    """.split()
)

CLAUSE_BOUNDARY_PUNCT = COMMAS | {".", "!", "?", ":"} | DASHES

FRAME_TAILS = frozenset(
    """
    want wanted need needed like love going have has had you us me ask asked try
    trying supposed meant plan planning
    """.split()
)

RESTART_NEGATIONS = frozenset(
    """
    no not never none nothing nobody neither nor without unless except excluding
    only solely cannot can't don't doesn't didn't isn't aren't wasn't weren't
    won't wouldn't couldn't shouldn't mustn't haven't hasn't hadn't
    """.split()
)


def _starts_clause(record: Record, word_positions: list[int], start_word: int) -> bool:
    atom_index = word_positions[start_word]
    if atom_index == 0:
        return True
    previous = record.atoms[atom_index - 1]
    return previous.kind == "punct" and previous.text in CLAUSE_BOUNDARY_PUNCT


def _starts_with_opener(following: tuple[str, ...]) -> bool:
    return any(
        following[: len(opener)] == opener
        for opener in LEAD_IN_OPENERS
        if len(following) >= len(opener)
    )


def _starts_with_safe_prefix(deleted: tuple[str, ...]) -> bool:
    return any(
        deleted[: len(prefix)] == prefix
        for prefix in LEAD_IN_SAFE_PREFIXES
        if len(deleted) >= len(prefix)
    )


def _starts_with_lead_in(deleted: tuple[str, ...]) -> bool:
    return deleted[0] in {
        "i",
        "we",
        "you",
        "can",
        "could",
        "would",
        "my",
    } or _starts_with_safe_prefix(deleted)


def _orphan_to_index(words: list[str], end_word: int) -> int | None:
    """Return the index of a ``to`` the model left behind after a lead-in."""

    if end_word + 1 >= len(words) or words[end_word] != "to":
        return None
    if words[end_word + 1] not in LEAD_IN_IMPERATIVES:
        return None
    if words[end_word - 1] not in FRAME_TAILS:
        return None
    return end_word


def _restart_comma(record: Record, word_positions: list[int], end_word: int) -> bool:
    atom_index = word_positions[end_word]
    previous = record.atoms[atom_index - 1]
    return previous.kind == "punct" and previous.text in COMMAS


def _is_prefix_restatement(
    record: Record,
    words: list[str],
    word_positions: list[int],
    start_word: int,
    end_word: int,
) -> bool:
    """Allow a false-start clause restated with the same opening words.

    ``Where did the stock, where did MGM open ...`` deletes the incomplete
    first clause. Require at least two shared leading words and a punctuation
    boundary before the repair.
    """

    deleted = words[start_word:end_word]
    following = words[end_word:]
    if len(deleted) < 3 or len(following) < 2:
        return False
    shared = 0
    while shared < min(len(deleted), len(following)) and deleted[shared] == following[shared]:
        shared += 1
    if shared < 2 or shared >= len(deleted):
        return False
    lang = record.lang
    markers = PARENTHETICAL_MARKERS.get(lang, frozenset())
    repair_signals = {
        "yes",
        "yeah",
        "yep",
        "okay",
        "ok",
        "हाँ",
        "हां",
        "ठीक",
        "oui",
        "ja",
        "genau",
    }
    repaired = (
        _has_correction_cue(lang, deleted)
        or any(
            is_nonlexical_filler(word, lang) or word in markers or word in repair_signals
            for word in deleted
        )
        or deleted[0] in {"what", "where", "when", "why", "how", "which", "who", "whom", "whose"}
        or deleted[-1] in {"to", "the", "a", "an", "of", "for", "with", "and", "or"}
    )
    if not repaired:
        return False
    boundary = record.atoms[word_positions[end_word]]
    return bool(boundary.space) and any(
        atom.kind == "punct" and atom.text in COMMAS
        for atom in record.atoms[word_positions[end_word - 1] : word_positions[end_word]]
    )


def _is_lead_in_restart(
    record: Record,
    words: list[str],
    word_positions: list[int],
    start_word: int,
    end_word: int,
    lang: str,
) -> bool:
    if lang != "en" or end_word - start_word < 2:
        return False
    if not _starts_clause(record, word_positions, start_word):
        return False
    deleted = tuple(words[start_word:end_word])
    following = tuple(words[end_word : end_word + 5])
    if not following:
        return False
    if not _starts_with_lead_in(deleted):
        return False
    next_word = following[0]

    # An explicit repair marker inside the discarded phrase.
    if any(marker in deleted for marker in LEAD_IN_REPAIR_MARKERS) and (
        next_word in LEAD_IN_IMPERATIVES or _starts_with_opener(following)
    ):
        return True
    # A repeated subject at the boundary: "we should | we need to".
    if deleted[0] in {"i", "we", "you"} and next_word == deleted[0]:
        return True
    # A comma-marked restart: "I don't want you to, please ...".
    if next_word == "please" and _restart_comma(record, word_positions, end_word):
        return True
    # A spoken lead-in that hands over to a fresh lead-in or directive:
    # "I was going to we need to", "the plan is, could you ...".
    if _starts_with_opener(following):
        return True
    # A deliberating lead-in that hands over to "let's".
    return bool(
        following[:1] == ("let's",)
        and any(word in deleted for word in {"thinking", "going", "want", "wanted", "like"})
    )


def _exempt_restart_criticals(
    record: Record,
    words: list[str],
    word_positions: list[int],
    run_indices: list[int],
    end_word: int,
    exempt_atoms: set[int],
) -> None:
    """Let a restart discard a negation or conjunction when a copy survives."""

    critical = PROMPT_CRITICAL_WORDS.get("en", frozenset())
    window = set(words[end_word : end_word + 7])
    surviving_negation = bool(RESTART_NEGATIONS & window)
    for word_index in run_indices:
        word = words[word_index]
        if word not in critical:
            continue
        tail = words[word_index + 1 : word_index + 3]
        if (
            word in window
            or (word in RESTART_NEGATIONS and surviving_negation)
            or any(marker in tail for marker in LEAD_IN_REPAIR_MARKERS)
        ):
            exempt_atoms.add(word_positions[word_index])


def _has_strong_correction_cue(words: tuple[str, ...], lang: str) -> bool:
    return any(_contains(words, phrase) for phrase in STRONG_CORRECTION_CUES.get(lang, ()))


def _has_strong_cue_after(words: list[str], end_word: int, lang: str, window: int = 8) -> bool:
    following = tuple(words[end_word : end_word + window])
    return _has_strong_correction_cue(following, lang)


def _is_ambiguous_marker_phrase(words: tuple[str, ...], lang: str) -> bool:
    return any(words == phrase for phrase in MULTIWORD_MARKERS.get(lang, ()))


def _is_ambiguous_marker_word(word: str, lang: str) -> bool:
    return word in PARENTHETICAL_MARKERS.get(lang, frozenset())


def _apply_strict_filter(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    exempt_atoms: set[int],
    stats: GuardStats | None,
) -> int:
    """Restore anything that is not a high-confidence, safe deletion.

    The strict profile is for commands and code. It keeps non-lexical fillers,
    exact repetitions, partial-word stutters, explicit repair cues and rule
    deletions; it restores ambiguous discourse markers and unexplained content.
    """

    lang = record.lang
    restored = 0
    index = 0
    while index < len(words):
        if labels[word_positions[index]] != DELETE:
            index += 1
            continue
        start = index
        while index < len(words) and labels[word_positions[index]] == DELETE:
            index += 1
        end = index

        run = tuple(words[start:end])
        previous = tuple(words[max(0, start - len(run)) : start])
        following = tuple(words[end : end + len(run)])
        span_atoms = record.atoms[word_positions[start] : word_positions[end - 1] + 1]
        grammatical_repeat = _is_grammatical_repetition(
            words,
            start,
            end,
            lang,
            record=record,
            word_positions=word_positions,
        )
        ambiguous_phrase = _is_ambiguous_marker_phrase(run, lang)

        run_allowed = bool(
            _has_strong_correction_cue(run, lang)
            or _has_strong_cue_after(words, end, lang)
            or _has_cue(run, span_atoms)
            or (not grammatical_repeat and _is_repetition(run, previous, following))
            or (not grammatical_repeat and _is_stutter(run, following, span_atoms))
            or (
                all(word_positions[word_index] in exempt_atoms for word_index in range(start, end))
                and not ambiguous_phrase
                and not any(_is_ambiguous_marker_word(word, lang) for word in run)
            )
        )
        if ambiguous_phrase:
            run_allowed = False

        for word_index in range(start, end):
            atom_index = word_positions[word_index]
            word = words[word_index]
            keep = bool(
                record.atoms[atom_index].protected
                or ambiguous_phrase
                or (
                    _is_ambiguous_marker_word(word, lang)
                    and not _has_strong_correction_cue(run, lang)
                )
                or not (
                    run_allowed or is_nonlexical_filler(word, lang) or atom_index in exempt_atoms
                )
            )
            if keep:
                labels[atom_index] = KEEP
                restored += 1

    if stats is not None:
        stats.strict_restored += restored
    return restored


def _protected_deletion_allowed(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    word_index: int,
    exempt_atoms: set[int],
) -> bool:
    """A protected token may go only when a copy or an explicit repair survives.

    This is the one exception to the hard protection rule. It covers real
    disfluencies such as ``8080, no wait, 8443`` and ``--force --force`` while
    still refusing to delete an ordinary flag, path or number.
    """

    atom_index = word_positions[word_index]
    text = words[word_index]
    atom = record.atoms[atom_index]
    if atom.literal:
        return False
    # Never detach a component of an acronym, URL, version or path. Duplicate
    # evidence is about whole tokens, not one letter of ``AT&T`` or ``C++``.
    if atom_index + 1 < len(record.atoms):
        following = record.atoms[atom_index + 1]
        if not following.space and following.text in {".", ":", "/", "&", "+", "#", "_", "-"}:
            return False
    if atom_index > 0:
        previous = record.atoms[atom_index - 1]
        if not atom.space and previous.text in {".", ":", "/", "&", "+", "#", "_"}:
            return False

    # An identical copy survives nearby: this is a repetition, not a loss.
    for other in range(max(0, word_index - 3), min(len(words), word_index + 4)):
        if other == word_index:
            continue
        if words[other] == text and labels[word_positions[other]] == KEEP:
            return True

    start = word_index
    while start > 0 and labels[word_positions[start - 1]] == DELETE:
        start -= 1
    end = word_index + 1
    while end < len(words) and labels[word_positions[end]] == DELETE:
        end += 1
    run = tuple(words[start:end])

    if _has_correction_cue(record.lang, run):
        return True
    if _has_strong_cue_after(words, end, record.lang):
        return True
    if any(character.isdigit() for character in atom.text) and not any(
        character.isalpha() for character in atom.text
    ):
        atom_start = atom_index
        while atom_start > 0 and labels[atom_start - 1] == DELETE:
            atom_start -= 1
        atom_end = atom_index + 1
        while atom_end < len(labels) and labels[atom_end] == DELETE:
            atom_end += 1
        if any(
            record.atoms[index].kind == "punct"
            and record.atoms[index].text in DASHES
            and not record.atoms[index].protected
            for index in range(atom_start, atom_end)
        ):
            return True
    # Rule-based corrections already passed the structural checks.
    return bool(atom_index in exempt_atoms and _has_correction_cue(record.lang, run))


def _protect_lexical_reduplications(
    record: Record, labels: list[int], words: list[str], word_positions: list[int]
) -> int:
    restored = 0
    for phrase in LEXICAL_REDUPLICATIONS.get(record.lang, ()):
        if len(phrase) > len(words):
            continue
        for start in range(len(words) - len(phrase) + 1):
            if tuple(words[start : start + len(phrase)]) != phrase:
                continue
            for offset in range(len(phrase)):
                atom_index = word_positions[start + offset]
                if labels[atom_index] != KEEP:
                    labels[atom_index] = KEEP
                    restored += 1
    return restored


def _delete_flag_prefix(record: Record, labels: list[int], atom_index: int) -> None:
    """Remove the dashes of a deleted flag (``--force`` -> delete both dashes)."""

    index = atom_index - 1
    while index >= 0:
        atom = record.atoms[index]
        is_flag_dash = atom.text in DASHES or (len(atom.text) > 1 and set(atom.text) == {"-"})
        if atom.is_word or not is_flag_dash or atom.space:
            break
        labels[index] = DELETE
        index -= 1


def _protect_comparison_clause(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    exempt_atoms: set[int],
    stats: GuardStats | None,
) -> int:
    """Keep the reference phrase in ``Like X, Y`` comparisons.

    ``Like the auth service, the billing service ...`` must not lose the first
    ``service`` merely because the word repeats in the compared clause.
    """

    lang = record.lang
    openers = COMPARISON_OPENERS.get(lang, ())
    if not openers:
        return 0
    restored = 0
    for opener in openers:
        length = len(opener)
        for start in range(len(words) - length + 1):
            if tuple(words[start : start + length]) != opener:
                continue
            atom_start = word_positions[start]
            before = atom_start - 1
            if before >= 0 and not (
                record.atoms[before].kind == "punct"
                and (record.atoms[before].text in COMMAS or record.atoms[before].text in TERMINAL)
            ):
                continue
            if (
                opener == ("like",)
                and atom_start + 1 < len(record.atoms)
                and record.atoms[atom_start + 1].kind == "punct"
                and record.atoms[atom_start + 1].text in COMMAS
            ):
                # Filler "Like, I was tired", not a comparison.
                continue
            boundary_word = None
            for word_index in range(start + length, min(len(words), start + length + 12)):
                position = word_positions[word_index]
                previous = record.atoms[position - 1] if position > 0 else None
                if previous is None:
                    continue
                if previous.kind == "punct" and previous.text in COMMAS:
                    boundary_word = word_index
                    break
                if previous.kind == "punct" and previous.text in TERMINAL:
                    break
            if boundary_word is None:
                continue
            for word_index in range(start, boundary_word):
                atom_index = word_positions[word_index]
                if atom_index in exempt_atoms:
                    continue
                word = words[word_index]
                if is_nonlexical_filler(word, lang) or word in PARENTHETICAL_MARKERS.get(
                    lang, frozenset()
                ):
                    continue
                if labels[atom_index] == DELETE:
                    labels[atom_index] = KEEP
                    restored += 1
    if stats is not None:
        stats.words_restored += restored
    return restored


def _force_critical_prompt_words_keep(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    exempt_atoms: set[int],
    stats: GuardStats | None,
) -> int:
    """Keep negations and scope words that no correction rule deleted."""

    critical = PROMPT_CRITICAL_WORDS.get(record.lang, frozenset())
    if not critical:
        return 0
    restored = 0
    for word_index, word in enumerate(words):
        if word not in critical:
            continue
        atom_index = word_positions[word_index]
        if atom_index in exempt_atoms:
            continue
        if atom_index + 1 < len(record.atoms):
            following = record.atoms[atom_index + 1]
            if following.kind == "punct" and following.text in DASHES:
                # ``न- नए`` is a cut-off word, not the negation ``न``.
                continue
        if labels[atom_index] == DELETE:
            if any(
                words[other] == word and labels[word_positions[other]] == KEEP
                for other in range(word_index + 1, min(len(words), word_index + 9))
            ):
                continue
            labels[atom_index] = KEEP
            restored += 1
    if stats is not None:
        stats.words_restored += restored
    return restored


def _force_protected_keep(
    record: Record,
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    exempt_atoms: set[int],
    stats: GuardStats | None,
) -> int:
    restored = 0
    word_index_by_atom = {
        atom_index: word_index for word_index, atom_index in enumerate(word_positions)
    }
    for atom_index, atom in enumerate(record.atoms):
        if not (atom.protected or atom.literal):
            continue
        if labels[atom_index] != DELETE:
            continue
        word_index = word_index_by_atom.get(atom_index)
        if word_index is not None and _protected_deletion_allowed(
            record,
            labels,
            words,
            word_positions,
            word_index,
            exempt_atoms,
        ):
            _delete_flag_prefix(record, labels, atom_index)
            continue
        labels[atom_index] = KEEP
        restored += 1
    if stats is not None:
        stats.protected_restored += restored
    return restored


def _restore_repeated_phrase_copies(
    labels: list[int],
    words: list[str],
    word_positions: list[int],
    lang: str,
) -> int:
    """Keep one complete copy of an adjacent repeated phrase.

    A model span can delete the first copy and leak into the prefix of the
    surviving second copy (``क्या तुम क्या तुम``). Restore the damaged copy.
    """

    restored = 0
    index = 0
    while index < len(words):
        matched = False
        max_length = min(5, (len(words) - index) // 2)
        for length in range(max_length, 1, -1):
            first = words[index : index + length]
            second = words[index + length : index + 2 * length]
            if first != second:
                continue
            if all(_is_marker_word(word, lang) for word in first):
                continue
            first_positions = [
                word_positions[position] for position in range(index, index + length)
            ]
            second_positions = [
                word_positions[position] for position in range(index + length, index + 2 * length)
            ]
            first_labels = [labels[position] for position in first_positions]
            second_labels = [labels[position] for position in second_positions]
            if all(label == DELETE for label in first_labels) and any(
                label == DELETE for label in second_labels
            ):
                for offset, position in enumerate(second_positions):
                    if is_nonlexical_filler(second[offset], lang):
                        continue
                    if labels[position] != KEEP:
                        labels[position] = KEEP
                        restored += 1
            elif all(label == DELETE for label in second_labels) and any(
                label == DELETE for label in first_labels
            ):
                for offset, position in enumerate(first_positions):
                    if is_nonlexical_filler(first[offset], lang):
                        continue
                    if labels[position] != KEEP:
                        labels[position] = KEEP
                        restored += 1
            index += length
            matched = True
            break
        if not matched:
            index += 1
    return restored


def apply_guards(
    record: Record,
    predicted: list[int],
    *,
    mode: str = "safe",
    stats: GuardStats | None = None,
    confidence: list[float] | None = None,
    confidence_threshold: float | None = None,
    content_confidence_threshold: float | None = None,
    marker_confidence_threshold: float | None = None,
) -> list[int]:
    """Return a guarded copy of ``predicted`` (0/1 labels)."""

    if mode == "none":
        return list(predicted)
    if mode not in {"safe", "strict"}:
        raise ValueError(f"unknown guard mode {mode!r}")
    if len(predicted) != len(record.atoms):
        raise ValueError(f"{record.id}: label length mismatch")

    labels, rule_deletions = _apply_filler_rules(record, predicted, record.lang)
    if stats is not None:
        stats.rule_deletions += rule_deletions
    partial_deleted, partial_restored, partial_fragment_atoms = _trim_partial_word_repairs(
        record, labels
    )
    if stats is not None:
        stats.rule_deletions += partial_deleted
        stats.words_restored += partial_restored
    word_positions = [index for index, atom in enumerate(record.atoms) if atom.is_word]
    words = [record.atoms[index].text.casefold() for index in word_positions]
    lang = record.lang
    meta_fillers = _metalinguistic_filler_indices(record, words, word_positions, lang)
    exempt_atoms = {
        index
        for index, (before, after) in enumerate(zip(predicted, labels, strict=True))
        if before != DELETE and after == DELETE
    }

    tailless, tailless_count = _apply_tailless_restart_rule(
        record, labels, lang, word_positions, words, exempt_atoms
    )
    if tailless and stats is not None:
        stats.correction_rules += tailless_count
        stats.rule_deletions += tailless

    corrections, correction_count = _apply_correction_rule(
        record, labels, lang, word_positions, words, exempt_atoms
    )
    if corrections and stats is not None:
        stats.correction_rules += correction_count
        stats.rule_deletions += corrections
    false_starts = _apply_false_start_rule(
        record, labels, lang, word_positions, words, exempt_atoms
    )
    if false_starts and stats is not None:
        stats.false_start_rules += 1
        stats.rule_deletions += false_starts

    repetitions = _apply_repetition_rule(record, labels, words, word_positions, exempt_atoms)
    if repetitions and stats is not None:
        stats.repetition_rules += 1
        stats.rule_deletions += repetitions

    word_labels = [labels[index] for index in word_positions]

    index = 0
    while index < len(word_labels):
        if word_labels[index] != DELETE:
            index += 1
            continue
        start_word = index
        while index < len(word_labels) and word_labels[index] == DELETE:
            index += 1
        end_word = index
        run_indices = list(range(start_word, end_word))
        deleted = tuple(words[start_word:end_word])
        previous = tuple(words[max(0, start_word - len(deleted)) : start_word])
        following = tuple(words[end_word : end_word + len(deleted)])
        start_atom, end_atom = _atom_span_for(
            word_positions, labels, start_word, end_word, record.atoms
        )
        span_atoms = record.atoms[start_atom:end_atom]

        core_pairs = _core_pairs(run_indices, words, lang)
        similar_flags = _similar_flags(record, word_positions, core_pairs, words, end_word, lang)
        all_core_similar = bool(core_pairs) and len(similar_flags) == len(core_pairs)
        has_filler = any(is_nonlexical_filler(words[index], lang) for index in run_indices)

        whole_allowed = (
            _is_filler(record, deleted, start_atom, end_atom)
            or _is_repetition(deleted, previous, following)
            or _is_prefix_restatement(record, words, word_positions, start_word, end_word)
            or _is_stutter(deleted, following, span_atoms)
            or _has_cue(deleted, span_atoms)
            or all_core_similar
            or (has_filler and bool(similar_flags))
        )
        lead_in_restart = _is_lead_in_restart(
            record, words, word_positions, start_word, end_word, lang
        )
        if lead_in_restart:
            whole_allowed = True
        if (
            not whole_allowed
            and confidence is not None
            and confidence_threshold is not None
            and not any(record.atoms[word_positions[i]].marker for i in run_indices)
            and not _marker_flags(run_indices, words, lang)
            and min(confidence[word_positions[index]] for index in run_indices)
            >= confidence_threshold
        ):
            whole_allowed = True

        grammatical_repeat = _is_grammatical_repetition(
            words,
            start_word,
            end_word,
            lang,
            record=record,
            word_positions=word_positions,
        )
        acronym_neighbor = bool(
            len(run_indices) == 1
            and end_word < len(words)
            and words[end_word] == words[start_word]
            and record.atoms[word_positions[end_word]].protected
            and record.atoms[word_positions[end_word]].text
            != record.atoms[word_positions[start_word]].text
        )
        quoted = _inside_quotes(record, start_atom, end_atom)
        metalinguistic = (
            start_word > 0
            and words[start_word - 1] in {"like", "such", "as"}
            and end_word < len(words)
            and words[end_word] in {"or", "and"}
        )
        repeat_word_flags = _adjacent_repeat_flags(run_indices, words)
        rule_added_words = frozenset(
            word_index
            for word_index in run_indices
            if word_positions[word_index] in exempt_atoms
            and predicted[word_positions[word_index]] != DELETE
        )
        period_flags = _period_flags(run_indices, words, lang, rule_added_words)
        correction_flags, correction_end = _correction_trim_flags(deleted, run_indices, lang)
        literal_correction = bool(
            correction_flags
            and _literal_correction_cue(
                record,
                words,
                word_positions,
                start_word,
                deleted,
                lang,
            )
        )
        rule_precise = all(word_positions[word_index] in exempt_atoms for word_index in run_indices)
        if quoted or grammatical_repeat or metalinguistic or acronym_neighbor:
            allowed_flags = set()
        elif correction_flags and rule_precise:
            allowed_flags = set(run_indices)
        elif correction_flags and literal_correction:
            # Keep literal contrast and "I mean that ..." even when the model
            # marked the cue as a repair.
            allowed_flags = {
                word_index
                for word_index in run_indices
                if word_positions[word_index] in exempt_atoms
                or is_nonlexical_filler(words[word_index], lang)
            }
        elif correction_flags:
            cue_only = all(
                word in {token for phrase in CORRECTION_CUES.get(lang, ()) for token in phrase}
                for word in deleted
            )
            has_word_after_cue = bool(
                correction_end is not None and correction_end < len(run_indices)
            )
            if cue_only and not whole_allowed:
                # A bare model-predicted cue without a wrong phrase or repair
                # is ordinary speech (``We actually shipped``), not a
                # correction. Structural rule deletions are handled above.
                allowed_flags = set()
            elif has_word_after_cue:
                # The model span reaches into the repair. Keep only the
                # rule-backed wrong phrase and cue; restore the extra content.
                allowed_flags = {
                    word_index
                    for word_index in run_indices
                    if word_positions[word_index] in exempt_atoms
                }
            else:
                allowed_flags = set(correction_flags)
                allowed_flags.update(
                    word_index
                    for word_index in run_indices
                    if is_nonlexical_filler(words[word_index], lang)
                    or word_positions[word_index] in exempt_atoms
                )
        elif (
            len(run_indices) >= 4
            and len(repeat_word_flags) >= 2
            and not _has_correction_cue(lang, deleted)
        ):
            # A run that contains two separate stutters plus content between
            # them is over-broad; keep only the repeated copies.
            allowed_flags = repeat_word_flags | {
                word_index
                for word_index in run_indices
                if is_nonlexical_filler(words[word_index], lang)
            }
        elif period_flags:
            allowed_flags = period_flags
        elif whole_allowed:
            marker_flags = _marker_flags(run_indices, words, lang)
            if marker_flags and not _has_correction_cue(lang, deleted):
                # The model may include the instruction verb in the same span
                # as a parenthetical marker (``Check, I guess, ...``). Delete
                # the marker, not the verb.
                allowed_flags = marker_flags | {
                    word_index
                    for word_index in run_indices
                    if is_nonlexical_filler(words[word_index], lang)
                    or word_positions[word_index] in exempt_atoms
                }
            else:
                allowed_flags = set(run_indices)
                if lead_in_restart:
                    extension = _orphan_to_index(words, end_word)
                    if extension is not None:
                        labels[word_positions[extension]] = DELETE
                        exempt_atoms.add(word_positions[extension])
                        if stats is not None:
                            stats.rule_deletions += 1
                    _exempt_restart_criticals(
                        record,
                        words,
                        word_positions,
                        run_indices,
                        end_word,
                        exempt_atoms,
                    )
        else:
            allowed_flags = (
                _repeat_flags(core_pairs, run_indices, words, start_word, end_word, lang) or set()
            )
            allowed_flags.update(similar_flags)
            allowed_flags.update(
                word_index
                for word_index in run_indices
                if is_nonlexical_filler(words[word_index], lang)
            )
            # Rule-based deletions are evidence the model may not share.
            allowed_flags.update(
                word_index
                for word_index in run_indices
                if word_positions[word_index] in exempt_atoms
            )

        if whole_allowed and _has_correction_cue(lang, deleted):
            extended_end = _extend_repeated_preposition(
                record,
                word_positions,
                words,
                start_word,
                end_word,
                end_atom,
                lang,
            )
            if extended_end > end_atom:
                for atom_index in range(end_atom, extended_end):
                    labels[atom_index] = DELETE
                exempt_atoms.update(range(end_atom, extended_end))
                if stats is not None:
                    stats.corrections_expanded += 1
                end_atom = extended_end

        if meta_fillers:
            allowed_flags.difference_update(meta_fillers)

        if stats is not None:
            stats.spans_seen += 1
            if allowed_flags == set(run_indices):
                stats.spans_kept += 1
                stats.words_kept += len(run_indices)
            elif allowed_flags:
                stats.spans_trimmed += 1
                stats.words_kept += len(allowed_flags)
                stats.words_vetoed += len(run_indices) - len(allowed_flags)
            else:
                stats.spans_vetoed += 1
                stats.words_vetoed += len(run_indices)

        for word_index in run_indices:
            labels[word_positions[word_index]] = DELETE if word_index in allowed_flags else KEEP
        if allowed_flags != set(run_indices):
            for atom_index in range(start_atom, end_atom):
                if not record.atoms[atom_index].is_word:
                    labels[atom_index] = KEEP

    restored = 0
    index = 0
    while index < len(words):
        end = index + 1
        while end < len(words) and words[end] == words[index]:
            end += 1
        word = words[index]
        # A repeated fragment completed by the next word (``wa wa was``,
        # ``sé sé sépia``) is a partial stutter: every copy is disfluent.
        completes_fragment = bool(
            end < len(words)
            and len(words[end]) > len(word)
            and words[end].startswith(word)
            and not _is_marker_word(word, record.lang)
            and not is_nonlexical_filler(word, record.lang)
        )
        if (
            end - index > 1
            and not is_nonlexical_filler(word, record.lang)
            and not completes_fragment
            and all(labels[word_positions[position]] == DELETE for position in range(index, end))
        ):
            # Keep the last copy: repairs and fluent repetitions keep the
            # later copy and discard the earlier false start. If a rule added
            # the deletion while the model kept a different copy, restore the
            # rule-added copy instead of rewriting the model's choice.
            kept_position = end - 1
            added_positions = [
                position
                for position in range(index, end)
                if word_positions[position] in exempt_atoms
                and predicted[word_positions[position]] != DELETE
            ]
            if 0 < len(added_positions) < end - index:
                kept_position = added_positions[0]
            labels[word_positions[kept_position]] = KEEP
            restored += 1
        index = end
    if stats is not None:
        stats.words_restored += restored

    phrase_restored = _restore_repeated_phrase_copies(labels, words, word_positions, lang)
    if stats is not None:
        stats.words_restored += phrase_restored

    stutter_restored = _restore_before_partial_stutter(record, labels)
    if stats is not None:
        stats.words_restored += stutter_restored

    marker_phrase_atoms: set[int] = set()
    for phrase in MULTIWORD_MARKERS.get(lang, ()):
        length = len(phrase)
        if length > len(words):
            continue
        for start in range(len(words) - length + 1):
            if tuple(words[start : start + length]) != phrase:
                continue
            positions = word_positions[start : start + length]
            if all(labels[position] == DELETE for position in positions):
                marker_phrase_atoms.update(positions)

    if confidence is not None and content_confidence_threshold is not None:
        content_restored = 0
        for index, atom in enumerate(record.atoms):
            is_confident_marker = (
                marker_confidence_threshold is not None and is_marker_atom(atom, lang)
            ) or index in marker_phrase_atoms
            if (
                index not in exempt_atoms
                and index not in partial_fragment_atoms
                and labels[index] == DELETE
                and is_content_atom(record, atom, index)
                and not is_confident_marker
                and confidence[index] < content_confidence_threshold
            ):
                labels[index] = KEEP
                content_restored += 1
        if stats is not None:
            stats.content_restored += content_restored

    if mode == "strict":
        _apply_strict_filter(record, labels, words, word_positions, exempt_atoms, stats)

    # A constraint must survive even when the model labels it a filler.
    _force_critical_prompt_words_keep(record, labels, words, word_positions, exempt_atoms, stats)
    _protect_comparison_clause(record, labels, words, word_positions, exempt_atoms, stats)

    # Protection is a hard invariant, not a model feature. This runs after the
    # confidence overrides so no threshold can delete a flag, path or code span.
    _force_protected_keep(record, labels, words, word_positions, exempt_atoms, stats)
    _protect_lexical_reduplications(record, labels, words, word_positions)

    punctuation_trimmed = _trim_marker_punctuation(record, labels, lang)
    if stats is not None:
        stats.punctuation_trimmed += punctuation_trimmed

    punctuation_restored = _restore_orphan_punctuation(record, labels)
    if stats is not None:
        stats.punctuation_restored += punctuation_restored

    dash_restored = _protect_dash_neighbours(record, labels)
    if stats is not None:
        stats.words_restored += dash_restored

    return labels
