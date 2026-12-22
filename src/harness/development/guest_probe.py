"""Strict Linux guest probe facade.

The provider's `podman info` call is serviced by the Linux Podman guest.  This
module deliberately never reads controller `/proc` or `/sys`.
"""

from __future__ import annotations

from harness.development.provider import DevelopmentWorkerProvider, WorkerInspection


def probe_guest(provider: DevelopmentWorkerProvider) -> WorkerInspection:
    observation = provider.inspect()
    if not observation.guest_os or not observation.guest_kernel:
        raise RuntimeError("Linux guest did not report operating-system and kernel facts")
    if not observation.supported_oci_platforms:
        raise RuntimeError("Linux guest did not report any supported OCI platform")
    return observation
