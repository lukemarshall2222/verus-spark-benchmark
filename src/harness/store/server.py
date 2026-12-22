"""Authenticated service boundary for Results Store clients."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from harness.canonical import CanonicalValue
from harness.store.auth import TokenSigner
from harness.store.queue import JobQueue
from harness.store.service import RecordView, ResultsStoreService, Subscription


@dataclass(frozen=True, slots=True)
class RequestCredentials:
    token: str
    tls_peer_fingerprint: str | None = None


class StoreServer:
    """Authenticate every call before dispatching to the single-writer service.

    A deployment terminates mutual TLS in front of this object and passes the
    verified peer-certificate fingerprint in ``RequestCredentials``. Tokens may
    be bound to that fingerprint.
    """

    def __init__(self, service: ResultsStoreService, token_signer: TokenSigner) -> None:
        self.service = service
        self.token_signer = token_signer
        self.jobs = JobQueue(service)

    def _auth(self, credentials: RequestCredentials):  # type: ignore[no-untyped-def]
        return self.token_signer.verify(
            credentials.token,
            tls_peer_fingerprint=credentials.tls_peer_fingerprint,
        )

    def append(self, credentials: RequestCredentials, record: Mapping[str, object]) -> str:
        return self.service.append(self._auth(credentials), record)

    def get(self, credentials: RequestCredentials, record_id: str) -> RecordView:
        self._auth(credentials)
        return self.service.get(record_id)

    def query(
        self,
        credentials: RequestCredentials,
        *,
        record_type: str | None = None,
        references: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]:
        self._auth(credentials)
        return self.service.query(record_type=record_type, references=references)

    def artifact_entries(
        self,
        credentials: RequestCredentials,
        *,
        run_record_id: str | None = None,
    ) -> tuple[Mapping[str, CanonicalValue], ...]:
        self._auth(credentials)
        return self.service.artifact_entries(run_record_id=run_record_id)

    def append_artifact_entry(
        self,
        credentials: RequestCredentials,
        entry: Mapping[str, object],
    ) -> str:
        return self.service.append_artifact_entry(self._auth(credentials), entry)

    def correct(
        self,
        credentials: RequestCredentials,
        target_id: str | None,
        content: Mapping[str, object] | None,
        reason: str | None,
    ) -> str:
        return self.service.correct(self._auth(credentials), target_id, content, reason)

    def modify(
        self,
        credentials: RequestCredentials,
        record_id: str,
        content: Mapping[str, object],
    ) -> None:
        self.service.modify(self._auth(credentials), record_id, content)

    def delete(self, credentials: RequestCredentials, record_id: str) -> None:
        self.service.delete(self._auth(credentials), record_id)

    def subscribe(self, credentials: RequestCredentials) -> Subscription:
        self._auth(credentials)
        return self.service.subscribe()
