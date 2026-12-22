"""Signed authentication tokens and least-privilege record capabilities."""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from harness.canonical import decode, encode
from harness.store.errors import AuthenticationError


class Role(StrEnum):
    DATA_STEWARD = "data_steward"
    RESEARCHER = "researcher"
    ADMIN = "admin"


@dataclass(frozen=True, slots=True)
class AuthContext:
    """The authenticated identity and service capabilities of one principal."""

    name: str
    allowed_record_types: frozenset[str]
    roles: frozenset[Role] = frozenset()
    tls_peer_fingerprint: str | None = None

    def can_append(self, record_type: str) -> bool:
        return (
            Role.ADMIN in self.roles
            or "*" in self.allowed_record_types
            or (record_type in self.allowed_record_types)
        )

    def has_role(self, role: Role) -> bool:
        return Role.ADMIN in self.roles or role in self.roles


_CAPABILITIES: Final[dict[str, frozenset[str]]] = {
    "participant_environment": frozenset(
        {"invocation_record", "commit_receipt", "task_start_event", "work_period_end"}
    ),
    "runner": frozenset({"run_record", "invocation_record", "refusal_entry", "commit_receipt"}),
    "scheduler": frozenset({"job_event", "refusal_entry"}),
    "protocol_gate": frozenset({"gate_decision", "reference_solution_version"}),
    "metric_collector": frozenset(
        {
            "derived_metric_record",
            "stability_derived_record",
            "repair_metric_record",
            "effort_proxy_record",
        }
    ),
    "artifact_archive": frozenset({"artifact_entry"}),
    "researcher": frozenset(
        {
            "enrollment_record",
            "expressibility_judgment",
            "equivalence_sign_off",
            "participant_record",
            "protocol_deviation",
            "supersession_record",
            "re_evaluation_record",
            "comparison_record",
            "mutation_not_run_record",
            "approved_configuration_log_entry",
        }
    ),
}


def default_principal(
    kind: str,
    name: str | None = None,
    *,
    roles: frozenset[Role] = frozenset(),
    tls_peer_fingerprint: str | None = None,
) -> AuthContext:
    """Build a principal from the design's capability table."""

    if kind == "admin":
        return AuthContext(name or kind, frozenset({"*"}), frozenset({Role.ADMIN}))
    try:
        capabilities = _CAPABILITIES[kind]
    except KeyError as error:
        raise ValueError(f"unknown principal kind: {kind}") from error
    default_roles = frozenset({Role.RESEARCHER}) if kind == "researcher" else frozenset()
    return AuthContext(
        name or kind,
        capabilities,
        roles | default_roles,
        tls_peer_fingerprint,
    )


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class TokenSigner:
    """Issue and verify compact Ed25519-signed principal tokens."""

    def __init__(
        self,
        private_key: Ed25519PrivateKey | None = None,
        *,
        public_key: Ed25519PublicKey | None = None,
    ) -> None:
        if private_key is None and public_key is None:
            private_key = Ed25519PrivateKey.generate()
        self._private_key = private_key
        self._public_key = public_key or private_key.public_key()  # type: ignore[union-attr]

    @property
    def public_key(self) -> Ed25519PublicKey:
        return self._public_key

    def issue(self, auth: AuthContext, *, expires_at: int) -> str:
        if self._private_key is None:
            raise AuthenticationError("this token signer has no private key")
        payload = encode(
            {
                "name": auth.name,
                "allowed_record_types": sorted(auth.allowed_record_types),
                "roles": sorted(role.value for role in auth.roles),
                "expires_at": expires_at,
                "tls_peer_fingerprint": auth.tls_peer_fingerprint,
            }
        )
        return f"{_b64encode(payload)}.{_b64encode(self._private_key.sign(payload))}"

    def verify(
        self,
        token: str,
        *,
        tls_peer_fingerprint: str | None = None,
        now: int | None = None,
    ) -> AuthContext:
        try:
            encoded_payload, encoded_signature = token.split(".", 1)
            payload = _b64decode(encoded_payload)
            signature = _b64decode(encoded_signature)
            self._public_key.verify(signature, payload)
            value = decode(payload)
            if not isinstance(value, dict):
                raise ValueError("token payload is not an object")
            name = value["name"]
            allowed = value["allowed_record_types"]
            roles = value["roles"]
            expires_at = value["expires_at"]
            bound_peer = value["tls_peer_fingerprint"]
            if not isinstance(name, str) or not isinstance(expires_at, int):
                raise ValueError("invalid token scalar")
            if not isinstance(allowed, list) or not all(isinstance(item, str) for item in allowed):
                raise ValueError("invalid token capabilities")
            if not isinstance(roles, list) or not all(isinstance(item, str) for item in roles):
                raise ValueError("invalid token roles")
            if bound_peer is not None and not isinstance(bound_peer, str):
                raise ValueError("invalid TLS binding")
        except (ValueError, KeyError, InvalidSignature) as error:
            raise AuthenticationError("invalid signed token") from error

        current_time = int(time.time()) if now is None else now
        if expires_at < current_time:
            raise AuthenticationError("signed token has expired")
        if bound_peer is not None and bound_peer != tls_peer_fingerprint:
            raise AuthenticationError("signed token does not match the mutual-TLS peer")
        allowed_strings = cast(list[str], allowed)
        role_strings = cast(list[str], roles)
        try:
            parsed_roles = frozenset(Role(item) for item in role_strings)
        except ValueError as error:
            raise AuthenticationError("signed token contains an unknown role") from error
        return AuthContext(name, frozenset(allowed_strings), parsed_roles, bound_peer)
