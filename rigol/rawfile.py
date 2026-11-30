"""Multi-channel captures for the RAW viewer and the command-line analyser (numpy only).

A ``MultiCapture`` holds *every* channel of a file saved by the app (Scope -> Save RAW, Power
analysis -> Save .npz, the CLI ``raw-data``), as RAW bytes plus their preambles (bit-exact) or
as float volts (older ``v``/``i`` files, the app's CSV export). Volts are computed lazily per
channel (float32, NaN where the ADC clipped) and can be released again, so a 4 channel x
24 M point file only keeps the visible channels in memory.

The same numbers feed the browser view and ``tools/raw_analyzer.py``.
"""

from __future__ import annotations

import io
import json
import math
from dataclasses import dataclass, field
from typing import Iterator

import numpy as np

from . import analysis as an
from . import measure as mz
from .waveform import WaveformPreamble

MAX_MEASURE_SAMPLES = 4_000_000       # gated app measurements copy the window into float64


class RawFileError(an.AnalysisError):
    pass


@dataclass
class Channel:
    raw: np.ndarray | None = None                  # uint8 (RAW bytes) ...
    pre: WaveformPreamble | None = None            # ... and their preamble
    floats: np.ndarray | None = None               # float32 volts when no raw bytes are known


@dataclass
class MultiCapture:
    channels: dict[int, Channel]
    n: int
    dt: float
    t0: float
    source: str = "npz"                            # "raw" | "npz" | "csv"
    name: str = ""
    ts: float = 0.0
    v_ch: int | None = None             # the V / I pair, only when it was chosen (see load()); None = no pair
    i_ch: int | None = None
    meta: dict = field(default_factory=dict)
    scope_params: dict = field(default_factory=dict)   # scope measurements saved with the capture
    _volts: dict = field(default_factory=dict, repr=False)

    @property
    def t_start(self) -> float:
        return self.t0

    @property
    def t_end(self) -> float:
        return self.t0 + (self.n - 1) * self.dt

    @property
    def ch_list(self) -> list[int]:
        return sorted(self.channels)

    def volts(self, ch: int) -> np.ndarray:
        """float32 volts of ``ch`` (NaN where clipped); computed once and cached."""
        if ch not in self.channels:
            raise RawFileError(f"CH{ch} is not in this file (channels {self.ch_list})")
        arr = self._volts.get(ch)
        if arr is None:
            c = self.channels[ch]
            if c.raw is not None and c.pre is not None:
                arr, _n = an.raw_to_float(c.raw[:self.n], c.pre)
            else:
                arr = np.asarray(c.floats[:self.n], dtype=np.float32)
            self._volts[ch] = arr
        return arr

    def release(self, keep=()) -> None:
        """Forget the cached volts of every channel not in ``keep`` (they are recomputed on demand)."""
        for ch in [c for c in self._volts if c not in keep]:
            del self._volts[ch]

    def clipped(self, ch: int) -> int:
        return int(np.count_nonzero(np.isnan(self.volts(ch))))

    def summary(self) -> dict:
        return {
            "name": self.name, "ts": self.ts, "source": self.source, "n": self.n, "dt": self.dt,
            "t_start": self.t_start, "t_end": self.t_end, "channels": self.ch_list,
            "v_ch": self.v_ch, "i_ch": self.i_ch, "meta": dict(self.meta),
        }


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _valid_pair(chs: list[int], v_ch, i_ch) -> tuple[int | None, int | None]:
    """The saved V / I pair if both channels exist and differ, else (None, None): a file with several
    channels is not a power measurement just because it has two of them."""
    ok = (type(v_ch) is int and type(i_ch) is int and v_ch != i_ch and v_ch in chs and i_ch in chs)
    return (v_ch, i_ch) if ok else (None, None)


def load(data: bytes | str, name: str = "") -> MultiCapture:
    """Open an app ``.npz`` (any version of the layout) or the app's 1200-point CSV export."""
    lower = name.lower()
    if lower.endswith(".csv"):
        if isinstance(data, bytes):
            try:
                data = data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise RawFileError(f"CSV is not valid UTF-8 text: {exc}") from exc
        return _from_csv(data, name)
    if lower.endswith(".npz"):
        return _from_npz(io.BytesIO(data) if isinstance(data, bytes) else data, name)
    raise RawFileError("Unsupported file type; use .npz or .csv")


def _num(x, what: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise RawFileError(f"{what} must be a finite number")
    return float(x)


def _preamble(d, ch: int) -> WaveformPreamble:
    if not isinstance(d, dict):
        raise RawFileError(f"The preamble of CH{ch} is not an object")
    try:
        p = WaveformPreamble(**d)
    except TypeError as exc:
        raise RawFileError(f"Malformed preamble for CH{ch}: {exc}") from exc
    for name in ("xinc", "xorig", "yinc", "yorig"):
        _num(getattr(p, name), f"{name} of CH{ch}")
    for name in ("fmt", "typ", "points", "count", "xref", "yref"):
        _num(getattr(p, name), f"{name} of CH{ch}")
    return p


def _array(z, name: str, kind: str) -> np.ndarray:
    """A 1-D array of the right kind (``raw``: unsigned bytes, ``float``: floats)."""
    a = z[name]
    if not isinstance(a, np.ndarray) or a.ndim != 1:
        raise RawFileError(f"{name} must be a one-dimensional array")
    if kind == "raw":
        if a.dtype != np.uint8:
            raise RawFileError(f"{name} must hold bytes (uint8), not {a.dtype}")
        return a
    if a.dtype.kind != "f":
        raise RawFileError(f"{name} must hold floats, not {a.dtype}")
    return a.astype(np.float32, copy=False)


def _channel_number(key) -> int:
    try:
        ch = int(key)
    except (TypeError, ValueError):
        raise RawFileError(f"Bad channel number {key!r} in the .npz") from None
    if not 1 <= ch <= 4 or str(ch) != str(key):
        raise RawFileError(f"Channel {key!r} is outside CH1..CH4")
    return ch


def _from_npz(f, name: str) -> MultiCapture:
    try:
        an.check_npz_size(f)
    except an.AnalysisError as exc:
        raise RawFileError(str(exc)) from None
    try:
        z = np.load(f, allow_pickle=False)
    except Exception as exc:
        raise RawFileError(f"Not a valid .npz file: {exc}") from exc
    try:
        return _read_npz(z, name)
    except RawFileError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError) as exc:
        raise RawFileError(f"Malformed .npz: {exc!r}") from exc
    finally:
        z.close()


def _read_npz(z, name: str) -> MultiCapture:
    names = set(z.files)
    if "meta_json" not in names:
        raise RawFileError("This .npz was not saved by this app (no meta_json)")
    try:
        meta = json.loads(str(z["meta_json"]))
    except (ValueError, TypeError) as exc:
        raise RawFileError(f"Corrupt metadata in .npz: {exc}") from exc
    if not isinstance(meta, dict) or meta.get("version") != an.NPZ_VERSION:
        raise RawFileError(
            f"Unsupported .npz version {meta.get('version') if isinstance(meta, dict) else '?'}")
    chans: dict[int, Channel] = {}
    raw_channels = meta.get("channels") or {}
    if not isinstance(raw_channels, dict):
        raise RawFileError("meta.channels must be an object")
    for key, pre in raw_channels.items():
        ch = _channel_number(key)
        if f"raw_ch{ch}" in names:
            chans[ch] = Channel(raw=_array(z, f"raw_ch{ch}", "raw"), pre=_preamble(pre, ch))
        elif f"float_ch{ch}" in names:
            chans[ch] = Channel(floats=_array(z, f"float_ch{ch}", "float"))
    if not chans:                                      # older files: only the V/I pair
        v_ch, i_ch = _channel_number(meta["v_ch"]), _channel_number(meta["i_ch"])
        if {"raw_v", "raw_i"} <= names:
            chans[v_ch] = Channel(raw=_array(z, "raw_v", "raw"), pre=_preamble(meta["pre_v"], v_ch))
            chans[i_ch] = Channel(raw=_array(z, "raw_i", "raw"), pre=_preamble(meta["pre_i"], i_ch))
        elif {"v", "i"} <= names:
            chans[v_ch] = Channel(floats=_array(z, "v", "float"))
            chans[i_ch] = Channel(floats=_array(z, "i", "float"))
        else:
            raise RawFileError("The .npz has neither raw_ch<n>, raw_v/raw_i nor v/i arrays")
    dt, t0 = _num(meta["dt"], "dt"), _num(meta["t0"], "t0")
    ts = _num(meta.get("ts") or 0.0, "ts")
    n = min(len(c.raw if c.raw is not None else c.floats) for c in chans.values())
    if n < 2 or not dt > 0:
        raise RawFileError("The .npz has no usable samples (n < 2 or dt <= 0)")
    chs = sorted(chans)
    if "pair" in meta:                                  # written by this version: null = no pair chosen
        pr = meta["pair"]
        v_ch, i_ch = _valid_pair(chs, *pr) if isinstance(pr, list) and len(pr) == 2 else (None, None)
    else:                                               # Power analysis files: the saved V / I pair
        v_ch, i_ch = _valid_pair(chs, meta.get("v_ch"), meta.get("i_ch"))
    m = meta.get("meta") if isinstance(meta.get("meta"), dict) else {}
    m = dict(m)
    m["orig_source"] = meta.get("source")
    sp = meta.get("scope_params")
    src = "raw" if any(c.raw is not None for c in chans.values()) else "npz"
    return MultiCapture(chans, n, dt, t0, src, name, ts, v_ch, i_ch, m,
                        dict(sp) if isinstance(sp, dict) else {})


def _from_csv(text: str, name: str) -> MultiCapture:
    parsed = an.parse_app_csv(text)
    if parsed.kind != "app":
        raise RawFileError("This CSV is a window export (t_s,v,i,p); open the .npz or the "
                           "app's 'Save Data (CSV)' file instead")
    lens = {len(t) for t, _v in parsed.channels.values()}
    if len(lens) != 1:
        raise RawFileError("The channels of the CSV have different numbers of samples")
    ch0 = min(parsed.channels)
    t = parsed.channels[ch0][0]
    n = len(t)
    if n < 2:
        raise RawFileError("The CSV has fewer than 2 samples")
    dt = float(t[-1] - t[0]) / (n - 1)
    if not (dt > 0):
        raise RawFileError("Time column is not increasing")
    expected = t[0] + dt * np.arange(n)
    if np.max(np.abs(t - expected)) > 1e-3 * dt + 1e-6 * float(np.max(np.abs(t))):
        raise RawFileError("Time column is not uniformly sampled")
    chans = {ch: Channel(floats=np.asarray(v, dtype=np.float32)) for ch, (_t, v) in parsed.channels.items()}
    return MultiCapture(chans, n, dt, float(t[0]), "csv", name, 0.0, None, None, {"file": name})


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------

def save_npz(mc: MultiCapture, f) -> None:
    """Same layout as Scope -> Save RAW (``raw_ch<n>`` + preambles), so ``analysis.load_npz``
    opens it (as the saved V/I pair, or the first two channels when none was chosen). Files
    without raw bytes store ``float_ch<n>`` plus ``v``/``i``."""
    chs = mc.ch_list
    pair = _valid_pair(chs, mc.v_ch, mc.i_ch)
    pair = pair if pair[0] is not None else None
    v_ch, i_ch = pair if pair else (chs[0], chs[1] if len(chs) > 1 else chs[0])
    meta: dict = {
        "version": an.NPZ_VERSION, "id": 0, "ts": mc.ts, "source": mc.source, "v_ch": v_ch,
        "i_ch": i_ch, "pair": list(pair) if pair else None, "t0": mc.t0, "dt": mc.dt, "n": mc.n,
        "scope_params": dict(mc.scope_params),
        "meta": {k: v for k, v in mc.meta.items() if k != "orig_source"}, "channels": {},
    }
    arrays: dict = {}
    all_raw = all(mc.channels[c].raw is not None and mc.channels[c].pre is not None for c in chs)
    for ch in chs:
        c = mc.channels[ch]
        if all_raw:
            arrays[f"raw_ch{ch}"] = c.raw[:mc.n]
            meta["channels"][str(ch)] = an._pre_to_dict(c.pre)
        else:
            arrays[f"float_ch{ch}"] = mc.volts(ch)
            meta["channels"][str(ch)] = {}
    if all_raw:
        meta["pre_v"] = an._pre_to_dict(mc.channels[v_ch].pre)
        meta["pre_i"] = an._pre_to_dict(mc.channels[i_ch].pre)
    else:
        arrays["v"] = mc.volts(v_ch)
        arrays["i"] = mc.volts(i_ch)
    np.savez_compressed(f, meta_json=np.array(json.dumps(meta, allow_nan=False)), **arrays)


# ---------------------------------------------------------------------------
# Envelope for drawing (one lane per channel, optional P = v*i)
# ---------------------------------------------------------------------------

def envelope(mc: MultiCapture, t0: float, t1: float, width: int, chans: list[int],
             v_ch: int | None = None, i_ch: int | None = None) -> dict:
    """min/max per bucket for each channel (``ch<n>``) and, with V and I chosen, ``p``."""
    lanes = {f"ch{c}": (lambda sl, c=c: mc.volts(c)[sl]) for c in chans if c in mc.channels}
    if v_ch in mc.channels and i_ch in mc.channels:
        lanes["p"] = lambda sl: mc.volts(v_ch)[sl] * mc.volts(i_ch)[sl]
    return an.envelope_lanes(mc, t0, t1, width, lanes)


# ---------------------------------------------------------------------------
# Window statistics
# ---------------------------------------------------------------------------

def channel_stats(mc: MultiCapture, t0: float, t1: float, chans: list[int]) -> dict:
    """Per channel over the window: n, clipped, min, max, vpp, mean, rms (clipped samples ignored)."""
    a, b = an.window_indices(mc, t0, t1)
    out: dict[int, dict] = {}
    for ch in chans:
        if ch not in mc.channels:
            continue
        if b < a:
            out[ch] = {"n_window": 0, "n_clipped": 0, "min": None, "max": None, "vpp": None,
                       "mean": None, "rms": None}
            continue
        v = mc.volts(ch)
        s = s2 = 0.0
        nn = 0
        lo, hi = math.inf, -math.inf
        for k0, k1 in an._blocks(a, b):
            x = v[k0:k1]
            x = x[~np.isnan(x)].astype(np.float64)
            if x.size:
                s += float(x.sum())
                s2 += float(np.dot(x, x))
                nn += x.size
                lo, hi = min(lo, float(x.min())), max(hi, float(x.max()))
        n_win = b - a + 1
        d = {"n_window": n_win, "n_clipped": n_win - nn, "min": None, "max": None, "vpp": None,
             "mean": None, "rms": None}
        if nn:
            d.update(min=lo, max=hi, vpp=hi - lo, mean=s / nn, rms=math.sqrt(s2 / nn))
        out[ch] = {k: an._num(x) if isinstance(x, float) else x for k, x in d.items()}
    return out


def power_stats(mc: MultiCapture, t0: float, t1: float, v_ch: int, i_ch: int,
                cfg: an.AnalysisConfig | None = None) -> dict:
    """The Power analysis block (``analysis.window_stats``) for the chosen V and I channels."""
    for c in (v_ch, i_ch):
        if c not in mc.channels:
            raise RawFileError(f"CH{c} is not in this file (channels {mc.ch_list})")
    cap = an.AnalysisCapture(
        id=0, ts=mc.ts, source=mc.source, v_ch=v_ch, i_ch=i_ch, t0=mc.t0, dt=mc.dt, n=mc.n,
        v=mc.volts(v_ch), i=mc.volts(i_ch))
    return an.window_stats(cap, t0, t1, cfg)


def measure_window(mc: MultiCapture, t0: float, t1: float, ch: int, items: list[str],
                   ch2: int | None = None) -> dict:
    """App measurements (rigol/measure.py) on the A-B window of ``ch`` (gated, unlike the scope)."""
    a, b = an.window_indices(mc, t0, t1)
    if b < a:
        return {it: None for it in items}
    if b - a + 1 > MAX_MEASURE_SAMPLES:
        raise an.WindowTooLarge(
            f"Window has {b - a + 1:,} samples; measurements are limited to "
            f"{MAX_MEASURE_SAMPLES:,}. Narrow the window.")
    v = mc.volts(ch)[a:b + 1]
    kw = {}
    if ch2 is not None:
        kw = {"v2": mc.volts(ch2)[a:b + 1], "dt2": mc.dt, "t02": mc.t0 + a * mc.dt}
    return mz.measure(v, mc.dt, mc.t0 + a * mc.dt, items, **kw)


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------

def csv_header(chans: list[int], p_pair: tuple[int, int] | None) -> list[str]:
    """``t_s,ch1_V,...,ch4_A,p_W``: the channel chosen as current is in amps, the others in volts."""
    i_ch = p_pair[1] if p_pair else None
    return ["t_s"] + [f"ch{c}_{'A' if c == i_ch else 'V'}" for c in chans] + (["p_W"] if p_pair else [])


def export_csv_iter(mc: MultiCapture, t0: float, t1: float, chans: list[int],
                    p_pair: tuple[int, int] | None = None, step: int = 1,
                    force: bool = False) -> Iterator[str]:
    """``t_s,ch<n>_<unit>...[,p_W]`` rows of the window (every ``step``-th sample).

    Refuses more than 2 M rows (no silent decimation) unless ``force``.
    """
    a, b = an.window_indices(mc, t0, t1)
    step = max(1, int(step))
    n = (b - a) // step + 1 if b >= a else 0
    if n > an.MAX_CSV_EXPORT and not force:
        raise an.WindowTooLarge(
            f"Window has {n:,} rows; CSV export is limited to {an.MAX_CSV_EXPORT:,}. "
            "Narrow the window or decimate (--every / --max-points).")
    chans = [c for c in chans if c in mc.channels]
    head = csv_header(chans, p_pair)
    yield ",".join(head) + "\n"
    if n <= 0:
        return
    fmt = ["%.9e"] + ["%.6e"] * (len(head) - 1)
    for k0 in range(a, b + 1, step * an.BLOCK):
        idx = np.arange(k0, min(b + 1, k0 + step * an.BLOCK), step)
        cols = [mc.t0 + idx.astype(np.float64) * mc.dt]
        cols += [mc.volts(c)[idx].astype(np.float64) for c in chans]
        if p_pair:
            cols.append(mc.volts(p_pair[0])[idx].astype(np.float64)
                        * mc.volts(p_pair[1])[idx].astype(np.float64))
        buf = io.StringIO()
        np.savetxt(buf, np.column_stack(cols), fmt=fmt, delimiter=",")
        yield buf.getvalue().replace("nan", "")
