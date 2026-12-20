"""A small tokenizer adapter for the exported ONNX models.

The tokenizer is a ``tokenizers`` model loaded directly from ``tokenizer.json``.
This avoids importing ``transformers`` (and, in a torch environment, torch)
just to run the ONNX encoder. The adapter keeps only the part of the
Hugging Face call signature that ``unfiller.encode`` uses: a batch of
pre-tokenized atoms in, ids/mask/word_ids out.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class TokenizedBatch(dict):
    """Minimal stand-in for ``transformers.BatchEncoding``."""

    def __init__(self, encodings: list[Any]) -> None:
        super().__init__(
            input_ids=[encoding.ids for encoding in encodings],
            attention_mask=[encoding.attention_mask for encoding in encodings],
        )
        self._encodings = encodings

    def word_ids(self, batch_index: int = 0) -> list[int | None]:
        return self._encodings[batch_index].word_ids


class FastTokenizer:
    """``tokenizers.Tokenizer`` with the call shape ``encode.py`` expects."""

    def __init__(self, tokenizer: Any, *, max_length: int = 512) -> None:
        self._tokenizer = tokenizer
        self._max_length = max_length
        pad_id = tokenizer.token_to_id("<pad>")
        pad_token = "<pad>"
        if pad_id is None:
            pad_id = tokenizer.token_to_id("</s>")
            pad_token = "</s>"
        tokenizer.enable_truncation(max_length=max_length)
        if pad_id is not None:
            tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)

    @classmethod
    def from_file(cls, path: str | Path, *, max_length: int = 512) -> FastTokenizer:
        from tokenizers import Tokenizer

        return cls(Tokenizer.from_file(str(path)), max_length=max_length)

    @classmethod
    def from_dir(cls, directory: str | Path, *, max_length: int = 512) -> FastTokenizer:
        return cls.from_file(Path(directory) / "tokenizer.json", max_length=max_length)

    @property
    def unk_token_id(self) -> int | None:
        return self._tokenizer.token_to_id("<unk>")

    def __call__(
        self,
        batch: list[list[str]],
        *,
        is_split_into_words: bool = True,
        padding: bool = True,
        truncation: bool = True,
        max_length: int | None = None,
        **_kwargs: Any,
    ) -> TokenizedBatch:
        if not is_split_into_words:
            raise ValueError("FastTokenizer only supports pre-tokenized word input")
        max_length = max_length or self._max_length
        if max_length != self._max_length:
            self._tokenizer.enable_truncation(max_length=max_length)
            self._max_length = max_length
        encodings = self._tokenizer.encode_batch(batch, is_pretokenized=True)
        return TokenizedBatch(encodings)


def prune_tokenizer(
    source_dir: str | Path,
    out_dir: str | Path,
    original_ids: list[int],
) -> dict:
    """Write a tokenizer containing only the subwords the model embeds.

    Token ids are renumbered to match the pruned embedding table order. The
    ``tokenizers`` engine keeps the original segmentation for tokens that are
    still present; unknown subwords fall back to ``<unk>``.
    """

    source_dir = Path(source_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = json.loads((source_dir / "tokenizer.json").read_text(encoding="utf-8"))
    full_vocab = data["model"]["vocab"]
    data["model"]["vocab"] = [full_vocab[token_id] for token_id in original_ids]
    remap = {old: new for new, old in enumerate(original_ids)}
    if "unk_id" in data["model"]:
        data["model"]["unk_id"] = remap.get(data["model"]["unk_id"], 0)

    added: list[dict] = []
    for item in data.get("added_tokens", []):
        if item["id"] in remap:
            item = dict(item)
            item["id"] = remap[item["id"]]
            added.append(item)
    data["added_tokens"] = added
    for item in data.get("post_processor", {}).get("special_tokens", {}).values():
        item["ids"] = [remap.get(token_id, token_id) for token_id in item["ids"]]

    (out_dir / "tokenizer.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    for name in ("tokenizer_config.json", "special_tokens_map.json"):
        source = source_dir / name
        if source.exists():
            config = json.loads(source.read_text(encoding="utf-8"))
            if "unk_id" in config:
                config["unk_id"] = remap.get(config["unk_id"], 0)
            (out_dir / name).write_text(
                json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    return {
        "vocab_size": len(original_ids),
        "tokenizer_json_bytes": (out_dir / "tokenizer.json").stat().st_size,
    }
