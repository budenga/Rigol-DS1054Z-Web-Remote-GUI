"""App-side waveform measurements: the 37 items of the DS1054Z ``:MEASure:ITEM``.

Pure numpy, no asyncio. The same 1200 screen points the Scope view draws are measured,
so the values are what the scope would measure on its whole screen (no gating), and they
are available the instant the capture is (no ``:MEAS:ITEM?`` round trip of ~0.4 s each).
``measure()`` takes a voltage array and can later be pointed at a gated slice.

Definitions follow the Programming Guide (``:MEASure`` overview, pp. 2-112..2-115):

* ``VTOP`` / ``VBASe``: the plateau of the upper / lower half of the samples: the mean of the
  samples weighted by how populated their histogram bin is (smoothly 0 below 6 % of the peak bin,
  1 above 10 %), tapered around the weighted median, so a clean plateau is exact, noise is averaged
  and a few edge samples do not count; the extreme (``VMAX`` / ``VMIN``) is blended in as the
  share of the half that fits in 15 % of the range drops from 0.6 (plateau) to 0.35 (ramp). The
  estimator is a continuous function of the samples (``test_top_and_base_stay_sensible_...`` bounds
  the jump per step on a square-to-triangle morph). Rounding to ADC codes costs up to ~0.15 code of
  bias on a plateau between two codes with sub-code noise (Sheppard); that is the floor.
  The scope's own algorithm is not public, so values may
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
* ``RDELay``/``FDELay`` = time from the first rising/falling middle crossing of source A to
  source B's (negative when B comes first). When B is periodic at A's frequency (periods within
  5 %) B's first edge is folded into (-T/2, T/2] (T = the like-polarity period of A), so an edge
  cut by the screen start cannot shift the answer by a period. When B has a single edge or runs
  at another frequency the delay is to B's first like-polarity edge at or after A's, unfolded.
  ``RPHase``/``FPHase`` = delay / T * 360 degrees in (-180, 180] **only in the folded case**;
  without a common period the phase is undefined and ``None`` (shown as "—").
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
    def _plateau(x: np.ndarray, fallback: float, full_range: float) -> float:
        """Level of the plateau of ``x`` (one half of the samples), ``fallback`` when there is none.

        Everything is a continuous function of the samples (no argmax of the mode, no hard cut):

        * ``share`` = the largest fraction of the half that fits in a window of 15 % of the full
          range, wherever it sits (a ramp has ~0.3, a sine ~0.5, a plateau 0.65+). It decides how far
          the plateau is trusted: the extreme ``fallback`` is blended in linearly between share 0.35
          and 0.6.
        * the *level* is the mean of the samples, each weighted by how populated its histogram bin is
          (60 bins over the half; a sample is weighted by its own bin, so the comb pattern of an ADC's
          codes does not matter): 0 below 6 % of the peak bin, 1 above 10 %, smooth in between. A clean plateau is returned exactly (a few edge samples are below 6 %), a noisy one
          gives the mean of its noise, and the neighbouring codes of a plateau that sits between two
          codes carry enough mass to keep the sub-code mean.
        """
        if x.size < 3 or x.max() <= x.min() or full_range <= 0:
            return fallback
        lo_v, hi_v = float(x.min()), float(x.max())
        span = hi_v - lo_v
        nb = 60                                         # fixed fine bins: each sample is weighted by its own bin
        span_bins = span / nb
        counts, edges = np.histogram(x, bins=nb, range=(lo_v, hi_v))
        w = max(1, int(round(0.15 * full_range / span_bins)))                       # bins in a 15 % window
        csum = np.concatenate(([0], np.cumsum(counts)))
        in_window = csum[w:] - csum[:-w] if w < nb else np.array([x.size])
        share = float(in_window.max()) / x.size
        idx = np.clip(np.searchsorted(edges, x, side="right") - 1, 0, nb - 1)
        t = np.clip((counts[idx] / counts.max() - 0.06) / 0.04, 0.0, 1.0)        # 0 below 6 % of the peak, 1 above 10 %
        weights = t * t * (3.0 - 2.0 * t)
        # ... and tapered by the distance from the weighted median (biweight, radius 3.5 robust
        # sigmas, at least 5 quanta): noise spreads a plateau over many bins and lowers its peak, so
        # slow-edge samples would otherwise creep in by their bin counts. The median uses the same
        # weights, so nothing here jumps when the highest peak changes place.
        order = np.argsort(x)
        cw = np.cumsum(weights[order])
        med = float(x[order][np.searchsorted(cw, 0.5 * cw[-1])])
        dev = np.abs(x - med)
        o2 = np.argsort(dev)
        cw2 = np.cumsum(weights[o2])
        mad = float(dev[o2][np.searchsorted(cw2, 0.5 * cw2[-1])])
        positive = x[weights > 0.5]
        gaps = np.diff(np.unique(positive)) if positive.size > 1 else np.array([])
        gaps = gaps[gaps > full_range * 1e-6]
        quantum = float(gaps.min()) if gaps.size else 0.0
        radius = max(3.5 * 1.4826 * mad, 5.0 * quantum, span_bins)
        d = dev / radius
        weights = weights * np.clip(1.0 - d * d, 0.0, None) ** 2
        level = float(np.sum(weights * x) / np.sum(weights)) if weights.sum() > 0 else med
        trust = min(1.0, max(0.0, (share - 0.35) / 0.25))
        return float(trust * level + (1.0 - trust) * fallback)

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
        top = self._plateau(x[x >= mid], vmax, vmax - vmin)
        base = self._plateau(x[x < mid], vmin, vmax - vmin)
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
    def edges(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(rising, falling, is_rise): ``rising`` / ``falling`` are (n, 3) arrays of the
        (lower, middle, upper) crossing times in seconds (NaN where NaN samples hide a crossing),
        ``is_rise`` is one bool per edge in time order."""
        empty = np.empty((0, 3))
        amp = self.amp
        if amp is None or amp <= 0:
            return empty, empty, np.empty(0, dtype=bool)
        up = self.threshold(self.th[0])
        mid = self.threshold(self.th[1])
        lo = self.threshold(self.th[2])
        v = self.v
        state = np.zeros(v.size, dtype=np.int8)
        with np.errstate(invalid="ignore"):
            state[self.fin & (v >= up)] = 1
            state[self.fin & (v <= lo)] = -1
        idx = np.flatnonzero(state != 0)
        st = state[idx]
        cs = np.flatnonzero(st[1:] != st[:-1])
        if not cs.size:
            return empty, empty, np.empty(0, dtype=bool)
        A = idx[cs].astype(np.int64)                    # last sample of the old state
        B = idx[cs + 1].astype(np.int64)                # first sample of the new state
        is_rise = st[cs] == -1
        # Between A and B every sample lies strictly between the thresholds, so the outer
        # crossings sit next to A and B and a one-sample jump has all three in one step: all
        # vectorised. Only edges with a gap (several in-between samples or NaN) use the search.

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
        tl = np.where(is_rise, interp(lo, A, first, ~jump | is_rise), interp(lo, last, B, ~jump | ~is_rise))
        tu = np.where(is_rise, interp(up, last, B, ~jump | is_rise), interp(up, A, first, ~jump | ~is_rise))
        tm = np.where(jump, interp(mid, A, B, jump), np.nan)
        # middle crossing of the edges with in-between samples: the first segment A..B-1 that crosses `mid`,
        # all edges at once (the in-between samples lie strictly between the outer thresholds, so there are few)
        G = np.flatnonzero(~jump)
        if G.size:
            lens = (B - A)[G]
            eid = np.repeat(G, lens)
            start = np.repeat(np.cumsum(lens) - lens, lens)
            j = A[eid] + (np.arange(int(lens.sum())) - start)
            x0, x1 = v[j], v[j + 1]
            with np.errstate(invalid="ignore"):
                ok = np.isfinite(x0) & np.isfinite(x1)
                rise = is_rise[eid]
                hit = ok & np.where(rise, (x0 <= mid) & (x1 >= mid) & (x1 > x0),
                                    (x0 >= mid) & (x1 <= mid) & (x1 < x0))
            hits = np.flatnonzero(hit)
            if hits.size:
                edges_hit, first = np.unique(eid[hits], return_index=True)
                sel = hits[first]
                frac = (mid - x0[sel]) / (x1[sel] - x0[sel])
                tm[edges_hit] = self.t0 + (j[sel] + frac) * self.dt
        times = np.column_stack((tl, tm, tu))
        for k in np.flatnonzero(np.isnan(times).any(axis=1)):
            a, b, rise = int(A[k]), int(B[k]), bool(is_rise[k])
            for c, level in enumerate((lo, mid, up)):
                if np.isnan(times[k, c]):
                    t = self._cross(level, a, b, rise)
                    times[k, c] = np.nan if t is None else t
        return times[is_rise], times[~is_rise], is_rise

    def _mids(self, kind: int) -> np.ndarray:
        e = self.edges[kind]
        m = e[:, 1]
        return m[np.isfinite(m)]

    def first_edge(self, kind: int) -> tuple | None:
        """First edge of ``kind`` (0 rising, 1 falling) whose three crossings are known."""
        e = self.edges[kind]
        ok = np.flatnonzero(np.isfinite(e).all(axis=1))
        return tuple(float(x) for x in e[ok[0]]) if ok.size else None

    @cached_property
    def period_bounds(self) -> tuple[float, float] | None:
        """(t_start, t_end) of the first period: first two like-polarity middle crossings."""
        for kind in (0, 1):
            mids = self._mids(kind)
            if len(mids) >= 2:
                return float(mids[0]), float(mids[1])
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
        """Middle-to-middle time of the first complete pulse (the first start edge that is followed
        by an end edge; later starts cannot be if that one is not)."""
        start_kind, end_kind = (0, 1) if positive else (1, 0)
        starts, ends = self._mids(start_kind), self._mids(end_kind)
        if not starts.size:
            return None
        k = int(np.searchsorted(ends, starts[0], side="right"))
        return float(ends[k] - starts[0]) if k < ends.size else None

    @staticmethod
    def _period_of(mids: np.ndarray) -> float | None:
        return float(mids[1] - mids[0]) if mids.size >= 2 else None

    def paired_delay(self, other: "_Signal", kind: int) -> tuple[float, float | None] | None:
        """(delay, fold period): from this signal's first ``kind`` edge (0 rising, 1 falling) to B's.

        * B periodic at A's frequency (its period within 5 % of A's): B's first edge, folded into
          (-T/2, T/2] with A's period T. An earlier B edge cut by the screen start must not shift the
          answer by a whole period. The second item is that period (the *like-polarity* one: falling
          edges for a falling delay), which is also the one the phase is taken against.
        * otherwise (B has one edge, or runs at another frequency): the first like-polarity edge of B
          at or after A's first edge, unfolded; the second item is None (no common period, no phase).
        """
        mine, theirs = self._mids(kind), other._mids(kind)
        if not mine.size or not theirs.size:
            return None
        ta = float(mine[0])
        per_a, per_b = self._period_of(mine), self._period_of(theirs)
        if per_a and per_a > 0 and per_b and abs(per_b / per_a - 1.0) <= 0.05:
            d = float(theirs[0]) - ta
            eps = 1e-9 * per_a                           # exactly half a period folds to +T/2, never -T/2
            d -= per_a * math.ceil((d - per_a / 2.0 - eps) / per_a)
            return d, per_a
        later = theirs[theirs >= ta - 1e-12 * max(1.0, abs(ta))]
        if not later.size:
            return None
        return float(later[0]) - ta, None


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
        is_rise = s.edges[2][:-1]                      # an edge followed by another one completes a pulse
        return int(np.count_nonzero(is_rise if item == "PPULses" else ~is_rise))
    if item in ("RDELay", "FDELay", "RPHase", "FPHase"):
        if s2 is None or s2.nfin == 0:
            return None
        kind = 0 if item in ("RDELay", "RPHase") else 1
        got = s.paired_delay(s2, kind)
        if got is None:
            return None
        delay, fold_period = got
        if item in ("RDELay", "FDELay"):
            return delay
        # the phase exists only with a common period: delay / that period * 360, within (-180, 180]
        return None if fold_period is None else delay / fold_period * 360.0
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
