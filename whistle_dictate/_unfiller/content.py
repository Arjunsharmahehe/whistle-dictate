"""Content-word heuristic for the over-deletion metric.

This is deliberately conservative: names, numbers, URLs, emails, paths and
capitalized non-initial words count as content, and so do ambiguous discourse
markers (``like``, ``so``, ``actually``, ``right``). Non-lexical fillers are the
only tokens excluded, because deleting those is the task.

The heuristic is a stand-in for POS tagging. It is applied identically to gold
and predictions and can be replaced later without changing the metric's shape.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .atoms import Atom
from .schema import Record

COMMON_STOPWORDS: dict[str, frozenset[str]] = {
    "en": frozenset(
        """
        a an the and or but if then than because as of at by for from in into on onto to with
        without about over under between through during before after above below up down out off
        again further once here there when where why how all any both each few more most other
        some such only own same too
        i me my mine myself we us our ours ourselves you your yours yourself yourselves he him his
        himself she her hers herself it its itself they them their theirs themselves this these
        those who whom whose which what am is are was were be been being have has had having do
        does did doing will would shall should can could may might must
        """.split()
    ),
    "de": frozenset(
        """
        der die das den dem des ein eine einer eines einem einen und oder aber wenn dann als weil
        dass ob wie wo was wer warum mit ohne für von zu zum zur aus bei nach vor über unter
        zwischen durch gegen um an auf in im am ist sind war waren sein seine seinem seinen seiner
        habe hast hat haben hatte hatten werde wird werden wurde wurden kann können könnte muss
        müssen soll sollen will wollen ich du er sie es wir ihr mich dich sich uns euch mir dir ihm
        ihnen mein dein unser euer nicht kein keine keinen keiner nur auch noch schon mal
        """.split()
    ),
    "fr": frozenset(
        """
        le la les un une des du de au aux et ou mais si alors que qui quoi dont où quand comme
        parce car pour par avec sans sur sous dans entre chez vers contre depuis pendant avant
        après ce cet cette ces mon ton son notre votre leur je tu il elle on nous vous ils elles
        me te se moi toi lui eux est sont était étaient être ai as a avons avez ont avait avaient
        avoir fais fait faire vais va allons allez vont aller peux peut pouvons pouvez peuvent
        pouvoir veux veut voulons voulez veulent vouloir dois doit devons devez doivent devoir ne
        pas jamais rien très aussi encore déjà tout tous toute toutes
        """.split()
    ),
    "hi": frozenset(
        """
        है हैं था थी थे हो हूँ हूं का की के को में से पर और या लेकिन कि जो कौन कैसे कब कहाँ यह ये
        वह उस इस अपने मेरा मेरी मेरे तेरा तेरी तेरे उसका उसकी उसके भी ही बहुत कर करो करना किया
        गया गयी गए रहा रही रहे
        """.split()
    ),
}

NONLEXICAL_FILLERS: dict[str, frozenset[str]] = {
    "en": frozenset("um uhm uh uhh er erm ah eh hmm mm mmm mhm".split()),
    "de": frozenset("äh ähm ähem ehm hm hmm mhm öh".split()),
    "fr": frozenset("euh heu hum hmm euhm".split()),
    "hi": frozenset("उम उम्म उम्म्म अह हम्म हम्म्म एह ओह अं".split()),
}

_MARKER_LANGUAGES = {"en", "de", "fr"}
_TERMINAL_PUNCT = {".", "?", "!"}

_FILLER_PATTERNS = {
    "en": re.compile(r"^(?:u+h+m*|u+m+|e+r+m*|e+m+|a+h+|e+h+|h+m+|m+h+)$"),
    "de": re.compile(r"^(?:ä+h+m*|a+h+|e+h+m*|h+m+|ö+h+m*|ö+w+m*|u+h+m*|u+m{2,}|e+m+)$"),
    "fr": re.compile(r"^(?:e+u+h*|e+u+m+|h+e+u+|h+u+m+|h+m+|u+m+h*)$"),
}
_HINDI_FILLER_PATTERN = re.compile(
    r"^(?:"
    r"उम(?:्?[मह])*्?"
    r"|उह(?:्?ह)*्?"
    r"|अम(?:्?म)*्?"
    r"|अह(?:्?[हम])*्?"
    r"|हम(?:्?म)+्?"
    r"|एह(?:्?ह)*्?"
    r"|ओह(?:्?ह)*्?"
    r"|अं"
    r")$"
)


def _canonical_filler(text: str) -> str:
    stripped = re.sub(r"[^\w]", "", text.casefold())
    return re.sub(r"(.)\1+", r"\1", stripped)


@lru_cache(maxsize=8192)
def is_nonlexical_filler(text: str, lang: str) -> bool:
    folded = text.casefold()
    if folded in NONLEXICAL_FILLERS.get(lang, frozenset()):
        return True
    if lang == "de" and re.fullmatch(r"u+m{2,}", folded):
        # ``umm`` is a hesitation; ``um`` is the preposition.
        return True
    if len(folded) >= 2 and len(set(folded)) == 1:
        return True
    if lang == "hi" and _HINDI_FILLER_PATTERN.fullmatch(folded):
        return True
    canonical = _canonical_filler(text)
    if not canonical:
        return False
    pattern = _FILLER_PATTERNS.get(lang)
    return bool(pattern and pattern.fullmatch(canonical))


def _is_sentence_initial(record: Record, atom_index: int) -> bool:
    index = atom_index - 1
    while index >= 0:
        atom = record.atoms[index]
        if atom.is_word:
            return False
        if atom.text in _TERMINAL_PUNCT:
            return True
        index -= 1
    return True


def is_content_atom(record: Record, atom: Atom, atom_index: int) -> bool:
    """True when deleting this atom would count as content over-deletion."""

    if not atom.is_word:
        return False
    if atom.protected:
        return True

    text = atom.text
    if any(char.isdigit() for char in text):
        return True
    if len(text) > 1 and text.isupper() and any(char.isalpha() for char in text):
        return True
    if (
        record.lang in _MARKER_LANGUAGES
        and not _is_sentence_initial(record, atom_index)
        and text[:1].isupper()
    ):
        return True
    if is_nonlexical_filler(text, record.lang):
        return False
    return text.casefold() not in COMMON_STOPWORDS.get(record.lang, frozenset())
