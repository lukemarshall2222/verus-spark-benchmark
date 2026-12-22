"""Platform-aware OCI image locks for development confirmation.

A platform manifest digest is the execution identity.  Podman's local config
image ID is retained only as a diagnostic and is never used as a fallback.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_PROFILE = {"ordinary", "development_confirmation"}


class ImageLockError(ValueError):
    """Raised when an image lock or OCI descriptor is incomplete or ambiguous."""


def _digest(value: object, field: str, *, optional: bool = False) -> str | None:
    if optional and (value is None or value == "not-applicable"):
        return None
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ImageLockError(f"{field} must be sha256:<64 lowercase hex digits>")
    return value


@dataclass(frozen=True, slots=True)
class OCIPlatformIdentity:
    execution_profile: str
    tool: str
    image_role: str
    platform: str
    image_reference: str
    platform_manifest_digest: str
    index_digest: str | None
    local_image_id_non_execution: str
    base_platform_manifest_digest: str
    input_closure_hash: str
    observed_versions: Mapping[str, str]
    hardware_manifest_id: str | None = None
    hardware_manifest_content_hash: str | None = None

    def __post_init__(self) -> None:
        if self.execution_profile not in _PROFILE:
            raise ImageLockError(f"unsupported execution profile {self.execution_profile!r}")
        parts = self.platform.split("/")
        if len(parts) not in {2, 3} or parts[0] != "linux" or not all(parts):
            raise ImageLockError(f"unsupported OCI platform {self.platform!r}")
        _digest(self.platform_manifest_digest, "platform_manifest_digest")
        _digest(self.index_digest, "index_digest", optional=True)
        _digest(self.local_image_id_non_execution, "local_image_id_non_execution")
        _digest(self.base_platform_manifest_digest, "base_platform_manifest_digest")
        _digest(self.input_closure_hash, "input_closure_hash")
        expected_suffix = f"@{self.platform_manifest_digest}"
        if not self.image_reference.endswith(expected_suffix):
            raise ImageLockError(
                "image_reference must end with the selected platform manifest digest"
            )
        if self.local_image_id_non_execution == self.platform_manifest_digest:
            raise ImageLockError(
                "local image ID must remain distinct from the platform manifest digest"
            )
        if not self.observed_versions or any(
            not key or not value for key, value in self.observed_versions.items()
        ):
            raise ImageLockError("observed_versions must contain non-empty version facts")
        if self.execution_profile == "ordinary" and self.platform != "linux/arm64":
            raise ImageLockError("ordinary scored locks require native linux/arm64")
        if self.execution_profile == "development_confirmation" and (
            self.hardware_manifest_id is not None or self.hardware_manifest_content_hash is not None
        ):
            raise ImageLockError("development locks cannot claim a scored hardware manifest")

    @property
    def key(self) -> tuple[str, str, str, str]:
        return self.execution_profile, self.tool, self.image_role, self.platform


@dataclass(frozen=True, slots=True)
class ExternalPrerequisite:
    case_id: str
    execution_profile: str
    image_role: str
    tool: str
    platform: str
    closure: str
    prerequisite: str
    required_inputs: tuple[str, ...]
    sources: tuple[str, ...]
    hardware_manifest_id: str | None = None
    hardware_manifest_content_hash: str | None = None
    status: str = "blocked-external-prerequisite"

    def __post_init__(self) -> None:
        if self.status != "blocked-external-prerequisite":
            raise ImageLockError("external prerequisite status must remain blocked")
        if self.execution_profile not in _PROFILE:
            raise ImageLockError("external prerequisite execution profile is invalid")
        if not all(
            (
                self.case_id,
                self.image_role,
                self.tool,
                self.platform,
                self.closure,
                self.prerequisite,
            )
        ):
            raise ImageLockError("external prerequisite fields must be non-empty")
        if not self.required_inputs or any(not item for item in self.required_inputs):
            raise ImageLockError("external prerequisite required_inputs must be non-empty")
        if not self.sources or any(not item for item in self.sources):
            raise ImageLockError("external prerequisite sources must be non-empty")
        if self.execution_profile == "ordinary":
            if self.platform != "linux/arm64":
                raise ImageLockError("ordinary external prerequisites require linux/arm64")
            if not self.hardware_manifest_id:
                raise ImageLockError("ordinary external prerequisites require hardware_manifest_id")
            if not isinstance(self.hardware_manifest_content_hash, str) or not re.fullmatch(
                r"[0-9a-f]{64}", self.hardware_manifest_content_hash
            ):
                raise ImageLockError(
                    "ordinary external prerequisites require hardware_manifest_content_hash"
                )


@dataclass(frozen=True, slots=True)
class ImageLockSet:
    schema_version: int
    locks: tuple[OCIPlatformIdentity, ...]
    external_prerequisites: tuple[ExternalPrerequisite, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != 2:
            raise ImageLockError("image lock schema_version must be 2")
        keys = [lock.key for lock in self.locks]
        if len(keys) != len(set(keys)):
            raise ImageLockError("image lock composite keys must be unique")
        for lock in self.locks:
            if lock.execution_profile != "ordinary":
                continue
            if not lock.hardware_manifest_id:
                raise ImageLockError("ordinary scored locks require hardware_manifest_id")
            if not isinstance(lock.hardware_manifest_content_hash, str) or not re.fullmatch(
                r"[0-9a-f]{64}", lock.hardware_manifest_content_hash
            ):
                raise ImageLockError("ordinary scored locks require hardware_manifest_content_hash")

    def exact(self, profile: str, tool: str, image_role: str, platform: str) -> OCIPlatformIdentity:
        matches = tuple(
            lock for lock in self.locks if lock.key == (profile, tool, image_role, platform)
        )
        if len(matches) != 1:
            raise ImageLockError(
                "no exact image lock for "
                f"profile={profile!r}, tool={tool!r}, role={image_role!r}, platform={platform!r}"
            )
        return matches[0]

    def with_lock(self, candidate: OCIPlatformIdentity) -> ImageLockSet:
        """Return a lock set updated only within the candidate's exact profile/platform key."""
        if candidate.execution_profile == "development_confirmation":
            for current in self.locks:
                if (
                    current.execution_profile == "ordinary"
                    and current.key[1:3] == candidate.key[1:3]
                ):
                    # The ordinary entry is deliberately retained below.  This guard documents
                    # that a development update can never alias its key.
                    assert current.key != candidate.key
        retained = tuple(lock for lock in self.locks if lock.key != candidate.key)
        retained_prerequisites = tuple(
            prerequisite
            for prerequisite in self.external_prerequisites
            if (
                prerequisite.execution_profile,
                prerequisite.tool,
                prerequisite.image_role,
                prerequisite.platform,
            )
            != candidate.key
        )
        return ImageLockSet(self.schema_version, (*retained, candidate), retained_prerequisites)


def load_image_locks(data: bytes) -> ImageLockSet:
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ImageLockError(f"invalid image-lock TOML: {error}") from error
    if raw.get("schema_version") != 2:
        raise ImageLockError("image lock schema_version must be 2")
    locks: list[OCIPlatformIdentity] = []
    for index, value in enumerate(raw.get("locks", [])):
        if not isinstance(value, Mapping):
            raise ImageLockError(f"locks[{index}] must be a table")
        versions = value.get("observed_versions")
        if not isinstance(versions, Mapping):
            raise ImageLockError(f"locks[{index}].observed_versions must be a table")
        locks.append(
            OCIPlatformIdentity(
                execution_profile=str(value.get("execution_profile", "")),
                tool=str(value.get("tool", "")),
                image_role=str(value.get("image_role", "")),
                platform=str(value.get("platform", "")),
                image_reference=str(value.get("image_reference", "")),
                platform_manifest_digest=str(value.get("platform_manifest_digest", "")),
                index_digest=(
                    None
                    if value.get("index_digest") == "not-applicable"
                    else str(value.get("index_digest", ""))
                ),
                local_image_id_non_execution=str(value.get("local_image_id_non_execution", "")),
                base_platform_manifest_digest=str(value.get("base_platform_manifest_digest", "")),
                input_closure_hash=str(value.get("input_closure_hash", "")),
                observed_versions={str(key): str(item) for key, item in versions.items()},
                hardware_manifest_id=(
                    str(value["hardware_manifest_id"]) if "hardware_manifest_id" in value else None
                ),
                hardware_manifest_content_hash=(
                    str(value["hardware_manifest_content_hash"])
                    if "hardware_manifest_content_hash" in value
                    else None
                ),
            )
        )
    prerequisites: list[ExternalPrerequisite] = []
    for index, value in enumerate(raw.get("external_prerequisites", [])):
        if not isinstance(value, Mapping):
            raise ImageLockError(f"external_prerequisites[{index}] must be a table")
        prerequisites.append(
            ExternalPrerequisite(
                case_id=str(value.get("case_id", "")),
                execution_profile=str(value.get("execution_profile", "")),
                image_role=str(value.get("image_role", "")),
                tool=str(value.get("tool", "")),
                platform=str(value.get("platform", "")),
                closure=str(value.get("closure", "")),
                prerequisite=str(value.get("prerequisite", "")),
                required_inputs=tuple(str(item) for item in value.get("required_inputs", ())),
                sources=tuple(str(item) for item in value.get("sources", ())),
                hardware_manifest_id=(
                    str(value["hardware_manifest_id"]) if "hardware_manifest_id" in value else None
                ),
                hardware_manifest_content_hash=(
                    str(value["hardware_manifest_content_hash"])
                    if "hardware_manifest_content_hash" in value
                    else None
                ),
                status=str(value.get("status", "")),
            )
        )
    return ImageLockSet(2, tuple(locks), tuple(prerequisites))


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def render_image_locks(lock_set: ImageLockSet) -> str:
    lines = ["schema_version = 2", ""]
    for lock in sorted(lock_set.locks, key=lambda item: item.key):
        lines.extend(
            [
                "[[locks]]",
                f"execution_profile = {_quote(lock.execution_profile)}",
                f"tool = {_quote(lock.tool)}",
                f"image_role = {_quote(lock.image_role)}",
                f"platform = {_quote(lock.platform)}",
                f"image_reference = {_quote(lock.image_reference)}",
                f"platform_manifest_digest = {_quote(lock.platform_manifest_digest)}",
                f"index_digest = {_quote(lock.index_digest or 'not-applicable')}",
                f"local_image_id_non_execution = {_quote(lock.local_image_id_non_execution)}",
                f"base_platform_manifest_digest = {_quote(lock.base_platform_manifest_digest)}",
                f"input_closure_hash = {_quote(lock.input_closure_hash)}",
                *(
                    (
                        f"hardware_manifest_id = {_quote(lock.hardware_manifest_id)}",
                        "hardware_manifest_content_hash = "
                        f"{_quote(lock.hardware_manifest_content_hash or '')}",
                    )
                    if lock.hardware_manifest_id is not None
                    else ()
                ),
                "[locks.observed_versions]",
                *(
                    f"{_quote(key)} = {_quote(value)}"
                    for key, value in sorted(lock.observed_versions.items())
                ),
                "",
            ]
        )
    for item in sorted(lock_set.external_prerequisites, key=lambda value: value.case_id):
        lines.extend(
            [
                "[[external_prerequisites]]",
                f"case_id = {_quote(item.case_id)}",
                f"execution_profile = {_quote(item.execution_profile)}",
                f"image_role = {_quote(item.image_role)}",
                f"tool = {_quote(item.tool)}",
                f"platform = {_quote(item.platform)}",
                f"closure = {_quote(item.closure)}",
                f"prerequisite = {_quote(item.prerequisite)}",
                "required_inputs = ["
                + ", ".join(_quote(value) for value in item.required_inputs)
                + "]",
                "sources = [" + ", ".join(_quote(value) for value in item.sources) + "]",
                *(
                    (
                        f"hardware_manifest_id = {_quote(item.hardware_manifest_id)}",
                        "hardware_manifest_content_hash = "
                        f"{_quote(item.hardware_manifest_content_hash or '')}",
                    )
                    if item.hardware_manifest_id is not None
                    else ()
                ),
                f"status = {_quote(item.status)}",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def lock_file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def select_platform_manifest(raw_descriptor: bytes, platform: str) -> tuple[str, str | None]:
    """Select one platform manifest from a raw OCI manifest or index descriptor."""
    try:
        value = json.loads(raw_descriptor)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ImageLockError("malformed raw OCI descriptor") from error
    if not isinstance(value, Mapping):
        raise ImageLockError("raw OCI descriptor must be an object")
    media_type = value.get("mediaType")
    if "manifests" not in value:
        if not isinstance(media_type, str) or "manifest" not in media_type or "index" in media_type:
            raise ImageLockError("descriptor is neither an OCI manifest nor index")
        return "sha256:" + hashlib.sha256(raw_descriptor).hexdigest(), None
    manifests = value.get("manifests")
    if not isinstance(manifests, Sequence) or isinstance(manifests, (str, bytes)):
        raise ImageLockError("OCI index manifests must be an array")
    os_name, architecture, *variant = platform.split("/")
    matches: list[str] = []
    for descriptor in manifests:
        if not isinstance(descriptor, Mapping):
            continue
        item_platform = descriptor.get("platform")
        if not isinstance(item_platform, Mapping):
            continue
        if (
            item_platform.get("os") == os_name
            and item_platform.get("architecture") == architecture
            and (not variant or item_platform.get("variant") == variant[0])
        ):
            digest = descriptor.get("digest")
            matches.append(str(digest))
    if len(matches) != 1 or not _DIGEST.fullmatch(matches[0]):
        raise ImageLockError(f"OCI index has {len(matches)} matching manifests for {platform}")
    return matches[0], "sha256:" + hashlib.sha256(raw_descriptor).hexdigest()
