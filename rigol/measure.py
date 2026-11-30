"""App-side waveform measurements (stub, filled in by the measurement engine)."""

from __future__ import annotations


def valid_app_spec(spec: str) -> bool:
    return False


def compute_app_params(cap, specs: list[str]) -> dict[str, float | None]:
    return {}
