"""ONNX Runtime inference for the exported MiniLM-CRF tagger.

The ONNX graph returns emissions. Viterbi and the forward-backward marginals
run here in NumPy using the CRF parameters saved next to the graph.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from pathlib import Path

import numpy as np

from .encode import (
    PRODUCTION_CHUNK_OVERLAP_ATOMS,
    PRODUCTION_STITCH,
    PRODUCTION_WINDOW_LENGTH,
    PRODUCTION_WINDOW_MIN_LENGTH,
    TransformerItem,
    encode_records,
)
from .schema import Record


def viterbi(
    emissions: np.ndarray,
    length: int,
    start: np.ndarray,
    end: np.ndarray,
    transitions: np.ndarray,
) -> list[int]:
    """Decode one sequence exactly like :meth:`CRF.viterbi`."""

    score = start + emissions[0]
    backpointers: list[np.ndarray] = []
    for step in range(1, length):
        candidates = score[:, None] + transitions
        backpointers.append(candidates.argmax(axis=0))
        score = candidates.max(axis=0) + emissions[step]
    last = int((score + end).argmax())
    path = [0] * length
    path[-1] = last
    tag = last
    for step in range(length - 1, 0, -1):
        tag = int(backpointers[step - 1][tag])
        path[step - 1] = tag
    return path


def _logaddexp_pair(first: float, second: float) -> float:
    if first >= second:
        return first + math.log1p(math.exp(second - first))
    return second + math.log1p(math.exp(first - second))


def marginals(
    emissions: np.ndarray,
    length: int,
    start: np.ndarray,
    end: np.ndarray,
    transitions: np.ndarray,
) -> np.ndarray:
    """Return P(tag=1) per atom, matching :meth:`CRF.marginals`.

    The binary CRF recurrence is tiny; pure Python scalars avoid hundreds of
    tiny NumPy array allocations per utterance.
    """

    if length == 0:
        return np.zeros(0, dtype=np.float64)
    em0 = emissions[:length, 0].tolist()
    em1 = emissions[:length, 1].tolist()
    s0, s1 = float(start[0]), float(start[1])
    e0, e1 = float(end[0]), float(end[1])
    t00, t01 = float(transitions[0, 0]), float(transitions[0, 1])
    t10, t11 = float(transitions[1, 0]), float(transitions[1, 1])

    alpha0 = [0.0] * length
    alpha1 = [0.0] * length
    alpha0[0] = s0 + em0[0]
    alpha1[0] = s1 + em1[0]
    for step in range(1, length):
        alpha0[step] = _logaddexp_pair(alpha0[step - 1] + t00, alpha1[step - 1] + t10) + em0[step]
        alpha1[step] = _logaddexp_pair(alpha0[step - 1] + t01, alpha1[step - 1] + t11) + em1[step]

    beta0 = [0.0] * length
    beta1 = [0.0] * length
    beta0[-1] = e0
    beta1[-1] = e1
    for step in range(length - 2, -1, -1):
        beta0[step] = _logaddexp_pair(
            t00 + em0[step + 1] + beta0[step + 1],
            t01 + em1[step + 1] + beta1[step + 1],
        )
        beta1[step] = _logaddexp_pair(
            t10 + em0[step + 1] + beta0[step + 1],
            t11 + em1[step + 1] + beta1[step + 1],
        )

    final0 = alpha0[-1] + e0
    final1 = alpha1[-1] + e1
    log_z = _logaddexp_pair(final0, final1)
    return np.fromiter(
        (math.exp(alpha1[step] + beta1[step] - log_z) for step in range(length)),
        dtype=np.float64,
        count=length,
    )


def _edge_weights(length: int, *, cap: int = 8) -> np.ndarray:
    """Per-atom weights rising from each window edge toward its centre."""

    if length <= 0:
        return np.zeros(0, dtype=np.float64)
    positions = np.arange(length)
    distance = np.minimum(positions, length - 1 - positions) + 1
    return np.minimum(distance, cap).astype(np.float64)


def _stitch_emissions(
    entries: list[tuple[int, np.ndarray]],
    total_length: int,
) -> np.ndarray:
    """Edge-weighted mean of overlapping window emissions, per atom.

    Atoms near a window edge have context on one side only, so centre
    atoms weigh more. Atoms no window covers keep zero emissions; callers
    that encode through :func:`unfiller.encode.encode_records` always
    cover every atom.
    """

    stitched = np.zeros((total_length, 2), dtype=np.float64)
    weights = np.zeros(total_length, dtype=np.float64)
    for start, emissions in entries:
        rows = np.asarray(emissions, dtype=np.float64)
        end = start + len(rows)
        if len(rows) == 0 or start < 0 or end > total_length:
            raise ValueError("window emissions fall outside the record")
        window_weights = _edge_weights(len(rows))
        stitched[start:end] += rows * window_weights[:, None]
        weights[start:end] += window_weights
    uncovered = weights <= 0
    weights[uncovered] = 1.0
    return stitched / weights[:, None]


def _has_overlap(entries: list[tuple[int, np.ndarray]], total_length: int) -> bool:
    coverage = np.zeros(total_length, dtype=np.int64)
    for start, emissions in entries:
        coverage[start : start + len(emissions)] += 1
    return bool((coverage > 1).any())


def _batches(items: list[TransformerItem], batch_size: int) -> Iterator[list[TransformerItem]]:
    for start in range(0, len(items), batch_size):
        yield items[start : start + batch_size]


def _valid_subwords(item: TransformerItem) -> int:
    """Length without right-padding, which batches from encode_records may carry."""

    length = min(len(item.input_ids), len(item.attention_mask))
    while length > 0 and item.attention_mask[length - 1] == 0:
        length -= 1
    return length or len(item.input_ids)


def _feed(batch: list[TransformerItem]) -> dict[str, np.ndarray]:
    lengths = [_valid_subwords(item) for item in batch]
    max_subwords = max(lengths)
    max_atoms = max(len(item.atom_positions) for item in batch)
    input_ids = np.zeros((len(batch), max_subwords), dtype=np.int64)
    attention_mask = np.zeros_like(input_ids)
    atom_positions = np.zeros((len(batch), max_atoms), dtype=np.int64)
    for row, (item, length) in enumerate(zip(batch, lengths, strict=True)):
        input_ids[row, :length] = item.input_ids[:length]
        attention_mask[row, :length] = item.attention_mask[:length]
        atom_positions[row, : len(item.atom_positions)] = item.atom_positions
    return {
        "input_ids": input_ids,
        "attention_mask": attention_mask,
        "atom_positions": atom_positions,
    }


class OnnxTagger:
    def __init__(
        self,
        model_dir: str | Path,
        *,
        threads: int | None = None,
        onnx_file: str | None = None,
        tokenizer: str = "auto",
        chunk_overlap_atoms: int = PRODUCTION_CHUNK_OVERLAP_ATOMS,
        window_length: int = PRODUCTION_WINDOW_LENGTH,
        window_min_length: int = PRODUCTION_WINDOW_MIN_LENGTH,
        stitch: str = PRODUCTION_STITCH,
    ) -> None:
        # Long records use overlapping 64-subword windows with stitched
        # emissions by default; pass zero lengths to keep legacy full-window
        # encoding. ``stitch="auto"`` keeps the legacy per-window decode
        # unless overlapping windows need stitching. ``"emissions"`` always
        # stitches; ``"last"`` always uses the legacy overwrite.
        if stitch not in {"auto", "last", "emissions"}:
            raise ValueError(f"unknown stitch mode {stitch!r}")
        if chunk_overlap_atoms < 0 or window_length < 0 or window_min_length < 0:
            raise ValueError("chunking parameters must be >= 0")
        self.chunk_overlap_atoms = chunk_overlap_atoms
        self.window_length = window_length
        self.window_min_length = window_min_length
        self.stitch = stitch
        import onnxruntime as ort

        from .fast_tokenizer import FastTokenizer

        model_dir = Path(model_dir)
        metadata = json.loads((model_dir / "runtime.json").read_text(encoding="utf-8"))
        options = ort.SessionOptions()
        if threads:
            options.intra_op_num_threads = threads
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(
            str(model_dir / (onnx_file or metadata["onnx"])),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        if tokenizer not in {"auto", "full", "pruned"}:
            raise ValueError(f"unknown tokenizer {tokenizer!r}")
        pruned_dir = model_dir / "tokenizer-pruned"
        use_pruned = tokenizer == "pruned" or (
            tokenizer == "auto" and (pruned_dir / "tokenizer.json").exists()
        )
        tokenizer_dir = pruned_dir if use_pruned else model_dir / "tokenizer"
        if not (tokenizer_dir / "tokenizer.json").exists():
            raise FileNotFoundError(f"missing tokenizer at {tokenizer_dir}")
        self.tokenizer = FastTokenizer.from_dir(tokenizer_dir)
        # The pruned tokenizer renumbers ids to the embedding-table order, so
        # no original-id remap is needed.
        self.original_ids: list[int] = (
            list(range(metadata["vocab_size"])) if use_pruned else metadata["original_ids"]
        )
        self.tokenizer_kind = "pruned" if use_pruned else "full"
        crf = np.load(model_dir / "crf.npz")
        self.start = crf["start"].astype(np.float32)
        self.end = crf["end"].astype(np.float32)
        self.transitions = crf["transitions"].astype(np.float32)
        self.model_dir = model_dir

    def encode(self, records: list[Record]) -> list[TransformerItem]:
        original_ids = None if self.tokenizer_kind == "pruned" else self.original_ids
        return encode_records(
            records,
            self.tokenizer,
            original_ids,
            chunk_overlap_atoms=self.chunk_overlap_atoms,
            window_length=self.window_length,
            window_min_length=self.window_min_length,
        )

    def _emissions(self, items: list[TransformerItem], batch_size: int) -> Iterator[tuple]:
        for batch in _batches(items, batch_size):
            output = self.session.run(["emissions"], _feed(batch))[0]
            for row, item in enumerate(batch):
                yield item, output[row, : len(item.atom_positions)]

    def _grouped_emissions(
        self, items: list[TransformerItem], batch_size: int
    ) -> Iterator[tuple[Record, list[tuple[int, np.ndarray]]]]:
        grouped: dict[str, tuple[Record, list[tuple[int, np.ndarray]]]] = {}
        for item, emissions in self._emissions(items, batch_size):
            record, entries = grouped.setdefault(item.record.id, (item.record, []))
            entries.append((item.chunk_start, np.asarray(emissions)))
        yield from grouped.values()

    def _use_global_stitch(self, entries: list[tuple[int, np.ndarray]], total_length: int) -> bool:
        stitch = getattr(self, "stitch", "auto")
        if stitch == "emissions":
            return True
        if stitch == "last":
            return False
        return _has_overlap(entries, total_length)

    def predict(self, items: list[TransformerItem], *, batch_size: int = 1) -> dict[str, list[int]]:
        # Batch 1 matches the dictation worker and avoids the padding-sensitive
        # int8 activation quantization of batched variable-length inputs.
        output: dict[str, list[int]] = {
            item.record.id: [0] * len(item.record.atoms) for item in items
        }
        for record, entries in self._grouped_emissions(items, batch_size):
            total = len(record.atoms)
            if self._use_global_stitch(entries, total):
                stitched = _stitch_emissions(entries, total)
                output[record.id] = viterbi(stitched, total, self.start, self.end, self.transitions)
                continue
            for start, emissions in entries:
                length = len(emissions)
                path = viterbi(emissions, length, self.start, self.end, self.transitions)
                output[record.id][start : start + length] = path
        return output

    def predict_proba(
        self, items: list[TransformerItem], *, batch_size: int = 1
    ) -> dict[str, list[float]]:
        output: dict[str, list[float]] = {
            item.record.id: [0.0] * len(item.record.atoms) for item in items
        }
        for record, entries in self._grouped_emissions(items, batch_size):
            total = len(record.atoms)
            if self._use_global_stitch(entries, total):
                stitched = _stitch_emissions(entries, total)
                output[record.id] = marginals(
                    stitched, total, self.start, self.end, self.transitions
                ).tolist()
                continue
            for start, emissions in entries:
                length = len(emissions)
                values = marginals(emissions, length, self.start, self.end, self.transitions)
                output[record.id][start : start + length] = values.tolist()
        return output


def clean_text(
    tagger: OnnxTagger,
    text: str,
    lang: str = "en",
    *,
    strict: bool = False,
) -> str:
    """Run the ONNX tagger and safety guard on one plain-text transcript."""

    from .atoms import atomize
    from .policy import CONTENT_THRESHOLDS, decode_record
    from .render import render

    atoms, leading = atomize(text)
    if not atoms:
        return ""
    record = Record(
        id="cleanup",
        lang=lang,
        source=text,
        atoms=atoms,
        labels=[0] * len(atoms),
        leading=leading,
    )
    items = tagger.encode([record])
    probabilities = tagger.predict_proba(items, batch_size=1)[record.id]
    labels = decode_record(
        record,
        probabilities,
        lang=lang,
        guard="strict" if strict else "safe",
        content_confidence=0.7,
        content_confidence_map=CONTENT_THRESHOLDS,
    )
    return render(record, labels)
