"""Scored native Linux ARM64 image-lock selection."""

from __future__ import annotations

from harness.development.platforms import ImageLockError, ImageLockSet, OCIPlatformIdentity

SCORED_PROFILE = "ordinary"
SCORED_PLATFORM = "linux/arm64"


def select_scored_image_lock(
    locks: ImageLockSet,
    tool: str,
    image_role: str,
    *,
    platform: str = SCORED_PLATFORM,
) -> OCIPlatformIdentity:
    """Select only an independently keyed ordinary native ARM64 lock."""

    if platform != SCORED_PLATFORM:
        raise ImageLockError("scored execution requires native linux/arm64")
    lock = locks.exact(SCORED_PROFILE, tool, image_role, platform)
    if lock.execution_profile != SCORED_PROFILE or lock.platform != SCORED_PLATFORM:
        raise ImageLockError("scored lock profile/platform is contradictory")
    if lock.local_image_id_non_execution == lock.platform_manifest_digest:
        raise ImageLockError("local image ID cannot identify scored execution")
    return lock
