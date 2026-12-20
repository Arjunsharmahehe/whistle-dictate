"""JSONL record schema shared by data, baselines, models and evaluation."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from .atoms import Atom

KEEP = 0
DELETE = 1
VALID_LABELS = {KEEP, DELETE}
SUPPORTED_TYPES = {"F", "R", "FS", "C"}


class RecordError(ValueError):
    """Raised when a record is malformed or internally inconsistent."""


@dataclass
class Record:
    id: str
    lang: str
    source: str
    atoms: list[Atom]
    labels: list[int]
    type: str | None = None
    domain: str | None = None
    split: str | None = None
    source_dataset: str | None = None
    suite: str | None = None
    leading: str = ""
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not self.id:
            raise RecordError("record id must not be empty")
        if not self.lang:
            raise RecordError(f"{self.id}: lang must not be empty")
        if len(self.atoms) != len(self.labels):
            raise RecordError(f"{self.id}: {len(self.atoms)} atoms but {len(self.labels)} labels")
        for atom, label in zip(self.atoms, self.labels, strict=True):
            if label not in VALID_LABELS:
                raise RecordError(f"{self.id}: invalid label {label!r}")
            if atom.start < 0 or atom.end < atom.start:
                raise RecordError(f"{self.id}: bad offsets for atom {atom.text!r}")
            if atom.end > len(self.source):
                raise RecordError(f"{self.id}: atom {atom.text!r} runs past source")
            if self.source[atom.start : atom.end] != atom.text:
                raise RecordError(
                    f"{self.id}: atom {atom.text!r} does not match source slice "
                    f"{self.source[atom.start : atom.end]!r}"
                )
        if self.type is not None and self.type not in SUPPORTED_TYPES:
            raise RecordError(f"{self.id}: unsupported type {self.type!r}")

    def with_split(self, split: str) -> Record:
        return replace(self, split=split)

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "lang": self.lang,
            "source": self.source,
            "atoms": [atom.to_dict() for atom in self.atoms],
            "labels": list(self.labels),
        }
        if self.type is not None:
            data["type"] = self.type
        if self.domain is not None:
            data["domain"] = self.domain
        if self.split is not None:
            data["split"] = self.split
        if self.source_dataset is not None:
            data["source_dataset"] = self.source_dataset
        if self.suite is not None:
            data["suite"] = self.suite
        if self.leading:
            data["leading"] = self.leading
        if self.meta:
            data["meta"] = self.meta
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Record:
        try:
            atoms = [Atom.from_dict(item) for item in data["atoms"]]
            return cls(
                id=str(data["id"]),
                lang=str(data["lang"]),
                source=str(data["source"]),
                atoms=atoms,
                labels=[int(label) for label in data["labels"]],
                type=str(data["type"]) if data.get("type") is not None else None,
                domain=str(data["domain"]) if data.get("domain") is not None else None,
                split=str(data["split"]) if data.get("split") is not None else None,
                source_dataset=(
                    str(data["source_dataset"]) if data.get("source_dataset") is not None else None
                ),
                suite=str(data["suite"]) if data.get("suite") is not None else None,
                leading=str(data.get("leading", "")),
                meta=dict(data.get("meta", {})),
            )
        except KeyError as exc:
            raise RecordError(f"record is missing required field {exc}") from exc

    def word_atoms(self) -> list[Atom]:
        return [atom for atom in self.atoms if atom.is_word]


def read_jsonl(path: str | Path) -> list[Record]:
    records: list[Record] = []
    seen: set[str] = set()
    with Path(path).open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = Record.from_dict(json.loads(line))
            except (json.JSONDecodeError, RecordError) as exc:
                raise RecordError(f"{path}:{line_number}: {exc}") from exc
            if record.id in seen:
                raise RecordError(f"{path}:{line_number}: duplicate id {record.id!r}")
            seen.add(record.id)
            records.append(record)
    if not records:
        raise RecordError(f"{path}: no records found")
    return records


def iter_jsonl(path: str | Path) -> Iterator[Record]:
    with Path(path).open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield Record.from_dict(json.loads(line))
            except (json.JSONDecodeError, RecordError) as exc:
                raise RecordError(f"{path}:{line_number}: {exc}") from exc


def write_jsonl(path: str | Path, records: Iterable[Record]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record.to_dict(), ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")


def write_json(path: str | Path, payload: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
