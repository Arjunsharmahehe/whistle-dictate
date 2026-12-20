"""Tokenization and chunking for the MiniLM student.

Kept free of torch so the ONNX runtime can import the encoder without loading
the training stack.
"""

from __future__ import annotations

from dataclasses import dataclass

from .schema import Record

# Production long-context defaults (ONNX and evaluation entry points). The
# encoder keeps legacy defaults so training and PyTorch callers are unchanged
# unless they opt in explicitly.
PRODUCTION_CHUNK_OVERLAP_ATOMS = 24
PRODUCTION_WINDOW_LENGTH = 64
PRODUCTION_WINDOW_MIN_LENGTH = 128
PRODUCTION_STITCH = "auto"


@dataclass
class TransformerItem:
    record: Record
    input_ids: list[int]
    attention_mask: list[int]
    atom_positions: list[int]
    labels: list[int]
    chunk_start: int = 0
    chunk_end: int = -1


def _token_length(tokenizer, atom_texts: list[str]) -> int:
    # ``truncation=False`` alone is not enough: FastTokenizer ignores it
    # and truncates at its last-set global limit, which an earlier
    # ``_encode_chunk`` call may have lowered to the window size. Pass a
    # limit provably above the true length instead (every subword covers
    # at least one byte; a character has at most four UTF-8 bytes).
    bound = 2 + 4 * sum(len(text) for text in atom_texts)
    try:
        encoded = tokenizer(
            [atom_texts],
            is_split_into_words=True,
            truncation=False,
            max_length=bound,
        )
    except TypeError:
        encoded = tokenizer(
            [atom_texts],
            is_split_into_words=True,
            truncation=False,
        )
    return len(encoded["input_ids"][0])


def _chunk_ranges(
    measure,
    atom_texts: list[str],
    max_length: int,
    *,
    overlap_atoms: int = 0,
) -> list[tuple[int, int]]:
    """Split atoms into windows that fit, preferring sentence boundaries.

    With ``overlap_atoms`` > 0 consecutive windows share that many atoms:
    the next window starts ``overlap_atoms`` before the previous window
    ends. Snapping is then stricter (at least half the window, wider than
    the overlap, and past the previous window's end) so a snapped boundary
    cannot be re-selected forever when windows overlap. The next start
    always advances past the current start, so the loop terminates and
    every atom is covered by at least one window.
    """

    if overlap_atoms < 0:
        raise ValueError("overlap_atoms must be >= 0")
    ranges: list[tuple[int, int]] = []
    start = 0
    previous_end = -1
    total = len(atom_texts)
    while start < total:
        if measure(atom_texts[start:]) <= max_length:
            end = total
        else:
            low, high = start + 1, total
            end = start + 1
            while low <= high:
                middle = (low + high) // 2
                if measure(atom_texts[start:middle]) <= max_length:
                    end = middle
                    low = middle + 1
                else:
                    high = middle - 1
            boundary = None
            for index in range(end - 1, start, -1):
                if atom_texts[index] in {".", "?", "!", "।"}:
                    boundary = index + 1
                    break
            if overlap_atoms:
                min_snapped = max(1, (end - start) // 2)
                if (
                    boundary is not None
                    and boundary - start >= min_snapped
                    and boundary - start > overlap_atoms
                    and boundary > previous_end
                ):
                    end = boundary
            elif boundary is not None and boundary - start >= max(1, (end - start) // 3):
                end = boundary
        if end <= start:
            raise ValueError("could not fit a single atom into the model window")
        ranges.append((start, end))
        if end >= total:
            break
        previous_end = end
        following = end - overlap_atoms
        if following <= start:
            following = start + 1
        start = following
    return ranges


def _map_ids(
    tokens: list[int],
    remap: dict[int, int] | None,
    unk_new: int,
) -> list[int]:
    if remap is None:
        return tokens
    return [remap.get(token, unk_new) for token in tokens]


def _encode_chunk(
    record: Record,
    start: int,
    end: int,
    tokenizer,
    remap: dict[int, int] | None,
    unk_new: int,
    max_length: int,
) -> TransformerItem:
    atom_texts = [atom.text for atom in record.atoms[start:end]]
    encoded = tokenizer(
        [atom_texts],
        is_split_into_words=True,
        padding=True,
        truncation=True,
        max_length=max_length,
    )
    word_ids = encoded.word_ids(batch_index=0)
    first_position: dict[int, int] = {}
    for position, word_id in enumerate(word_ids):
        if word_id is not None and word_id not in first_position:
            first_position[word_id] = position
    atom_positions = []
    for atom_index in range(len(atom_texts)):
        position = first_position.get(atom_index)
        if position is None:
            raise ValueError(f"{record.id}: atom {atom_index} does not fit in the model window")
        atom_positions.append(position)
    mapped = _map_ids(encoded["input_ids"][0], remap, unk_new)
    return TransformerItem(
        record=record,
        input_ids=mapped,
        attention_mask=encoded["attention_mask"][0],
        atom_positions=atom_positions,
        labels=list(record.labels[start:end]),
        chunk_start=start,
        chunk_end=end,
    )


def _encode_long_record(
    record: Record,
    tokenizer,
    remap: dict[int, int] | None,
    unk_new: int,
    max_length: int,
    *,
    overlap_atoms: int = 0,
) -> list[TransformerItem]:
    atom_texts = [atom.text for atom in record.atoms]
    ranges = _chunk_ranges(
        lambda subset: _token_length(tokenizer, subset),
        atom_texts,
        max_length,
        overlap_atoms=overlap_atoms,
    )
    return [
        _encode_chunk(record, start, end, tokenizer, remap, unk_new, max_length)
        for start, end in ranges
    ]


def encode_records(
    records: list[Record],
    tokenizer,
    original_ids: list[int] | None,
    *,
    max_length: int = 512,
    chunk_overlap_atoms: int = 0,
    window_length: int = 0,
    window_min_length: int = 0,
) -> list[TransformerItem]:
    """Encode records, optionally windowed for long inputs.

    Defaults preserve the historical behaviour exactly: one item per
    record, splitting without overlap only when a record exceeds
    ``max_length`` subwords.

    ``window_length`` (subwords, <= ``max_length``) makes records longer
    than ``window_min_length`` subwords (default: ``window_length``)
    encode as windows of at most that many subwords instead of one long
    window. ``chunk_overlap_atoms`` is the number of atoms shared by
    consecutive windows. Records at or below the trigger are never
    windowed, so short inputs encode identically either way.
    """

    if chunk_overlap_atoms < 0:
        raise ValueError("chunk_overlap_atoms must be >= 0")
    if window_length < 0 or window_min_length < 0:
        raise ValueError("window lengths must be >= 0")
    if window_length > max_length:
        raise ValueError("window_length must be <= max_length")
    effective_window = window_length or max_length
    window_trigger = window_min_length or effective_window
    use_windows = bool(window_length or window_min_length)
    # Pruned tokenizers already emit the model's compact ids, so callers can
    # pass ``None`` to skip rebuilding a 10k-entry remap for every call.
    if original_ids is None:
        remap = None
        unk_new = 3
    else:
        remap = {original: new for new, original in enumerate(original_ids)}
        unk_new = remap.get(tokenizer.unk_token_id, 3)
    items: list[TransformerItem] = []

    for start in range(0, len(records), 16):
        chunk = records[start : start + 16]
        atom_lists = [[atom.text for atom in record.atoms] for record in chunk]
        encoded = tokenizer(
            atom_lists,
            is_split_into_words=True,
            padding=True,
            truncation=True,
            max_length=max_length,
        )
        word_ids_batch = [encoded.word_ids(batch_index=row) for row in range(len(chunk))]
        input_batch = encoded["input_ids"]
        mask_batch = encoded["attention_mask"]

        for row, record in enumerate(chunk):
            word_ids = word_ids_batch[row]
            first_position: dict[int, int] = {}
            for position, word_id in enumerate(word_ids):
                if word_id is not None and word_id not in first_position:
                    first_position[word_id] = position
            atom_positions = []
            for atom_index in range(len(record.atoms)):
                position = first_position.get(atom_index)
                if position is None:
                    atom_positions = []
                    break
                atom_positions.append(position)
            if not atom_positions:
                if record.atoms:
                    items.extend(
                        _encode_long_record(
                            record,
                            tokenizer,
                            remap,
                            unk_new,
                            effective_window,
                            overlap_atoms=chunk_overlap_atoms,
                        )
                    )
                continue
            content_tokens = sum(1 for word_id in word_ids if word_id is not None)
            if use_windows and content_tokens > window_trigger:
                # The fast path proved this record fits ``max_length`` but
                # exceeds the (shorter) window trigger, so re-encode it as
                # windows. Its single ``max_length`` ranges collapse to one
                # window when no shorter window was requested.
                items.extend(
                    _encode_long_record(
                        record,
                        tokenizer,
                        remap,
                        unk_new,
                        effective_window,
                        overlap_atoms=chunk_overlap_atoms,
                    )
                )
                continue
            mapped = _map_ids(input_batch[row], remap, unk_new)
            items.append(
                TransformerItem(
                    record=record,
                    input_ids=mapped,
                    attention_mask=mask_batch[row],
                    atom_positions=atom_positions,
                    labels=list(record.labels),
                    chunk_start=0,
                    chunk_end=len(record.atoms),
                )
            )
    return items
