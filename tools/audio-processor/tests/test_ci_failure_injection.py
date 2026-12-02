"""Temporary CI failure injection test."""

import pytest


def test_ci_failure_injection() -> None:
    pytest.fail("Intentional CI failure injection")
