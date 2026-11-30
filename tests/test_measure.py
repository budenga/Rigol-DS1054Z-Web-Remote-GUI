"""rigol/measure.py against synthetic signals with known answers."""

import math
from pathlib import Path

import numpy as np
import pytest

from rigol import analysis as an
from rigol.measure import ITEMS, canonical, measure, parse_spec, valid_app_spec

DT = 1e-4
T0 = -0.06
ALL = [i[0] for i in ITEMS]


def m(v, items, **kw):
    return measure(v, DT, T0, items, **kw)


def sine(n=1200, per=120, amp=3.0, off=0.0, phase=0.0):
    t = np.arange(n)
    return off + amp * np.sin(2 * np.pi * (t - phase) / per)


def square(n=500, per=100, rise_at=15, ramp=10, width=50, hi=4.0, shift=0):
    """Linear edges: rising 0->hi over samples [rise_at, rise_at+ramp] (middle crossing at
    rise_at + ramp/2), falling hi->0 starting at rise_at + width. Shifted by ``shift`` samples."""
    t = np.arange(n, dtype=float) - shift
    ph = np.mod(t, per)
    up = np.clip((ph - rise_at) / ramp, 0, 1)
    down = np.clip((ph - (rise_at + width)) / ramp, 0, 1)
    return hi * (up - down)


def test_there_are_37_items_in_five_groups():
    assert len(ITEMS) == 37
    groups = {}
    for _n, g, _u, _t in ITEMS:
        groups[g] = groups.get(g, 0) + 1
    assert groups == {"Voltage": 15, "Time": 10, "Count": 4, "Delay & phase": 4, "Other": 4}
    assert len({i[0].upper() for i in ITEMS}) == 37


def test_sine_known_values():
    v = sine()                                              # 10 whole periods, 3 V peak
    r = m(v, ALL, v2=v)
    assert r["VMAX"] == pytest.approx(3.0) and r["VMIN"] == pytest.approx(-3.0)
    assert r["VPP"] == pytest.approx(6.0)
    assert r["VRMS"] == pytest.approx(3 / math.sqrt(2), rel=1e-9)
    assert r["VAVG"] == pytest.approx(0.0, abs=1e-9)
    assert r["VARIance"] == pytest.approx(4.5, rel=1e-9)
    assert r["PERiod"] == pytest.approx(120 * DT, rel=1e-3)
    assert r["FREQuency"] == pytest.approx(1 / (120 * DT), rel=1e-3)
    assert r["MARea"] == pytest.approx(0.0, abs=1e-9)       # whole periods
    assert r["MPARea"] == pytest.approx(0.0, abs=1e-3)
    assert r["PVRMS"] == pytest.approx(3 / math.sqrt(2), rel=2e-2)
    assert r["PWIDth"] == pytest.approx(60 * DT, rel=0.02)
    assert r["PDUTy"] == pytest.approx(0.5, abs=0.02) and r["NDUTy"] == pytest.approx(0.5, abs=0.02)
    assert r["PEDGes"] >= 9 and r["NEDGes"] >= 9
    assert r["TVMAX"] == pytest.approx(T0 + 30 * DT)        # first maximum, sample 30
    assert r["TVMIN"] == pytest.approx(T0 + 90 * DT)
    # a signal against itself has no delay
    assert r["RDELay"] == pytest.approx(0.0, abs=1e-12) and r["FPHase"] == pytest.approx(0.0, abs=1e-9)


def test_square_with_finite_edges():
    v = square()
    r = m(v, ALL)
    assert r["VTOP"] == pytest.approx(4.0) and r["VBASe"] == pytest.approx(0.0)
    assert r["VAMP"] == pytest.approx(4.0)
    assert r["VUPper"] == pytest.approx(3.6) and r["VMID"] == pytest.approx(2.0)
    assert r["VLOWer"] == pytest.approx(0.4)
    assert r["OVERshoot"] == pytest.approx(0.0, abs=1e-12)
    assert r["PREShoot"] == pytest.approx(0.0, abs=1e-12)
    assert r["PERiod"] == pytest.approx(100 * DT) and r["FREQuency"] == pytest.approx(1 / (100 * DT))
    assert r["RTIMe"] == pytest.approx(8 * DT) and r["FTIMe"] == pytest.approx(8 * DT)  # 10 %..90 % of a 10-sample ramp
    assert r["PWIDth"] == pytest.approx(50 * DT) and r["NWIDth"] == pytest.approx(50 * DT)
    assert r["PDUTy"] == pytest.approx(0.5) and r["NDUTy"] == pytest.approx(0.5)
    assert r["PSLEWrate"] == pytest.approx(3.2 / (8 * DT)) and r["NSLEWrate"] == pytest.approx(-3.2 / (8 * DT))
    assert (r["PEDGes"], r["NEDGes"]) == (5, 5)
    assert (r["PPULses"], r["NPULses"]) == (5, 4)           # r f r f ... r f: every rise is followed by a fall, the last fall by nothing
    assert r["TVMAX"] == pytest.approx(T0 + 25 * DT)        # first sample at the top
    assert r["VAVG"] == pytest.approx(v.mean())
    assert r["MARea"] == pytest.approx(v.sum() * DT)
    assert r["MPARea"] == pytest.approx(v[15:115].sum() * DT, rel=0.02)


def test_pulse_and_edge_counts_use_hysteresis():
    v = square()
    # ripple around the middle threshold (+-0.3 V) must not create edges
    v2 = v + np.where(np.arange(v.size) % 2 == 0, 0.3, -0.3) * (np.abs(v - 2.0) < 1.0)
    r = m(v2, ["PEDGes", "NEDGes", "PPULses", "NPULses"])
    assert (r["PEDGes"], r["NEDGes"], r["PPULses"], r["NPULses"]) == (5, 5, 5, 4)


def test_step_with_overshoot_and_preshoot():
    n = np.arange(600)
    v = np.where(n < 100, 0.0, 4.0 + 0.6 * np.exp(-(n - 100) / 5.0))
    r = m(v, ["OVERshoot", "PREShoot", "VTOP", "VBASe", "VMAX"])
    assert r["VMAX"] == pytest.approx(4.6)
    assert r["VTOP"] == pytest.approx(4.0, abs=0.05)
    assert r["OVERshoot"] == pytest.approx(0.15, abs=0.015)
    assert r["PREShoot"] == pytest.approx(0.0, abs=0.01)
    pre = np.where(n < 100, 0.0, 4.0)
    pre[90:100] = -0.4                                       # dip before the step
    r = m(pre.astype(float), ["PREShoot"])
    assert r["PREShoot"] == pytest.approx(0.1, abs=0.015)


def test_delay_and_phase_both_signs():
    a = square()
    for shift in (7, -7):
        b = square(shift=shift)
        r = m(a, ["RDELay", "FDELay", "RPHase", "FPHase"], v2=b)
        assert r["RDELay"] == pytest.approx(shift * DT, abs=1e-9)
        assert r["FDELay"] == pytest.approx(shift * DT, abs=1e-9)
        assert r["RPHase"] == pytest.approx(shift / 100 * 360, abs=1e-6)
        assert r["FPHase"] == pytest.approx(shift / 100 * 360, abs=1e-6)
    assert m(a, ["RDELay", "RPHase"])["RDELay"] is None     # needs a second source


def test_clipped_samples_are_ignored():
    v = sine()
    clipped = v.copy()
    clipped[::7] = np.nan
    ok = clipped[np.isfinite(clipped)]
    r = m(clipped, ["VMAX", "VMIN", "VAVG", "VRMS", "VARIance", "MARea"])
    assert r["VMAX"] == pytest.approx(ok.max()) and r["VMIN"] == pytest.approx(ok.min())
    assert r["VAVG"] == pytest.approx(ok.mean()) and r["VRMS"] == pytest.approx(np.sqrt((ok ** 2).mean()))
    assert r["VARIance"] == pytest.approx(ok.var()) and r["MARea"] == pytest.approx(ok.sum() * DT)
    # a NaN in the middle of an edge does not crash and leaves the other edges measurable
    sq = square()
    sq[20] = np.nan
    r = m(sq, ["PERiod", "PEDGes", "PWIDth"])
    assert r["PEDGes"] == 5 and r["PERiod"] == pytest.approx(100 * DT, rel=0.05)
    # everything clipped: nothing is defined (and nothing raises)
    allnan = np.full(100, np.nan)
    assert set(m(allnan, ALL, v2=allnan).values()) == {None}


def test_flat_line_has_no_time_items():
    v = np.full(500, 1.5)
    r = m(v, ALL, v2=v)
    assert r["VMAX"] == r["VMIN"] == r["VTOP"] == r["VBASe"] == 1.5
    assert r["VPP"] == 0.0 and r["VAMP"] == 0.0 and r["VAVG"] == 1.5 and r["VARIance"] == 0.0
    for k in ("PERiod", "FREQuency", "RTIMe", "FTIMe", "PWIDth", "NWIDth", "PDUTy", "NDUTy",
              "RDELay", "FDELay", "RPHase", "FPHase", "PSLEWrate", "NSLEWrate", "PVRMS", "MPARea",
              "OVERshoot", "PREShoot"):
        assert r[k] is None, k
    assert (r["PEDGes"], r["NEDGes"], r["PPULses"], r["NPULses"]) == (0, 0, 0, 0)


def test_a_ramp_has_no_plateau_so_top_and_base_are_the_extremes():
    v = np.linspace(0, 5, 1000)
    r = m(v, ["VTOP", "VBASe", "VAMP"])
    assert r["VTOP"] == pytest.approx(5.0, abs=0.1) and r["VBASe"] == pytest.approx(0.0, abs=0.1)


def test_results_are_json_friendly_numbers():
    r = m(sine(), ALL, v2=sine())
    for k, x in r.items():
        assert x is None or (isinstance(x, (int, float)) and math.isfinite(x)), k
    assert isinstance(r["PEDGes"], int)


def test_item_names_and_specs():
    assert canonical("vbas") == canonical("VBASE") == "VBASe" and canonical("nope") is None
    assert parse_spec("vpp,chan1") == ("VPP", "CHAN1", None)
    assert parse_spec("RDELay,CHAN1,CHAN2") == ("RDELay", "CHAN1", "CHAN2")
    for bad in ("VPP", "VPP,CHAN5", "VPP,CHAN1,CHAN2", "RDELay,CHAN1", "RDELay,CHAN1,CHAN1",
                "XXX,CHAN1", "VPP,CHAN1;*RST", "VPP,CHAN1\n", "", None, 5):
        assert not valid_app_spec(bad), bad


def test_fixture_matches_numpy():
    text = (Path(__file__).parent / "fixtures" / "DS1054Z_data_20261118_103155.csv").read_text("utf-8-sig")
    t, v = an.parse_app_csv(text).channels[1]
    v = np.asarray(v, dtype=float)
    dt = float(t[1] - t[0])
    r = measure(v, dt, float(t[0]), ["VMAX", "VMIN", "VPP", "VAVG", "VRMS"])
    ok = v[np.isfinite(v)]
    assert r["VMAX"] == pytest.approx(ok.max()) and r["VMIN"] == pytest.approx(ok.min())
    assert r["VPP"] == pytest.approx(ok.max() - ok.min())
    assert r["VAVG"] == pytest.approx(ok.mean(), rel=1e-12)
    assert r["VRMS"] == pytest.approx(np.sqrt((ok ** 2).mean()), rel=1e-12)


# --- delay and phase with hand-computed answers (not via the fake scope) ----------------------

def _two_sines(delay_us, n=1200, per_us=200.0):
    t = np.arange(n) * 1e-6
    f = 1e6 / per_us
    return np.sin(2 * np.pi * f * t), np.sin(2 * np.pi * f * (t - delay_us * 1e-6))


@pytest.mark.parametrize("delay_us,phase", [(50, 90.0), (-50, -90.0), (10, 18.0), (-10, -18.0),
                                            (99, 178.2), (-99, -178.2)])
def test_delay_and_phase_do_not_jump_a_period_when_the_first_edge_is_cut(delay_us, phase):
    a, b = _two_sines(delay_us)                       # 5 kHz, the first rising edge of A is at 0 (cut by the screen)
    r = measure(a, 1e-6, 0.0, ["RDELay", "FDELay", "RPHase", "FPHase"], v2=b)
    assert r["RDELay"] == pytest.approx(delay_us * 1e-6, abs=1.5e-6)
    assert r["FDELay"] == pytest.approx(delay_us * 1e-6, abs=1.5e-6)
    assert r["RPHase"] == pytest.approx(phase, abs=0.6) and r["FPHase"] == pytest.approx(phase, abs=0.6)


def test_phase_is_wrapped_into_minus_180_180():
    a, b = _two_sines(150)                            # B lags by 270 degrees = leads by 90
    r = measure(a, 1e-6, 0.0, ["RPHase", "RDELay"], v2=b)
    assert r["RPHase"] == pytest.approx(-90.0, abs=0.6) and r["RDELay"] == pytest.approx(-50e-6, abs=1.5e-6)
    for d in range(-199, 200, 7):
        a, b = _two_sines(d)
        ph = measure(a, 1e-6, 0.0, ["RPHase"], v2=b)["RPHase"]
        assert -180.0 < ph <= 180.0


def test_delay_edge_cases():
    a = square()
    flat = np.full(a.size, 1.0)
    assert measure(a, DT, T0, ["RDELay"], v2=flat)["RDELay"] is None          # no edge on B
    assert measure(flat, DT, T0, ["RDELay"], v2=a)["RDELay"] is None          # no edge on A
    only_one = np.where(np.arange(500) > 200, 4.0, 0.0)                         # a single rising edge, no period
    r = measure(only_one, DT, T0, ["RDELay", "RPHase"], v2=np.roll(only_one, 30))
    assert r["RDELay"] == pytest.approx(30 * DT, abs=1e-9) and r["RPHase"] is None


# --- Vtop / Vbase of noisy, quantised signals ---------------------------------------------------

@pytest.mark.parametrize("sigma_codes", [1, 2, 3, 5])
def test_top_and_base_of_a_noisy_quantised_square(sigma_codes):
    rng = np.random.default_rng(sigma_codes)
    t = np.arange(1200)
    clean = np.where((t // 100) % 2 == 0, 3.3, 0.0)
    v = np.rint(clean / 0.04 + rng.normal(0, sigma_codes, t.size)) * 0.04          # 8-bit-like codes, yinc 0.04 V
    r = measure(v, 1e-6, 0.0, ["VTOP", "VBASe", "VAMP", "VUPper", "VLOWer"])
    assert r["VTOP"] == pytest.approx(3.3, abs=0.08) and r["VBASe"] == pytest.approx(0.0, abs=0.08)
    assert r["VAMP"] == pytest.approx(3.3, abs=0.15)
    assert r["VUPper"] == pytest.approx(0.9 * 3.3, abs=0.15) and r["VLOWer"] == pytest.approx(0.33, abs=0.15)


def test_top_and_base_stay_sensible_between_plateau_and_ramp():
    """A square slowly morphed into a triangle (both peak at 3.3 V), 201 steps: Vamp moves with the signal
    and never jumps by more than 0.25 V from one step to the next."""
    t = np.arange(1200)
    amps = []
    for w in np.linspace(0.0, 1.0, 201):
        sq = np.where((t // 100) % 2 == 0, 3.3, 0.0)
        tri = 3.3 * (1 - np.abs(((t % 200) - 100) / 100.0))
        v = np.rint(((1 - w) * sq + w * tri) / 0.04) * 0.04
        amps.append(measure(v, 1e-6, 0.0, ["VAMP"])["VAMP"])
    assert max(abs(np.diff(amps))) < 0.25
    assert min(amps) > 1.8 and max(amps) < 3.31


@pytest.mark.parametrize("frac,noise_codes", [(0.25, 0.2), (0.25, 0.3), (0.25, 0.5), (0.4, 0.2), (0.4, 0.3), (0.4, 0.5)])
def test_a_plateau_between_two_codes_keeps_its_sub_code_level(frac, noise_codes):
    """3.0 V + frac*q on an 8-bit-like grid (q = 0.04 V) with sub-code noise: error <= ~0.15 code on average.
    (Rounding alone biases even a plain mean by 0.14 code at frac 0.25 / noise 0.2: Sheppard, the floor.)"""
    q = 0.04
    rng = np.random.default_rng(1234)
    true = 3.0 + frac * q
    t = np.arange(1200)
    errs = []
    for _ in range(25):
        v = np.rint((np.where((t // 100) % 2 == 0, true, 0.0) + rng.normal(0, noise_codes * q, t.size)) / q) * q
        errs.append((measure(v, 1e-6, 0.0, ["VTOP"])["VTOP"] - true) / q)
    assert abs(np.mean(errs)) <= 0.16                      # the floor is 0.144 (Sheppard); the target is 0.15
    assert max(abs(np.array(errs))) <= 0.25


def trapezoid(n=1200, per=200, r=0.2, hi=4.0):
    """Low 10 %, rise over r of the period, plateau to 60 %, fall, low. Hand-computed: top 4.0, base 0.0."""
    ph = (np.arange(n) % per) / per
    return np.interp(ph, [0, 0.1, 0.1 + r, 0.6, 0.6 + r, 1.0], [0, 0, hi, hi, 0, 0])


def test_a_noise_free_trapezoid_has_exact_top_and_base_and_no_overshoot():
    r = measure(trapezoid(), 1e-6, 0.0, ["VTOP", "VBASe", "VAMP", "OVERshoot", "PREShoot", "VUPper", "VMID", "VLOWer"])
    assert r["VTOP"] == pytest.approx(4.0, abs=1e-12) and r["VBASe"] == pytest.approx(0.0, abs=1e-12)
    assert r["VAMP"] == pytest.approx(4.0, abs=1e-12)
    assert r["OVERshoot"] == pytest.approx(0.0, abs=1e-12) and r["PREShoot"] == pytest.approx(0.0, abs=1e-12)
    assert (r["VUPper"], r["VMID"], r["VLOWer"]) == (pytest.approx(3.6), pytest.approx(2.0), pytest.approx(0.4))


def test_a_noisy_slow_edged_trapezoid_stays_near_4_and_0():
    rng = np.random.default_rng(11)
    v = trapezoid() + rng.normal(0, 0.05, 1200)                 # rise = 20 % of the period, sigma = 50 mV
    r = measure(v, 1e-6, 0.0, ["VTOP", "VBASe"])
    assert r["VTOP"] == pytest.approx(4.0, abs=0.02) and r["VBASe"] == pytest.approx(0.0, abs=0.02)


def test_the_square_with_finite_edges_is_exact_again():
    r = measure(square(), DT, T0, ["VTOP", "VBASe", "VAMP", "VUPper", "VMID", "VLOWer", "RTIMe", "FTIMe",
                                   "PSLEWrate", "NSLEWrate", "OVERshoot", "PREShoot"])
    assert r["VTOP"] == pytest.approx(4.0) and r["VBASe"] == pytest.approx(0.0)
    assert r["VAMP"] == pytest.approx(4.0) and r["VUPper"] == pytest.approx(3.6)
    assert r["VMID"] == pytest.approx(2.0) and r["VLOWer"] == pytest.approx(0.4)
    assert r["RTIMe"] == pytest.approx(8 * DT) and r["FTIMe"] == pytest.approx(8 * DT)
    assert r["PSLEWrate"] == pytest.approx(3.2 / (8 * DT)) and r["NSLEWrate"] == pytest.approx(-3.2 / (8 * DT))
    assert r["OVERshoot"] == pytest.approx(0.0, abs=1e-12) and r["PREShoot"] == pytest.approx(0.0, abs=1e-12)


# --- the vectorised edge search equals the straightforward per-edge search -----------------------

def _reference_edges(sig):
    """The first implementation: one Python search per edge (kept here as the oracle)."""
    amp = sig.amp
    if amp is None or amp <= 0:
        return [], [], []
    up, mid, lo = (sig.threshold(f) for f in sig.th)
    v = sig.v
    state = np.zeros(v.size, dtype=np.int8)
    with np.errstate(invalid="ignore"):
        state[sig.fin & (v >= up)] = 1
        state[sig.fin & (v <= lo)] = -1
    idx = np.flatnonzero(state != 0)
    st = state[idx]
    rising, falling, order = [], [], []
    for c in np.flatnonzero(st[1:] != st[:-1]):
        a, b = int(idx[c]), int(idx[c + 1])
        rise = st[c] == -1
        e = tuple(sig._cross(level, a, b, bool(rise)) for level in (lo, mid, up))
        (rising if rise else falling).append(e)
        order.append(bool(rise))
    return rising, falling, order


def _signals():
    rng = np.random.default_rng(7)
    t = np.arange(6000)
    sq = np.where((t // 70) % 2 == 0, 3.3, 0.0)
    out = [("noisy square", np.rint((sq + rng.normal(0, 0.25, t.size)) / 0.04) * 0.04),
           ("sine", 3 * np.sin(2 * np.pi * t / 150)),
           ("ramps", 2.0 * np.abs(((t % 400) - 200) / 200.0) * 3),
           ("slow edges", np.clip(np.sin(2 * np.pi * t / 500) * 4, -1.5, 1.5))]
    nan = out[0][1].copy()
    nan[::37] = np.nan
    out.append(("nan holes", nan))
    return out


@pytest.mark.parametrize("name,v", _signals(), ids=[n for n, _ in _signals()])
def test_vectorised_edges_equal_the_per_edge_search(name, v):
    from rigol.measure import _Signal
    sig = _Signal(v, 1e-6, 0.0, (0.9, 0.5, 0.1))
    ref_r, ref_f, ref_o = _reference_edges(sig)
    got_r, got_f, got_o = sig.edges
    assert list(got_o) == ref_o
    for got, ref in ((got_r, ref_r), (got_f, ref_f)):
        assert got.shape == (len(ref), 3)
        want = np.array([[np.nan if x is None else x for x in e] for e in ref]).reshape(-1, 3)
        np.testing.assert_allclose(got, want, rtol=1e-9, atol=1e-12, equal_nan=True)


def test_a_noisy_window_with_100k_edges_is_measured_quickly():
    import time
    rng = np.random.default_rng(3)
    n = 4_000_000
    v = np.where((np.arange(n) // 20) % 2 == 0, 3.3, 0.0) + rng.normal(0, 0.9, n)       # lots of hysteresis crossings
    t = time.perf_counter()
    r = measure(v, 1e-6, 0.0, ["PEDGes", "PWIDth", "RTIMe", "PERiod"])
    assert r["PEDGes"] > 10_000
    assert time.perf_counter() - t < 3.0                 # ~0.25 s locally; slack for shared CI runners


# --- delay / phase when B is not periodic at A's frequency (hand-computed) --------------------

def _clock(period_ms, rise_ms, n=1200, dt_us=10.0, first_edge_ms=None):
    """4 V square, 50 % duty, rising at rise_ms + k*period; low until first_edge_ms when given."""
    t = np.arange(n) * dt_us * 1e-3                               # ms
    v = np.where(((t - rise_ms) % period_ms) < period_ms / 2, 4.0, 0.0)
    if first_edge_ms is not None:
        v = np.where(t < first_edge_ms, 0.0, v)
    return v


def test_delay_to_a_single_step_is_the_plain_difference_and_has_no_phase():
    a = _clock(1.0, 0.5)                                          # 1 kHz, first rising edge (middle) at 0.5 ms
    t = np.arange(1200) * 10e-6
    b = np.where(t >= 3.8e-3, 4.0, 0.0)                           # one rising edge at 3.8 ms
    r = measure(a, 10e-6, 0.0, ["RDELay", "RPHase"], v2=b)
    assert r["RDELay"] == pytest.approx(3.3e-3, abs=2e-6)         # 3.8 - 0.5
    assert r["RPHase"] is None                                    # no common period: the phase is undefined


def test_delay_to_a_slower_clock_uses_its_first_edge_at_or_after_a():
    a = _clock(1.0, 0.5)                                          # rising at 0.5, 1.5, 2.5 ms ...
    b = _clock(3.0, 1.5)                                          # 333 Hz, rising at 1.5, 4.5, 7.5 ms ... (1.0 ms after A's first)
    r = measure(a, 10e-6, 0.0, ["RDELay", "RPHase", "FDELay"], v2=b)
    assert r["RDELay"] == pytest.approx(1.0e-3, abs=2e-6)         # was 0.0 when folded with A's period
    assert r["RPHase"] is None and measure(a, 10e-6, 0.0, ["FPHase"], v2=b)["FPHase"] is None
    # falling edges: A falls at 1.0, 2.0 ...; B (low from 0, high 1.5-3.0, falls at 3.0 ms) -> 2.0 ms later
    assert r["FDELay"] == pytest.approx(3.0e-3 - 1.0e-3, abs=2e-6)


def test_b_before_a_is_not_found_when_b_is_not_periodic_at_a_frequency():
    a = _clock(1.0, 0.5, first_edge_ms=3.0)                       # A's first edge at 3.5 ms
    t = np.arange(1200) * 10e-6
    b = np.where(t >= 2.0e-3, 4.0, 0.0)                           # B's only edge is earlier
    assert measure(a, 10e-6, 0.0, ["RDELay", "RPHase"], v2=b) == {"RDELay": None, "RPHase": None}


def test_equal_frequency_within_five_percent_is_still_folded():
    a = _clock(1.0, 0.5)                                          # rising at 0.5 ms, T = 1.0 ms
    b = _clock(1.03, 1.8)                                         # 3 % slower; its first rise is at 1.8 - 1.03 = 0.77 ms
    assert measure(a, 10e-6, 0.0, ["RDELay"], v2=b)["RDELay"] == pytest.approx(0.27e-3, abs=3e-6)
    b = _clock(1.03, 1.2, first_edge_ms=1.0)                      # first rise at 1.2 ms: 0.7 ms after A's, folds to -0.3 ms
    r = measure(a, 10e-6, 0.0, ["RDELay", "RPHase"], v2=b)
    assert r["RDELay"] == pytest.approx(-0.3e-3, abs=3e-6)
    assert r["RPHase"] == pytest.approx(-108.0, abs=1.5)           # -0.3 / 1.0 * 360
    b = _clock(1.2, 1.2, first_edge_ms=1.0)                       # 20 % slower: not the same frequency, no folding
    r = measure(a, 10e-6, 0.0, ["RDELay", "RPHase"], v2=b)
    assert r["RDELay"] == pytest.approx(0.7e-3, abs=3e-6) and r["RPHase"] is None


def test_half_a_period_gives_plus_t_over_2_and_plus_180_degrees_consistently():
    a = _clock(1.0, 0.5, first_edge_ms=1.2)                       # A: first complete rise at 1.5 ms
    b = _clock(1.0, 0.0)                                          # B: rises at 1.0, 2.0 ms ...
    r = measure(a, 10e-6, 0.0, ["RDELay", "RPHase", "FDELay", "FPHase"], v2=b)
    assert r["RDELay"] == pytest.approx(+0.5e-3, abs=2e-6)        # exactly -T/2 folds to +T/2
    assert r["RPHase"] == pytest.approx(+180.0, abs=0.5)
    b2 = _clock(1.0, 0.0)
    a2 = _clock(1.0, 0.0)
    a2 = np.roll(b2, 50)                                          # A lags B by half a period: B first edge is 0.5 ms later
    r2 = measure(b2, 10e-6, 0.0, ["RDELay", "RPHase"], v2=a2)
    assert r2["RDELay"] == pytest.approx(+0.5e-3, abs=2e-6) and r2["RPHase"] == pytest.approx(180.0, abs=0.5)


def test_a_folded_falling_phase_uses_the_falling_period():
    """A: rising period 1.00 ms but falling period 1.04 ms (uneven duty drift); B falls 0.52 ms before A's first fall:
    the fold and the phase must both use the falling period 1.04 ms, so FDELay = +0.52 ms and FPHase = +180 deg,
    not -186.8 (which dividing by the rising period would give)."""
    n, dt = 1200, 10e-6
    t = np.arange(n) * dt * 1e3                                         # ms
    a = np.zeros(n)
    for rise, fall in [(0.5, 1.1), (1.5, 2.14), (2.5, 3.18), (3.5, 4.22), (4.5, 5.26), (5.5, 6.30), (6.5, 7.34)]:
        a[(t >= rise) & (t < fall)] = 4.0                                # falls at 1.1, 2.14, 3.18 ... (period 1.04)
    b = np.zeros(n)
    for k in range(8):                                                   # B falls at 1.1 - 0.52 + 1.04 k = 0.58, 1.62 ...
        f0 = 0.58 + 1.04 * k
        b[(t >= f0 - 0.5) & (t < f0)] = 4.0                              # high for 0.5 ms before each fall, rises at f0-0.5
    r = measure(a, dt, 0.0, ["FDELay", "FPHase"], v2=b)
    assert r["FDELay"] == pytest.approx(0.52e-3, abs=3e-6)               # exactly half a period folds to +T/2
    assert r["FPHase"] == pytest.approx(180.0, abs=1.5)
    assert r["FPHase"] == pytest.approx(r["FDELay"] / 1.04e-3 * 360.0, abs=0.01)    # divided by the falling period
