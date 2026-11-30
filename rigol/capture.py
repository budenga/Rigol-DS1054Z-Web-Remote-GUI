"""Plain data container for one screen (NORM, 1200-point) capture.

No asyncio and no numpy here so that both the acquisition manager and the
analysis engine can import it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .waveform import WaveformPreamble


@dataclass
class ScreenCapture:
    id: int
    ts: float                     # unix time
    mode: str                     # single | repeat | free
    coherent: bool                # all channels from the same acquisition
    channels: list[int]
    data: dict[int, tuple[bytes, WaveformPreamble]]
    srate: float = 0.0
    mdep: str = ""
    tdiv: float = 0.0
    toff: float = 0.0
    # Scope-measured values (``ITEM,SRC[,SRC2]`` -> value). They are read *after* the capture
    # was broadcast (the image comes first), so this dict fills up later; ``params_pending``
    # says that a ``capture_params`` message will follow.
    scope_params: dict[str, float | None] = field(default_factory=dict)
    # Values computed by the app from ``data`` (rigol/measure.py); available immediately.
    app_params: dict[str, float | None] = field(default_factory=dict)
    params_pending: bool = False
    params_total: int = 0
    # samples the ADC clipped (raw 0 / 255) per channel: the app measurements ignore them
    clipped: dict[int, int] = field(default_factory=dict)
    # V/div, probe and coupling of each channel at the time of the capture (the Save Canvas header)
    settings: dict[int, dict] = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "ts": self.ts,
            "mode": self.mode,
            "coherent": self.coherent,
            "channels": list(self.channels),
            "srate": self.srate,
            "mdep": self.mdep,
            "tdiv": self.tdiv,
            "toff": self.toff,
            "scope_params": dict(self.scope_params),
            "app_params": dict(self.app_params),
            "params_pending": self.params_pending,
            "params_total": self.params_total,
            "clipped": {str(ch): n for ch, n in self.clipped.items()},
            "settings": {str(ch): dict(d) for ch, d in self.settings.items()},
        }
