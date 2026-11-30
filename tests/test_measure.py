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
    assert r["PREShoot"] == pytest.approx(0.1, abs=0.01)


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
