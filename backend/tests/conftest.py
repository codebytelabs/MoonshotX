"""Pytest fixtures ensuring tests stay isolated from production .env Pulse v2.3 flags."""
from __future__ import annotations

import pytest

_PULSE_V23_ENV_KEYS = (
    "PULSE_PROFILE",
    "PULSE_ORB_BARS",
    "PULSE_ORB_ONLY",
    "PULSE_EXIT_MODE",
    "PULSE_OPEN_DRIVE_ONLY",
    "PULSE_RVOL_RS_GATE",
)


@pytest.fixture(autouse=True)
def _isolate_pulse_v23_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear production .env v2.3 toggles before each test unless the test sets them."""
    for key in _PULSE_V23_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
