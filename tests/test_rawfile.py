"""rigol/rawfile.py: the multi-channel model behind the RAW viewer and tools/raw_analyzer.py."""

import io
import json

import numpy as np
import pytest

from rigol import analysis as an
from rigol import rawfile as rf
from rigol.fake_scope import quantize
from rigol.waveform import WaveformPreamble

N = 20_000
DT = 1e-5


def pre(yinc, yorig=0, yref=125):
    return WaveformPreamble(0, 2, N, 1, DT, -0.1, 0, yinc, yorig, yref)


def make(extra_pulse=True) -> rf.MultiCapture:
    """CH1 constant 3 V with a one-sample spike, CH2 two pulses (100 and 300 samples wide),
    CH4 a ramp with a few clipped samples."""
    t = np.arange(N)
    v1 = np.full(N, 3.0, dtype=np.float32)
    v1[7000] = 9.0                                   # a one-sample spike
    v2 = np.zeros(N, dtype=np.float32)
    v2[3000:3100] = 2.0
    if extra_pulse:
        v2[12000:12300] = 2.0
    v4 = (t / N * 2.0).astype(np.float32)
    chans = {}
    for ch, v, yinc in ((1, v1, 0.1), (2, v2, 0.02), (4, v4, 0.03)):
        p = pre(yinc)
        raw = quantize(v, yinc, p.yorig, p.yref)
        if ch == 4:
            raw[500:520] = 255                      # clipped
            raw[900] = 0
        chans[ch] = rf.Channel(raw=raw, pre=p)
    return rf.MultiCapture(chans, N, DT, -0.1, "raw", "synthetic.npz", 1700000000.0, 1, 4)


def to_bytes(mc) -> bytes:
    buf = io.BytesIO()
    rf.save_npz(mc, buf)
    return buf.getvalue()


# --- loading every accepted format -----------------------------------------------------

def test_save_load_round_trip_is_bit_exact_and_analysis_still_opens_it(tmp_path):
    mc = make()
    data = to_bytes(mc)
    back = rf.load(data, "x.npz")
    assert back.ch_list == [1, 2, 4] and (back.n, back.dt, back.t0) == (N, DT, -0.1)
    assert (back.v_ch, back.i_ch) == (1, 4) and back.source == "raw"
    for ch in mc.ch_list:
        assert np.array_equal(back.channels[ch].raw, mc.channels[ch].raw)
        assert back.channels[ch].pre == mc.channels[ch].pre
        assert back.volts(ch).tobytes() == mc.volts(ch).tobytes()
    cap = an.load_npz(io.BytesIO(data))              # Power analysis -> Open... still works
    assert (cap.v_ch, cap.i_ch, cap.n) == (1, 4, N)
    assert cap.v.tobytes() == mc.volts(1).tobytes() and cap.i.tobytes() == mc.volts(4).tobytes()
    z = np.load(io.BytesIO(data))
    assert sorted(f for f in z.files if f.startswith("raw")) == ["raw_ch1", "raw_ch2", "raw_ch4"]


def test_clipped_samples_are_nan():
    mc = make()
    v4 = mc.volts(4)
    assert np.isnan(v4[500:520]).all() and np.isnan(v4[900]) and mc.clipped(4) == 21
    assert mc.clipped(1) == 0


def test_older_pair_files_open_as_two_channels(tmp_path):
    mc = make()
    cap = an._build(3, 5.0, "raw", 1, 4, -0.1, DT, mc.channels[1].raw, mc.channels[4].raw,
                    mc.channels[1].pre, mc.channels[4].pre, {}, {"srate": 1e5})
    f = io.BytesIO()
    an.save_npz(cap, f)                                # raw_v / raw_i layout, no raw_ch<n>
    old = rf.load(f.getvalue(), "old.npz")
    assert old.ch_list == [1, 4] and old.volts(1).tobytes() == mc.volts(1).tobytes()
    assert old.meta["srate"] == 1e5
    f = io.BytesIO()
    an.save_npz(an.from_arrays(1, 0.0, "npz", 2, 3, 0.0, DT, np.arange(50.0), np.arange(50.0) * 2), f)
    fl = rf.load(f.getvalue(), "floats.npz")           # v / i floats only
    assert fl.ch_list == [2, 3] and fl.source == "npz" and fl.volts(3)[10] == 20.0
    # and a file written by analysis.save_npz(channels=...) as the Scope view's Save RAW does
    f = io.BytesIO()
    an.save_npz(cap, f, channels={c: (mc.channels[c].raw, mc.channels[c].pre) for c in (1, 2, 4)})
    assert rf.load(f.getvalue(), "s.npz").ch_list == [1, 2, 4]


def test_float_only_files_round_trip():
    mc = rf.MultiCapture({1: rf.Channel(floats=np.array([1, 2, np.nan, 4], np.float32)),
                          3: rf.Channel(floats=np.array([5, 6, 7, 8], np.float32))},
                         4, 1e-3, 0.0, "csv", "f.csv", 0.0, 1, 3)
    back = rf.load(to_bytes(mc), "f.npz")
    assert back.ch_list == [1, 3] and np.array_equal(back.volts(1), mc.volts(1), equal_nan=True)
    assert (back.v_ch, back.i_ch) == (1, 3)
    cap = an.load_npz(io.BytesIO(to_bytes(mc)))
    assert cap.v_ch == 1 and cap.i_ch == 3


def test_app_csv_loads_every_channel_and_window_csv_is_refused():
    t = np.arange(50) * 1e-3 - 0.02
    lines = ["Channel,Sample,Raw,Volts,Time_s"]
    for ch, scale in ((1, 1.0), (2, 2.0), (4, 3.0)):
        for k in range(50):
            lines.append(f"CH{ch},{k},100,{scale * k:.6f},{t[k]:.11e}")
    mc = rf.load("\n".join(lines), "d.csv")
    assert mc.ch_list == [1, 2, 4] and mc.n == 50 and mc.source == "csv"
    assert mc.dt == pytest.approx(1e-3) and mc.t0 == pytest.approx(-0.02)
    assert mc.volts(4)[10] == pytest.approx(30.0)
    with pytest.raises(rf.RawFileError, match="window export"):
        rf.load("t_s,v,i,p\n0,1,2,2\n1,1,2,2\n", "w.csv")
    with pytest.raises(an.AnalysisError):
        rf.load("a,b\n1,2\n", "bad.csv")


@pytest.mark.parametrize("name,payload,match", [
    ("x.txt", b"x", "Unsupported"),
    ("x.npz", b"not a zip", "valid .npz"),
])
def test_bad_files_give_clear_errors(name, payload, match):
    with pytest.raises(rf.RawFileError, match=match):
        rf.load(payload, name)


def test_foreign_npz_is_rejected():
    buf = io.BytesIO()
    np.savez(buf, a=np.arange(3))
    with pytest.raises(rf.RawFileError, match="meta_json"):
        rf.load(buf.getvalue(), "foreign.npz")


def test_volts_are_lazy_and_can_be_released():
    mc = make()
    assert mc._volts == {}
    mc.volts(1)
    mc.volts(2)
    mc.release(keep={2})
    assert list(mc._volts) == [2]
    assert mc.volts(1).shape == (N,)                  # recomputed on demand
    with pytest.raises(rf.RawFileError, match="CH3"):
        mc.volts(3)


# --- envelope ---------------------------------------------------------------------------

@pytest.mark.parametrize("width", [10, 100, 777])
def test_envelope_per_lane_keeps_a_one_sample_spike_at_any_width(width):
    mc = make()
    env = rf.envelope(mc, mc.t_start, mc.t_end, width, [1, 2, 4], 1, 4)
    assert env["mode"] == "envelope" and env["width"] == width
    assert max(x for x in env["ch1_max"] if x is not None) == pytest.approx(9.0, abs=0.05)
    assert max(env["ch2_max"]) == pytest.approx(2.0, abs=0.02)
    assert min(env["ch2_min"]) == pytest.approx(0.0, abs=0.02)
    assert set(env) >= {"ch1_min", "ch2_min", "ch4_min", "p_min", "p_max"}
    assert max(env["p_max"]) == pytest.approx(9.0 * mc.volts(4)[7000], rel=0.02)
    assert all(len(env[k]) == width for k in env if k.endswith(("_min", "_max")))


def test_envelope_samples_mode_empty_and_lane_selection():
    mc = make()
    few = rf.envelope(mc, 0.0, 0.0005, 4000, [2], None, None)
    assert few["mode"] == "samples" and len(few["ch2"]) == few["n"] and "p" not in few and "ch1" not in few
    assert rf.envelope(mc, 5.0, 6.0, 100, [1], None, None)["mode"] == "empty"
    # clipped samples show as null gaps, never as inf
    full = rf.envelope(mc, mc.t0, mc.t0 + 3000 * DT, 4000, [4], None, None)
    assert full["mode"] == "samples" and full["ch4"][500] is None and full["ch4"][900] is None
    # the Power analysis envelope is unchanged by the shared bucketing helper
    cap = an.from_arrays(1, 0, "npz", 1, 4, mc.t0, DT, mc.volts(1), mc.volts(4))
    e_old = an.envelope(cap, cap.t_start, cap.t_end, 100)
    e_new = rf.envelope(mc, mc.t_start, mc.t_end, 100, [1, 4], 1, 4)
    assert e_old["v_min"] == e_new["ch1_min"] and e_old["i_max"] == e_new["ch4_max"]
    assert e_old["p_max"] == e_new["p_max"]


# --- statistics -------------------------------------------------------------------------

def test_channel_stats_match_numpy_and_ignore_clipped():
    mc = make()
    st = rf.channel_stats(mc, mc.t_start, mc.t_end, [1, 2, 4, 9])
    assert sorted(st) == [1, 2, 4]
    for ch in (1, 2, 4):
        v = mc.volts(ch).astype(np.float64)
        ok = v[np.isfinite(v)]
        d = st[ch]
        assert d["n_window"] == N and d["n_clipped"] == N - ok.size
        assert d["min"] == pytest.approx(ok.min()) and d["max"] == pytest.approx(ok.max())
        assert d["vpp"] == pytest.approx(ok.max() - ok.min())
        assert d["mean"] == pytest.approx(ok.mean()) and d["rms"] == pytest.approx(np.sqrt((ok ** 2).mean()))
    sub = rf.channel_stats(mc, 0.0, 0.05, [2])[2]      # a window
    a, b = an.window_indices(mc, 0.0, 0.05)
    assert sub["n_window"] == b - a + 1
    empty = rf.channel_stats(mc, 9.0, 9.5, [1])[1]
    assert empty["n_window"] == 0 and empty["mean"] is None


def test_power_block_equals_window_stats_of_the_same_pair():
    mc = make()
    cap = an.from_arrays(1, 0, "npz", 1, 4, mc.t0, DT, mc.volts(1), mc.volts(4))
    for win in ((mc.t_start, mc.t_end), (0.0, 0.1)):
        want = an.window_stats(cap, *win)
        got = rf.power_stats(mc, *win, 1, 4)
        assert got == want
    with pytest.raises(rf.RawFileError, match="CH3"):
        rf.power_stats(mc, 0, 1, 1, 3)


# --- gated measurements -------------------------------------------------------------------

def test_measurements_are_gated_to_the_window():
    mc = make()
    t_first = mc.t0 + 3050 * DT
    t_second = mc.t0 + 12150 * DT
    whole = rf.measure_window(mc, mc.t_start, mc.t_end, 2, ["PWIDth", "VMAX", "PEDGes"])
    assert whole["PWIDth"] == pytest.approx(100 * DT, rel=0.05) and whole["PEDGes"] == 2   # first complete pulse
    only_second = rf.measure_window(mc, t_second - 3000 * DT, t_second + 3000 * DT, 2, ["PWIDth", "PEDGes"])
    assert only_second["PWIDth"] == pytest.approx(300 * DT, rel=0.05) and only_second["PEDGes"] == 1
    only_first = rf.measure_window(mc, t_first - 1000 * DT, t_first + 1000 * DT, 2, ["PWIDth", "PEDGes"])
    assert only_first["PWIDth"] == pytest.approx(100 * DT, rel=0.05) and only_first["PEDGes"] == 1
    flat = rf.measure_window(mc, mc.t0 + 5000 * DT, mc.t0 + 6000 * DT, 2, ["PWIDth", "VPP"])
    assert flat["PWIDth"] is None and flat["VPP"] == pytest.approx(0.0, abs=0.02)
    pair = rf.measure_window(mc, mc.t_start, mc.t_end, 2, ["RDELay"], ch2=2)
    assert pair["RDELay"] == pytest.approx(0.0, abs=1e-12)
    assert rf.measure_window(mc, 9.0, 9.5, 1, ["VPP"]) == {"VPP": None}


def test_measurement_window_limit(monkeypatch):
    monkeypatch.setattr(rf, "MAX_MEASURE_SAMPLES", 1000)
    with pytest.raises(an.WindowTooLarge, match="Narrow"):
        rf.measure_window(make(), 0.0, 0.1, 1, ["VPP"])


# --- CSV --------------------------------------------------------------------------------

def test_csv_export_rows_columns_and_guard(monkeypatch):
    mc = make()
    text = "".join(rf.export_csv_iter(mc, 0.0, 0.001, [1, 4], (1, 4)))
    lines = text.strip().split("\n")
    assert lines[0] == "t_s,ch1_V,ch4_A,p_W"
    a, b = an.window_indices(mc, 0.0, 0.001)
    assert len(lines) - 1 == b - a + 1
    row = lines[1].split(",")
    assert float(row[0]) == pytest.approx(mc.t0 + a * DT) and float(row[1]) == pytest.approx(3.0, abs=0.03)
    # clipped samples are blank cells
    clipped = "".join(rf.export_csv_iter(mc, mc.t0 + 495 * DT, mc.t0 + 525 * DT, [4])).split("\n")
    assert any(r.endswith(",") for r in clipped)
    monkeypatch.setattr(an, "MAX_CSV_EXPORT", 1000)
    with pytest.raises(an.WindowTooLarge, match="limited"):
        list(rf.export_csv_iter(mc, mc.t_start, mc.t_end, [1]))
    forced = list(rf.export_csv_iter(mc, mc.t_start, mc.t_end, [1], force=True))
    assert "".join(forced).count("\n") == N + 1
    dec = "".join(rf.export_csv_iter(mc, mc.t_start, mc.t_end, [1], step=40)).count("\n")
    assert dec == N // 40 + 1 and N // 40 <= 1000                        # decimated rows fit the guard


# --- review findings -----------------------------------------------------------------------

def test_scope_params_survive_open_and_save_again():
    mc = make()
    cap = an._build(3, 5.0, "raw", 1, 4, -0.1, DT, mc.channels[1].raw, mc.channels[4].raw,
                    mc.channels[1].pre, mc.channels[4].pre, {"VAVG,CHAN1": 22.7, "FREQuency,CHAN2": None}, {})
    f = io.BytesIO()
    an.save_npz(cap, f, channels={c: (mc.channels[c].raw, mc.channels[c].pre) for c in (1, 2, 4)})
    opened = rf.load(f.getvalue(), "a.npz")
    assert opened.scope_params == {"VAVG,CHAN1": 22.7, "FREQuency,CHAN2": None}
    again = io.BytesIO()
    rf.save_npz(opened, again)
    assert an.load_npz(io.BytesIO(again.getvalue())).scope_params == {"VAVG,CHAN1": 22.7, "FREQuency,CHAN2": None}


def test_two_channels_are_not_a_pair_unless_the_file_says_so():
    mc = make()
    mc.channels = {1: mc.channels[1], 2: mc.channels[2]}
    mc.v_ch = mc.i_ch = None
    back = rf.load(to_bytes(mc), "x.npz")
    assert (back.v_ch, back.i_ch) == (None, None)
    assert an.load_npz(io.BytesIO(to_bytes(mc))).v_ch == 1               # analysis still needs two channels
    mc.v_ch, mc.i_ch = 2, 1
    assert (rf.load(to_bytes(mc), "x.npz").v_ch, rf.load(to_bytes(mc), "x.npz").i_ch) == (2, 1)
    mc.v_ch, mc.i_ch = 1, 4                                               # a pair naming a channel that is not there
    assert rf.load(to_bytes(mc), "x.npz").v_ch is None


def _npz_with(meta_changes=None, drop=(), **arrays):
    mc = make()
    good = json.loads(str(np.load(io.BytesIO(to_bytes(mc)))["meta_json"]))
    good.update(meta_changes or {})
    base = {f"raw_ch{c}": mc.channels[c].raw for c in (1, 2, 4) if f"raw_ch{c}" not in drop}
    base.update(arrays)
    buf = io.BytesIO()
    np.savez(buf, meta_json=np.array(json.dumps(good)), **base)
    return buf.getvalue()


@pytest.mark.parametrize("what,payload,match", [
    ("0-d array", lambda: _npz_with(raw_ch1=np.array(5, dtype=np.uint8)), "one-dimensional"),
    ("2-d array", lambda: _npz_with(raw_ch1=np.zeros((4, 4), np.uint8)), "one-dimensional"),
    ("float bytes", lambda: _npz_with(raw_ch1=np.zeros(9)), "bytes"),
    ("channels as a list", lambda: _npz_with({"channels": [1, 2]}), "object"),
    ("channel 9", lambda: _npz_with({"channels": {"9": {}}}), "outside"),
    ("channel 0", lambda: _npz_with({"channels": {"0": {}}}), "outside"),
    ("channel 01", lambda: _npz_with({"channels": {"01": {}}}), "outside"),
    ("channel text", lambda: _npz_with({"channels": {"x": {}}}), "Bad channel"),
    ("text preamble field", lambda: _npz_with({"channels": {"1": {"fmt": 0, "typ": 2, "points": 9, "count": 1, "xinc": 1, "xorig": 0, "xref": 0, "yinc": "a", "yorig": 0, "yref": 0}}}), "finite number"),
    ("preamble missing fields", lambda: _npz_with({"channels": {"1": {"fmt": 0}}}), "Malformed preamble"),
    ("preamble not an object", lambda: _npz_with({"channels": {"1": 5}}), "not an object"),
    ("dt infinite", lambda: _npz_with({"dt": float("inf")}), "dt"),
    ("dt nan", lambda: _npz_with({"dt": float("nan")}), "dt"),
    ("dt text", lambda: _npz_with({"dt": "x"}), "dt"),
    ("dt zero", lambda: _npz_with({"dt": 0}), "usable"),
    ("t0 infinite", lambda: _npz_with({"t0": float("-inf")}), "t0"),
    ("version", lambda: _npz_with({"version": 99}), "version"),
    ("meta not json", lambda: (lambda b: (np.savez(b, meta_json=np.array("{{")), b.getvalue())[1])(io.BytesIO()), "metadata"),
    ("one sample", lambda: _npz_with(raw_ch1=np.zeros(1, np.uint8), raw_ch2=np.zeros(1, np.uint8), raw_ch4=np.zeros(1, np.uint8)), "usable"),
])
def test_malformed_npz_is_a_rawfile_error(what, payload, match):
    with pytest.raises(rf.RawFileError, match=match):
        rf.load(payload(), "bad.npz")


def test_npz_size_limit_reads_only_the_directory(monkeypatch):
    zeros = io.BytesIO()
    np.savez_compressed(zeros, meta_json=np.array("{}"), raw_ch1=np.zeros(3_000_000, np.uint8))
    assert len(zeros.getvalue()) < 20_000                                   # a few KB claim 3 MB
    monkeypatch.setattr(an, "MAX_NPZ_UNPACKED", 1_000_000)
    with pytest.raises(rf.RawFileError, match="unpack"):
        rf.load(zeros.getvalue(), "z.npz")
    with pytest.raises(an.AnalysisError, match="unpack"):
        an.load_npz(io.BytesIO(zeros.getvalue()))
    monkeypatch.setattr(an, "MAX_NPZ_UNPACKED", 500_000_000)
    with pytest.raises(rf.RawFileError, match="version|meta"):              # past the size check, fails later
        rf.load(zeros.getvalue(), "z.npz")
