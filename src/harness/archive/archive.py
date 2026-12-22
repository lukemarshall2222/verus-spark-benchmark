"""Content-addressed Raw Artifact archive."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from harness.archive.blobstore import BlobIntegrityError, BlobStore
from harness.canonical import CanonicalValue
from harness.config.model import Config
from harness.ids import uuid7

_SMTLIB_KINDS = frozenset(
    {
        "smt_lib",
        "smtlib",
        "smt_query",
        "smt_queries",
        "saved_queries",
        "mutated_smt_queries",
    }
)


class ArtifactMetadataStore(Protocol):
    """The Results Store operations used by the archive."""

    def append_artifact_entry(self, entry: Mapping[str, object]) -> str: ...

    def artifact_entries(
        self,
        *,
        run_record_id: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]: ...

    def query(
        self,
        *,
        record_type: str | None = None,
        references: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]: ...


@dataclass(frozen=True, slots=True)
class ArtifactEntry:
    artifact_entry_id: str
    run_record_id: str
    kind: str
    content_hash: str

    def to_mapping(self) -> dict[str, object]:
        return {
            "artifact_entry_id": self.artifact_entry_id,
            "run_record_id": self.run_record_id,
            "kind": self.kind,
            "content_hash": self.content_hash,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, CanonicalValue]) -> ArtifactEntry:
        fields = ("artifact_entry_id", "run_record_id", "kind", "content_hash")
        parsed: list[str] = []
        for field_name in fields:
            field = value.get(field_name)
            if not isinstance(field, str) or not field:
                raise TypeError(f"artifact metadata field {field_name!r} is invalid")
            parsed.append(field)
        return cls(*parsed)


@dataclass(frozen=True, slots=True)
class RetrievedArtifact:
    entry: ArtifactEntry
    content: bytes

    @property
    def artifact_entry_id(self) -> str:
        return self.entry.artifact_entry_id

    @property
    def run_record_id(self) -> str:
        return self.entry.run_record_id

    @property
    def kind(self) -> str:
        return self.entry.kind

    @property
    def content_hash(self) -> str:
        return self.entry.content_hash


class IntegrityError(RuntimeError):
    """An artifact blob is missing, corrupt, or has a mismatched hash."""

    def __init__(self, entry: ArtifactEntry, detail: str) -> None:
        self.entry = entry
        self.detail = detail
        super().__init__(
            f"artifact {entry.artifact_entry_id} for Run_Record {entry.run_record_id}: {detail}"
        )


ExpectedKinds = Mapping[str, Mapping[str, Sequence[str]]]
StoredKind = str | ArtifactEntry | RetrievedArtifact


class ArtifactArchive:
    """Archive immutable artifact content and append metadata through the store service."""

    def __init__(
        self,
        root: str | Path,
        metadata_store: ArtifactMetadataStore,
        *,
        expected_kinds: ExpectedKinds | None = None,
        smtlib_kinds: Iterable[str] = _SMTLIB_KINDS,
    ) -> None:
        self.blobs = BlobStore(root)
        self._metadata_store = metadata_store
        self._expected_kinds = expected_kinds or {}
        self._smtlib_kinds = frozenset(kind.casefold() for kind in smtlib_kinds)

    @classmethod
    def from_config(
        cls,
        root: str | Path,
        metadata_store: ArtifactMetadataStore,
        config: Config,
    ) -> ArtifactArchive:
        raw_artifacts = config.raw.get("raw_artifacts", {})
        expected: object = {}
        if isinstance(raw_artifacts, Mapping):
            expected = raw_artifacts.get("expected", {})
        if not isinstance(expected, Mapping):
            raise TypeError("raw_artifacts.expected must be a mapping")
        return cls(root, metadata_store, expected_kinds=cast(ExpectedKinds, expected))

    def _compresses(self, kind: str) -> bool:
        return kind.casefold() in self._smtlib_kinds

    def store(self, run_id: str, kind: str, data: bytes) -> ArtifactEntry:
        if not run_id:
            raise ValueError("run_id must be a non-empty string")
        if not kind:
            raise ValueError("kind must be a non-empty string")
        if not isinstance(data, bytes):
            raise TypeError("artifact data must be bytes")
        content_hash, _ = self.blobs.store(data, compress=self._compresses(kind))
        entry = ArtifactEntry(str(uuid7()), run_id, kind, content_hash)
        self._metadata_store.append_artifact_entry(entry.to_mapping())
        return entry

    def entries(self, run_id: str) -> tuple[ArtifactEntry, ...]:
        values = self._metadata_store.artifact_entries(run_record_id=run_id)
        return tuple(ArtifactEntry.from_mapping(value) for value in values)

    def all_entries(self) -> tuple[ArtifactEntry, ...]:
        values = self._metadata_store.artifact_entries()
        return tuple(ArtifactEntry.from_mapping(value) for value in values)

    def verify(self, entry: ArtifactEntry) -> None:
        try:
            self.blobs.read(entry.content_hash)
        except BlobIntegrityError as error:
            raise IntegrityError(entry, str(error)) from error

    def retrieve(self, entry: ArtifactEntry) -> RetrievedArtifact:
        try:
            content = self.blobs.read(entry.content_hash)
        except BlobIntegrityError as error:
            raise IntegrityError(entry, str(error)) from error
        return RetrievedArtifact(entry, content)

    def fetch(self, run_id: str) -> tuple[RetrievedArtifact, ...]:
        return tuple(self.retrieve(entry) for entry in self.entries(run_id))

    def missing_expected_kinds(
        self,
        tool: str,
        run_kind: str,
        stored: Iterable[StoredKind],
    ) -> tuple[str, ...]:
        tool_config = self._expected_kinds.get(tool.casefold(), {})
        expected = tool_config.get(run_kind, ())
        present: set[str] = set()
        for value in stored:
            if isinstance(value, str):
                present.add(value)
            else:
                present.add(value.kind)
        return tuple(kind for kind in expected if kind not in present)

    def signed_chain_head_checkpoints(self) -> tuple[Mapping[str, CanonicalValue], ...]:
        return self._metadata_store.query(record_type="signed_chain_head")

    def build_package(self, out_dir: str | Path) -> Path:
        from harness.archive.package import build_package

        return build_package(out_dir, self)
