"""Results Store client using the authenticated server boundary."""

from __future__ import annotations

from collections.abc import Mapping

from harness.canonical import CanonicalValue
from harness.store.server import RequestCredentials, StoreServer
from harness.store.service import RecordView, Subscription


class StoreClient:
    def __init__(
        self,
        server: StoreServer,
        token: str,
        *,
        tls_peer_fingerprint: str | None = None,
    ) -> None:
        self._server = server
        self._credentials = RequestCredentials(token, tls_peer_fingerprint)

    def append(self, record: Mapping[str, object]) -> str:
        return self._server.append(self._credentials, record)

    def get(self, record_id: str) -> RecordView:
        return self._server.get(self._credentials, record_id)

    def query(
        self,
        *,
        record_type: str | None = None,
        references: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]:
        return self._server.query(
            self._credentials,
            record_type=record_type,
            references=references,
        )

    def artifact_entries(
        self,
        *,
        run_record_id: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]:
        return self._server.artifact_entries(
            self._credentials,
            run_record_id=run_record_id,
        )

    def append_artifact_entry(self, entry: Mapping[str, object]) -> str:
        return self._server.append_artifact_entry(self._credentials, entry)

    def correct(
        self,
        target_id: str | None,
        content: Mapping[str, object] | None,
        reason: str | None,
    ) -> str:
        return self._server.correct(self._credentials, target_id, content, reason)

    def modify(self, record_id: str, content: Mapping[str, object]) -> None:
        self._server.modify(self._credentials, record_id, content)

    def delete(self, record_id: str) -> None:
        self._server.delete(self._credentials, record_id)

    def subscribe(self) -> Subscription:
        return self._server.subscribe(self._credentials)
