"""App-side waveform measurements: the 37 items of the DS1054Z ``:MEASure:ITEM``.

Pure numpy, no asyncio. The same 1200 screen points the Scope view draws are measured,
so the values are what the scope would measure on its whole screen (no gating), and they
are available the instant the capture is (no ``:MEAS:ITEM?`` round trip of ~0.4 s each).
``measure()`` takes a voltage array and can later be pointed at a gated slice.

Definitions follow the Programming Guide (``:MEASure`` overview, pp. 2-112..2-115):

* ``VTOP`` / ``VBASe``: the plateau of the upper / lower half of the samples, found with a
  64-bin histogram (mean of the samples in the modal bin and its two neighbours). When there
  is no clear plateau (less than 15 % of that half sits in it, e.g. a ramp) the extreme
  (``VMAX`` / ``VMIN``) is used. The scope's own algorithm is not public, so values may
  differ slightly; the Vtop/Vbase-based items (VTOP, VBASe, VAMP, OVERshoot, PREShoot, the
  thresholds and everything measured at them) inherit that difference.
* ``VUPper`` / ``VMID`` / ``VLOWer``: ``Vbase + Vamp * (0.9 | 0.5 | 0.1)`` (the scope's default
  thresholds, ``:MEAS:SETup:MAX/MID/MIN``).
* Edges are found with hysteresis: a rising edge is the passage from below the lower to above
  the upper threshold (falling: the opposite); the crossings are linearly interpolated.
  ``PEDGes``/``NEDGes`` count them, ``PPULses`` counts rising edges followed by a falling one
  (``NPULses`` the opposite). ``RTIMe``/``FTIMe`` are lower<->upper times of the first edge,
  ``PSLEWrate`` = (upper - lower) / rise time, ``NSLEWrate`` = (lower - upper) / fall time
  (negative). Widths use the middle-threshold crossings of the first complete pulse, the
  period the first two like-polarity (rising, else falling) middle crossings.
* ``OVERshoot`` = (Vmax - Vtop) / Vamp, ``PREShoot`` = (Vbase - Vmin) / Vamp and the duty
  cycles are *fractions* (0.25 = 25 %); the UI shows them as percent.
* ``MARea`` = sum(v) * dt over the screen, ``MPARea`` and ``PVRMS`` over the first period.
  ``VARIance`` is the population variance. ``VAVG`` and ``VRMS`` cover the whole screen.
* ``RDELay``/``FDELay`` = time of the first rising/falling middle crossing of source B minus
  that of source A (negative when B comes first); ``RPHase``/``FPHase`` = delay / period of A
  * 360 degrees.
* Samples clipped by the ADC (raw 0 or 255) are NaN and ignored everywhere. An item that
  cannot be defined (no edge, flat line, fewer than two crossings) is ``None``.
"""

from __future__ import annotations

import math
import re
from functools import cached_property

import numpy as np

# name (long form, as the scope documents it), group, unit, needs two sources
ITEMS: tuple[tuple[str, str, str, bool], ...] = (
    ("VMAX", "Voltage", "V", False), ("VMIN", "Voltage", "V", False),
    ("VPP", "Voltage", "V", False), ("VTOP", "Voltage", "V", False),
    ("VBASe", "Voltage", "V", False), ("VAMP", "Voltage", "V", False),
    ("VAVG", "Voltage", "V", False), ("VRMS", "Voltage", "V", False),
    ("OVERshoot", "Voltage", "%", False), ("PREShoot", "Voltage", "%", False),
    ("VUPper", "Voltage", "V", False), ("VMID", "Voltage", "V", False),
    ("VLOWer", "Voltage", "V", False), ("VARIance", "Voltage", "V²", False),
    ("PVRMS", "Voltage", "V", False),
    ("PERiod", "Time", "s", False), ("FREQuency", "Time", "Hz", False),
    ("RTIMe", "Time", "s", False), ("FTIMe", "Time", "s", False),
    ("PWIDth", "Time", "s", False), ("NWIDth", "Time", "s", False),
    ("PDUTy", "Time", "%", False), ("NDUTy", "Time", "%", False),
    ("TVMAX", "Time", "s", False), ("TVMIN", "Time", "s", False),
    ("PPULses", "Count", "count", False), ("NPULses", "Count", "count", False),
    ("PEDGes", "Count", "count", False), ("NEDGes", "Count", "count", False),
    ("RDELay", "Delay & phase", "s", True), ("FDELay", "Delay & phase", "s", True),
    ("RPHase", "Delay & phase", "°", True), ("FPHase", "Delay & phase", "°", True),
    ("PSLEWrate", "Other", "V/s", False), ("NSLEWrate", "Other", "V/s", False),
    ("MARea", "Other", "V·s", False), ("MPARea", "Other", "V·s", False),
)

SOURCES = ("CHAN1", "CHAN2", "CHAN3", "CHAN4", "MATH")


def _short(name: str) -> str:
    return "".join(c for c in name if c.isupper())


# upper-case long or short SCPI form -> (canonical name, unit, two-source)
_BY_NAME: dict[str, tuple[str, str, bool]] = {}
for _n, _g, _u, _two in ITEMS:
    _BY_NAME[_n.upper()] = _BY_NAME[_short(_n)] = (_n, _u, _two)

UNITS = {name: unit for name, _g, unit, _t in ITEMS}
TWO_SOURCE = tuple(name for name, _g, _u, two in ITEMS if two)
COUNT_ITEMS = tuple(name for name, _g, unit, _t in ITEMS if unit == "count")

_SRC_RE = r"(?:CHAN[1-4]|MATH)"
_SPEC_RE = re.compile(rf"([A-Za-z]{{3,10}}),({_SRC_RE})(?:,({_SRC_RE}))?", re.I)


def canonical(item: str) -> str | None:
    """Canonical item name for any case / short form (``vbas`` -> ``VBASe``), else None."""
    hit = _BY_NAME.get(item.upper()) if isinstance(item, str) else None
    return hit[0] if hit else None


def parse_spec(spec: str) -> tuple[str, str, str | None] | None:
    """``"VPP,CHAN1"`` / ``"RDELay,CHAN1,CHAN2"`` -> (canonical item, src, src2); None if invalid.

    Validated so nothing but a known item and known sources ever gets used (the server accepts
    these from browsers); one source for single-source items, two different ones for the others.
    """
    if not isinstance(spec, str):
        return None
    m = _SPEC_RE.fullmatch(spec)
    if not m:
        return None
    item, a, b = canonical(m.group(1)), m.group(2).upper(), m.group(3)
    if item is None:
        return None
    two = _BY_NAME[item.upper()][2]
    if two != (b is not None):
        return None
    if b is not None:
        b = b.upper()
        if a == b:
            return None
    return item, a, b


def valid_app_spec(spec: str) -> bool:
    return parse_spec(spec) is not None


# ---------------------------------------------------------------------------
# One signal
# ---------------------------------------------------------------------------

_PLATEAU_BINS = 64
_PLATEAU_MIN_FRACTION = 0.15


class _Signal:
    """Cached derived quantities of one voltage array."""

    def __init__(self, v, dt: float, t0: float, th: tuple[float, float, float]):
        self.v = np.asarray(v, dtype=np.float64)
        self.dt = float(dt)
        self.t0 = float(t0)
        self.th = th                                   # (upper, middle, lower) fractions
        self.fin = np.isfinite(self.v)
        self.nfin = int(np.count_nonzero(self.fin))

    # -- level statistics --------------------------------------------------

    @cached_property
    def vmax(self) -> float | None:
        return float(np.max(self.v[self.fin])) if self.nfin else None

    @cached_property
    def vmin(self) -> float | None:
        return float(np.min(self.v[self.fin])) if self.nfin else None

    @staticmethod
    def _plateau(x: np.ndarray, fallback: float) -> float:
        if x.size < 3 or x.max() <= x.min():
            return fallback
        counts, edges = np.histogram(x, bins=_PLATEAU_BINS, range=(float(x.min()), float(x.max())))
        k = int(np.argmax(counts))
        lo, hi = edges[max(k - 1, 0)], edges[min(k + 2, _PLATEAU_BINS)]
        sel = x[(x >= lo) & (x <= hi)]
        if sel.size / x.size < _PLATEAU_MIN_FRACTION:
            return fallback
        return float(sel.mean())

    @cached_property
    def levels(self) -> tuple[float, float] | None:
        """(vtop, vbase)."""
        if not self.nfin:
            return None
        vmax, vmin = self.vmax, self.vmin
        if vmax <= vmin:
            return vmax, vmin
        x = self.v[self.fin]
        mid = (vmax + vmin) / 2.0
        top = self._plateau(x[x >= mid], vmax)
        base = self._plateau(x[x < mid], vmin)
        return top, base

    @property
    def amp(self) -> float | None:
        lv = self.levels
        return None if lv is None else lv[0] - lv[1]

    def threshold(self, frac: float) -> float | None:
        lv = self.levels
        return None if lv is None else lv[1] + (lv[0] - lv[1]) * frac

    # -- edges -------------------------------------------------------------

    def _cross(self, level: float, a: int, b: int, rising: bool) -> float | None:
        """Time of the first crossing of ``level`` between samples a..b (linear interpolation)."""
        seg = self.v[a:b + 1]
        x0, x1 = seg[:-1], seg[1:]
        ok = np.isfinite(x0) & np.isfinite(x1)
        with np.errstate(invalid="ignore"):
            if rising:      # inclusive: a sample exactly on the level still has its crossing
                hit = ok & (x0 <= level) & (x1 >= level) & (x1 > x0)
            else:
                hit = ok & (x0 >= level) & (x1 <= level) & (x1 < x0)
        j = np.flatnonzero(hit)
        if not j.size:
            return None
        j = int(j[0])
        frac = (level - x0[j]) / (x1[j] - x0[j])
        return self.t0 + (a + j + float(frac)) * self.dt

    @cached_property
    def edges(self) -> tuple[list[tuple], list[tuple], list[str]]:
        """(rising, falling, order). Each edge is (t_lower, t_middle, t_upper) in seconds (a
        value may be None when NaN samples hide the crossing); ``order`` is 'r'/'f' per edge."""
        amp = self.amp
        if amp is None or amp <= 0:
            return [], [], []
        up = self.threshold(self.th[0])
        mid = self.threshold(self.th[1])
        lo = self.threshold(self.th[2])
        v = self.v
        state = np.zeros(v.size, dtype=np.int8)
        with np.errstate(invalid="ignore"):
            state[self.fin & (v >= up)] = 1
            state[self.fin & (v <= lo)] = -1
        idx = np.flatnonzero(state != 0)
        s = state[idx]
        cs = np.flatnonzero(s[1:] != s[:-1])
        if not cs.size:
            return [], [], []
        A = idx[cs].astype(np.int64)                    # last sample of the old state
        B = idx[cs + 1].astype(np.int64)                # first sample of the new state
        is_rise = s[cs] == -1
        # Fast path, vectorised (a noisy 12 M point window can hold tens of thousands of edges):
        # between A and B every sample lies strictly between the thresholds, so the outer
        # crossings sit next to A and B and a one-sample jump has all three in one step.
        tl, tm, tu = (np.full(cs.size, np.nan) for _ in range(3))

        def interp(level, i0, i1, ok):
            x0, x1 = v[i0], v[i1]
            with np.errstate(invalid="ignore", divide="ignore"):
                good = ok & np.isfinite(x0) & np.isfinite(x1) & (x1 != x0)
                frac = (level - x0) / (x1 - x0)
            good &= (frac >= -1e-9) & (frac <= 1 + 1e-9)
            return np.where(good, self.t0 + (i0 + frac) * self.dt, np.nan)

        first = np.minimum(A + 1, v.size - 1)
        last = np.maximum(B - 1, 0)
        jump = B - A == 1
        # lower / upper crossing: rising edges leave `lo` next to A and reach `up` next to B (falling: swapped)
        tl = np.where(is_rise, interp(lo, A, first, ~jump | is_rise), interp(lo, last, B, ~jump | ~is_rise))
        tu = np.where(is_rise, interp(up, last, B, ~jump | is_rise), interp(up, A, first, ~jump | ~is_rise))
        tm = np.where(jump, np.where(is_rise, interp(mid, A, B, jump), interp(mid, A, B, jump)), np.nan)
        rising: list[tuple] = []
        falling: list[tuple] = []
        order: list[str] = []
        for k in range(cs.size):
            a, b = int(A[k]), int(B[k])
            rise = bool(is_rise[k])
            lv = (lo, mid, up)
            fast = (tl[k], tm[k], tu[k])
            times = []
            for level, t in zip(lv, fast):
                times.append(float(t) if np.isfinite(t) else self._cross(level, a, b, rise))
            (rising if rise else falling).append(tuple(times))
            order.append("r" if rise else "f")
        return rising, falling, order

    def _mids(self, kind: int) -> list[float]:
        edges = self.edges[kind]
        return [e[1] for e in edges if e[1] is not None]

    def first_edge(self, kind: int) -> tuple | None:
        """First edge of ``kind`` (0 rising, 1 falling) whose three crossings are known."""
        for e in self.edges[kind]:
            if None not in e:
                return e
        return None

    def delay_edge(self, kind: int) -> float | None:
        mids = self._mids(kind)
        return mids[0] if mids else None

    @cached_property
    def period_bounds(self) -> tuple[float, float] | None:
        """(t_start, t_end) of the first period: first two like-polarity middle crossings."""
        for kind in (0, 1):
            mids = self._mids(kind)
            if len(mids) >= 2:
                return mids[0], mids[1]
        return None

    @property
    def period(self) -> float | None:
        b = self.period_bounds
        return None if b is None else b[1] - b[0]

    def first_period_samples(self) -> np.ndarray | None:
        b = self.period_bounds
        if b is None:
            return None
        ia = max(0, math.ceil((b[0] - self.t0) / self.dt))
        ib = min(self.v.size, math.ceil((b[1] - self.t0) / self.dt))
        return self.v[ia:ib] if ib > ia else None

    def pulse_width(self, positive: bool) -> float | None:
        start_kind, end_kind = (0, 1) if positive else (1, 0)
        ends = self._mids(end_kind)
        for t in self._mids(start_kind):
            nxt = [e for e in ends if e > t]
            if nxt:
                return nxt[0] - t
        return None


def _finite(x) -> float | None:
    if x is None:
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def _eval(item: str, s: _Signal, s2: _Signal | None):
    if s.nfin == 0:
        return None
    v = s.v[s.fin]
    if item == "VMAX":
        return s.vmax
    if item == "VMIN":
        return s.vmin
    if item == "VPP":
        return s.vmax - s.vmin
    if item == "VTOP":
        return s.levels[0]
    if item == "VBASe":
        return s.levels[1]
    if item == "VAMP":
        return s.amp
    if item == "VAVG":
        return v.mean()
    if item == "VRMS":
        return math.sqrt(float(np.mean(v * v)))
    if item == "VARIance":
        return v.var()
    if item == "VUPper":
        return s.threshold(s.th[0])
    if item == "VMID":
        return s.threshold(s.th[1])
    if item == "VLOWer":
        return s.threshold(s.th[2])
    if item in ("OVERshoot", "PREShoot"):
        amp = s.amp
        if not amp or amp <= 0:
            return None
        top, base = s.levels
        return (s.vmax - top) / amp if item == "OVERshoot" else (base - s.vmin) / amp
    if item == "MARea":
        return float(v.sum()) * s.dt
    if item == "TVMAX":
        return s.t0 + int(np.nanargmax(s.v)) * s.dt
    if item == "TVMIN":
        return s.t0 + int(np.nanargmin(s.v)) * s.dt
    if item in ("PERiod", "FREQuency"):
        p = s.period
        if p is None or p <= 0:
            return None
        return p if item == "PERiod" else 1.0 / p
    if item in ("PVRMS", "MPARea"):
        x = s.first_period_samples()
        if x is None:
            return None
        x = x[np.isfinite(x)]
        if not x.size:
            return None
        return math.sqrt(float(np.mean(x * x))) if item == "PVRMS" else float(x.sum()) * s.dt
    if item in ("RTIMe", "FTIMe", "PSLEWrate", "NSLEWrate"):
        e = s.first_edge(0 if item in ("RTIMe", "PSLEWrate") else 1)
        if e is None:
            return None
        lo_t, _m, up_t = e
        dur = (up_t - lo_t) if item in ("RTIMe", "PSLEWrate") else (lo_t - up_t)
        if dur <= 0:
            return None
        if item in ("RTIMe", "FTIMe"):
            return dur
        dv = s.threshold(s.th[0]) - s.threshold(s.th[2])
        return dv / dur if item == "PSLEWrate" else -dv / dur
    if item in ("PWIDth", "NWIDth"):
        return s.pulse_width(item == "PWIDth")
    if item in ("PDUTy", "NDUTy"):
        w = s.pulse_width(item == "PDUTy")
        p = s.period
        return None if w is None or not p or p <= 0 else w / p
    if item in ("PEDGes", "NEDGes"):
        r, f, _o = s.edges
        return len(r) if item == "PEDGes" else len(f)
    if item in ("PPULses", "NPULses"):
        order = s.edges[2]
        want = "r" if item == "PPULses" else "f"
        return sum(1 for k, e in enumerate(order[:-1]) if e == want)
    if item in ("RDELay", "FDELay", "RPHase", "FPHase"):
        if s2 is None or s2.nfin == 0:
            return None
        kind = 0 if item in ("RDELay", "RPHase") else 1
        ta, tb = s.delay_edge(kind), s2.delay_edge(kind)
        if ta is None or tb is None:
            return None
        delay = tb - ta
        if item in ("RDELay", "FDELay"):
            return delay
        p = s.period
        return None if not p or p <= 0 else delay / p * 360.0
    return None


def measure(v, dt: float, t0: float, items, thresholds=(0.9, 0.5, 0.1),
            v2=None, dt2: float | None = None, t02: float | None = None) -> dict:
    """Measure ``items`` (names as in ``ITEMS``, any case) on the voltage array ``v``.

    ``v`` is in volts with NaN for clipped samples; sample ``k`` is at ``t0 + k * dt``.
    ``v2`` (``dt2``/``t02`` default to the first source's) is the second source of the
    delay/phase items. Returns ``{item as given: float | int | None}``.
    """
    s = _Signal(v, dt, t0, thresholds)
    s2 = None if v2 is None else _Signal(
        v2, dt if dt2 is None else dt2, t0 if t02 is None else t02, thresholds)
    out: dict = {}
    for it in items:
        name = canonical(it)
        if name is None:
            out[it] = None
            continue
        try:
            val = _eval(name, s, s2)
        except (ValueError, ZeroDivisionError, FloatingPointError):
            val = None
        out[it] = int(val) if name in COUNT_ITEMS and val is not None else _finite(val)
    return out


def compute_app_params(cap, specs: list[str]) -> dict[str, float | None]:
    """Measure the app-sourced ``specs`` (``ITEM,CHANn[,CHANm]``) on a ``ScreenCapture``.

    Keys are the specs as given. A source that is not in the capture (a channel that is off,
    MATH) gives ``None``.
    """
    if not specs:
        return {}
    from .analysis import raw_to_float

    sig: dict[str, tuple[np.ndarray, float, float]] = {}
    for ch in cap.channels:
        raw, pre = cap.data[ch]
        arr, _n = raw_to_float(np.frombuffer(raw, dtype=np.uint8), pre)
        sig[f"CHAN{ch}"] = (arr, pre.xinc, pre.xorig)

    out: dict[str, float | None] = {}
    single: dict[str, list[tuple[str, str]]] = {}          # source -> [(spec, item)]
    for spec in specs:
        parsed = parse_spec(spec)
        if parsed is None or spec in out:
            continue
        item, a, b = parsed
        if a not in sig or (b is not None and b not in sig):
            out[spec] = None
        elif b is None:
            single.setdefault(a, []).append((spec, item))
        else:
            v, dt, t0 = sig[a]
            v2, dt2, t02 = sig[b]
            out[spec] = measure(v, dt, t0, [item], v2=v2, dt2=dt2, t02=t02)[item]
    for src, pairs in single.items():                     # one pass per source: the edges are shared
        v, dt, t0 = sig[src]
        res = measure(v, dt, t0, [item for _spec, item in pairs])
        for spec, item in pairs:
            out[spec] = res[item]
    return {spec: out[spec] for spec in specs if spec in out}
