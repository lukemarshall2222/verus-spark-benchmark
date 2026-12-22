"""Shared pytest and Hypothesis configuration."""

from __future__ import annotations

import os

import pytest
from hypothesis import HealthCheck, settings

settings.register_profile("default", max_examples=100, deadline=None)
settings.register_profile(
    "ci",
    max_examples=500,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "default"))

_RESOURCE_MARKERS = {
    "container": "HARNESS_TEST_CONTAINER",
    "hardware_class": "HARNESS_TEST_HARDWARE_CLASS",
    "libadalang": "HARNESS_TEST_LIBADALANG",
    "verus_helper": "HARNESS_TEST_VERUS_HELPER",
    "r_image": "HARNESS_TEST_R_IMAGE",
}


def pytest_configure(config: pytest.Config) -> None:
    for marker, variable in _RESOURCE_MARKERS.items():
        config.addinivalue_line(
            "markers", f"{marker}: requires {variable}=1 to enable the external resource"
        )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        for marker, variable in _RESOURCE_MARKERS.items():
            if marker in item.keywords and os.getenv(variable) != "1":
                item.add_marker(pytest.mark.skip(reason=f"set {variable}=1 to run"))
