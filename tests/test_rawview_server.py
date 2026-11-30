"""The RAW viewer end to end (FastAPI + WebSocket against the fake scope)."""

import io
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

import server.app as appmod
from rigol import analysis as an
from rigol import rawfile as rf
from tests.test_rawfile import make, to_bytes
from tests.test_server import drain_initial, recv_until, settle


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(appmod, "USE_FAKE", True)
    monkeypatch.setattr(appmod, "FAKE_PORT", 0)
    monkeypatch.setattr(appmod, "FAKE_WAIT", (0.05, 0.1))
    monkeypatch.setattr(appmod, "FAKE_THROUGHPUT", None)
    monkeypatch.setattr(appmod, "FAKE_MEAS_DELAY", 0.0)
    with TestClient(appmod.app) as c:
        yield c


def test_a_new_connection_gets_the_viewer_state(client):
    with client.websocket_connect("/ws") as ws:
        types = []
        for _ in range(4):
            types.append(json.loads(ws.receive_text())["type"])
        assert types == ["state", "acq_state", "analysis_state", "rawview_state"]


def test_import_then_stats_envelope_over_the_websocket(client):
    data = to_bytes(make())
    with client.websocket_connect("/ws") as ws:
        for _ in range(4):
            ws.receive_text()
        got = []
        r = client.post("/rawview/import", params={"name": "synthetic.npz"}, content=data)
        assert r.status_code == 200 and r.json()["meta"]["channels"] == [1, 2, 4]
        meta = recv_until(ws, lambda m: m.get("type") == "rawview_meta", collect=got)["data"]
        state = recv_until(ws, lambda m: m.get("type") == "rawview_state", collect=got)["data"]
        assert meta["n"] == 20_000 and meta["name"] == "synthetic.npz" and meta["rev"] == 1
        assert state["visible"] == [1, 2, 4] and (state["v_ch"], state["i_ch"]) == (1, 4) and state["has_file"]

        ws.send_text(json.dumps({"type": "rawview_window", "req": 5, "t0": meta["t_start"], "t1": meta["t_end"]}))
        st = recv_until(ws, lambda m: m.get("type") == "rawview_stats")["data"]
        assert st["req"] == 5 and st["rev"] == 1
        s = st["stats"]
        assert sorted(map(int, s["channels"])) == [1, 2, 4] and s["n_window"] == 20_000
        assert s["channels"]["1"]["max"] == pytest.approx(9.0, abs=0.1)
        assert s["channels"]["4"]["n_clipped"] == 21
        want = rf.power_stats(rf.load(data, "x.npz"), meta["t_start"], meta["t_end"], 1, 4)
        assert s["power"]["p_avg"] == pytest.approx(want["p_avg"])

        ws.send_text(json.dumps({"type": "rawview_view", "req": 6, "t0": meta["t_start"],
                                 "t1": meta["t_end"], "width": 200}))
        env = recv_until(ws, lambda m: m.get("type") == "rawview_envelope")["data"]
        assert env["req"] == 6 and env["env"]["mode"] == "envelope" and "ch2_max" in env["env"] and "p_max" in env["env"]

        # visible lanes and V/I selection follow the config; the envelope only carries what is shown
        ws.send_text(json.dumps({"type": "rawview_config", "visible": [2], "v_ch": None, "i_ch": None}))
        state = recv_until(ws, lambda m: m.get("type") == "rawview_state")["data"]
        assert state["visible"] == [2] and state["v_ch"] is None
        ws.send_text(json.dumps({"type": "rawview_view", "req": 7, "t0": meta["t_start"],
                                 "t1": meta["t_end"], "width": 100}))
        env = recv_until(ws, lambda m: m.get("type") == "rawview_envelope")["data"]["env"]
        assert "ch2_min" in env and "ch1_min" not in env and "p_min" not in env
        ws.send_text(json.dumps({"type": "rawview_window", "req": 8, "t0": meta["t_start"], "t1": meta["t_end"]}))
        st = recv_until(ws, lambda m: m.get("type") == "rawview_stats")["data"]["stats"]
        assert list(st["channels"]) == ["2"] and st["power"] is None

        # gated measurements on the A-B window of the visible channels
        specs = ["PWIDth,CHAN2", "VPP,CHAN2", "bad;spec", "VPP,CHAN9", "VPP,CHAN3"]
        ws.send_text(json.dumps({"type": "rawview_config", "meas": specs}))
        state = recv_until(ws, lambda m: m.get("type") == "rawview_state")["data"]
        assert state["meas"] == ["PWIDth,CHAN2", "VPP,CHAN2", "VPP,CHAN3"]
        t_second = meta["t_start"] + 12150 * 1e-5
        ws.send_text(json.dumps({"type": "rawview_window", "req": 9, "t0": t_second - 0.03, "t1": t_second + 0.03}))
        st = recv_until(ws, lambda m: m.get("type") == "rawview_stats")["data"]["stats"]
        assert st["measure"]["PWIDth,CHAN2"] == pytest.approx(300e-5, rel=0.05)
        assert st["measure"]["VPP,CHAN3"] is None                       # not in the file


def test_opening_a_file_does_not_touch_power_analysis_and_capture_keeps_working(client):
    with client.websocket_connect("/ws") as ws:
        drain_initial(ws)
        ws.send_text(json.dumps({"type": "acq", "cmd": "single"}))
        meta = recv_until(ws, lambda m: m.get("type") == "analysis_meta")["data"]
        before = appmod._analysis.current
        assert before is not None and meta["source"] == "screen"
        assert client.post("/rawview/import", params={"name": "s.npz"}, content=to_bytes(make())).status_code == 200
        assert appmod._analysis.current is before and appmod._analysis.rev == 1
        assert appmod._rawview.current.name == "s.npz"
        # a new capture still reaches Power analysis while the file stays open
        recv_until(ws, lambda m: m.get("type") == "acq_state" and not m["data"]["armed"])
        ws.send_text(json.dumps({"type": "acq", "cmd": "single"}))
        meta2 = recv_until(ws, lambda m: m.get("type") == "analysis_meta" and m["data"]["id"] == 2)["data"]
        assert meta2["source"] == "screen" and appmod._rawview.current.name == "s.npz"
        assert appmod._rawview.rev == 1


def test_open_the_last_save_raw_without_an_upload(client):
    assert client.post("/rawview/from-dump").status_code == 404           # nothing saved yet
    with client.websocket_connect("/ws") as ws:
        drain_initial(ws)
        ws.send_text(json.dumps({"type": "control", "cmd": "set_channel_display", "args": {"ch": 2, "on": True}}))
        ws.send_text(json.dumps({"type": "acq", "cmd": "single"}))
        recv_until(ws, lambda m: m.get("type") == "capture")
        recv_until(ws, lambda m: m.get("type") == "acq_state" and not m["data"]["armed"]
                   and m["data"]["trig_status"] == "STOP")
        ws.send_text(json.dumps({"type": "raw_save"}))
        done = recv_until(ws, lambda m: m.get("type") == "raw_dump_done")["data"]
        assert client.post("/rawview/from-dump", params={"id": done["id"] + 1}).status_code == 409
        r = client.post("/rawview/from-dump", params={"id": done["id"]})
        assert r.status_code == 200
        meta = r.json()["meta"]
        assert meta["channels"] == [1, 2, 4] and meta["n"] == done["n"] and meta["source"] == "raw"
        recv_until(ws, lambda m: m.get("type") == "rawview_meta")
        mc = appmod._rawview.current
        fake = appmod._fake
        for ch in (1, 2, 4):
            assert np.array_equal(mc.channels[ch].raw, fake.expected_raw(ch, raw=True))
        # saving from the viewer gives a file that Power analysis opens too
        out = client.get("/rawview/export.npz", params={"rev": meta["rev"]})
        assert out.status_code == 200
        assert rf.load(out.content, "o.npz").ch_list == [1, 2, 4]
        assert an.load_npz(io.BytesIO(out.content)).n == done["n"]


def test_export_endpoints_and_their_guards(client, monkeypatch):
    assert client.get("/rawview/export.npz").status_code == 404
    assert client.get("/rawview/export.csv").status_code == 404
    assert client.post("/rawview/import", params={"name": "x.npz"}, content=b"").status_code == 400
    assert client.post("/rawview/import", params={"name": "x.npz"}, content=b"junk").status_code == 400
    assert client.post("/rawview/import", params={"name": "x.dat"}, content=b"junk").status_code == 400
    data = to_bytes(make())
    r = client.post("/rawview/import", params={"name": "mine.npz"}, content=data)
    rev = r.json()["meta"]["rev"]
    assert client.get("/rawview/export.npz", params={"rev": rev + 1}).status_code == 409
    npz = client.get("/rawview/export.npz", params={"rev": rev})
    assert npz.content[:2] == b"PK" and 'filename="mine.npz"' in npz.headers["content-disposition"]
    back = rf.load(npz.content, "b.npz")                   # bit-exact
    assert back.channels[2].raw.tobytes() == make().channels[2].raw.tobytes()
    csv = client.get("/rawview/export.csv", params={"t0": 0.0, "t1": 0.0005, "rev": rev, "vi": "1,4"})
    lines = csv.text.strip().split("\n")
    assert lines[0] == "t_s,ch1_V,ch2_V,ch4_A,p_W" and 40 < len(lines) < 60
    assert client.get("/rawview/export.csv", params={"rev": rev + 5}).status_code == 409
    plain = client.get("/rawview/export.csv", params={"t0": 0.0, "t1": 0.0001, "ch": "2"})
    assert plain.text.splitlines()[0] == "t_s,ch2_V"                       # no pair given: all volts, no p column
    for bad in ({"ch": "x"}, {"vi": "1"}, {"vi": "1,1"}, {"vi": "1,3"}):
        assert client.get("/rawview/export.csv", params=bad).status_code == 400
    assert client.get("/rawview/export.csv", params={"t0": "nan"}).status_code == 400
    monkeypatch.setattr(an, "MAX_CSV_EXPORT", 500)
    big = client.get("/rawview/export.csv", params={"rev": rev})
    assert big.status_code == 413 and "limited" in big.json()["error"]


def test_the_app_csv_export_opens_in_the_viewer(client):
    text = ["Channel,Sample,Raw,Volts,Time_s"]
    for ch in (1, 2):
        for k in range(100):
            text.append(f"CH{ch},{k},100,{k * ch / 10:.6f},{k * 1e-3 - 0.05:.11e}")
    r = client.post("/rawview/import", params={"name": "data.csv"}, content="\n".join(text).encode())
    assert r.status_code == 200 and r.json()["meta"]["source"] == "csv" and r.json()["meta"]["channels"] == [1, 2]
    assert client.get("/rawview/export.npz").status_code == 200


# --- findings of the independent review ------------------------------------------------------

def _two_channel_file(ch=(1, 2), pair="auto"):
    mc = make()
    mc.channels = {c: mc.channels[c] for c in ch}
    mc.v_ch, mc.i_ch = (None, None) if pair is None else pair if pair != "auto" else (ch[0], ch[1])
    return to_bytes(mc)


def test_a_ch1_ch2_save_raw_is_not_a_power_measurement(client):
    """Two channels do not make a V/I pair: all volts, no P lane, no power block, volts in the CSV."""
    with client.websocket_connect("/ws") as ws:
        drain_initial(ws)
        ws.send_text(json.dumps({"type": "acq", "cmd": "single"}))
        recv_until(ws, lambda m: m.get("type") == "capture")
        recv_until(ws, lambda m: m.get("type") == "acq_state" and not m["data"]["armed"]
                   and m["data"]["trig_status"] == "STOP")
        appmod._analysis.v_ch, appmod._analysis.i_ch = 1, 3          # the Power analysis pair: CH3 is not in the read
        ws.send_text(json.dumps({"type": "control", "cmd": "set_channel_display", "args": {"ch": 2, "on": True}}))
        ws.send_text(json.dumps({"type": "control", "cmd": "set_channel_display", "args": {"ch": 4, "on": False}}))
        recv_until(ws, lambda m: m.get("type") == "state")
        ws.send_text(json.dumps({"type": "acq", "cmd": "single"}))
        recv_until(ws, lambda m: m.get("type") == "acq_state" and m["data"]["armed"])
        recv_until(ws, lambda m: m.get("type") == "acq_state" and not m["data"]["armed"]
                   and m["data"]["trig_status"] == "STOP")
        ws.send_text(json.dumps({"type": "raw_save"}))
        done = recv_until(ws, lambda m: m.get("type") == "raw_dump_done")["data"]
        assert done["channels"] == [1, 2]
        f = client.get("/scope/raw.npz", params={"id": done["id"]})
        assert json.loads(str(np.load(io.BytesIO(f.content))["meta_json"]))["pair"] is None
        assert rf.load(f.content, "f.npz").v_ch is None
        r = client.post("/rawview/from-dump", params={"id": done["id"]})
        assert r.status_code == 200 and r.json()["meta"]["v_ch"] is None and r.json()["meta"]["i_ch"] is None
        state = recv_until(ws, lambda m: m.get("type") == "rawview_state")["data"]
        assert state["v_ch"] is None and state["i_ch"] is None and state["visible"] == [1, 2]
        ws.send_text(json.dumps({"type": "rawview_window", "req": 1, "t0": -1, "t1": 1}))
        st = recv_until(ws, lambda m: m.get("type") == "rawview_stats")["data"]["stats"]
        assert st["power"] is None
        ws.send_text(json.dumps({"type": "rawview_view", "req": 2, "t0": -1, "t1": 1, "width": 50}))
        env = recv_until(ws, lambda m: m.get("type") == "rawview_envelope")["data"]["env"]
        assert "p_min" not in env
        csv = client.get("/rawview/export.csv", params={"t0": 0, "t1": 1e-4})
        assert csv.text.splitlines()[0] == "t_s,ch1_V,ch2_V"
        # when both Power analysis channels are in the read, they are preselected
        appmod._analysis.v_ch, appmod._analysis.i_ch = 2, 1
        ws.send_text(json.dumps({"type": "raw_save"}))
        done = recv_until(ws, lambda m: m.get("type") == "raw_dump_done")["data"]
        r = client.post("/rawview/from-dump", params={"id": done["id"]})
        assert (r.json()["meta"]["v_ch"], r.json()["meta"]["i_ch"]) == (2, 1)
        assert json.loads(str(np.load(io.BytesIO(client.get("/scope/raw.npz").content))["meta_json"]))["pair"] == [2, 1]


def test_old_files_keep_their_pair_and_new_files_without_one_have_none(client):
    r = client.post("/rawview/import", params={"name": "a.npz"}, content=_two_channel_file((1, 2), pair=(1, 2)))
    assert (r.json()["meta"]["v_ch"], r.json()["meta"]["i_ch"]) == (1, 2)
    r = client.post("/rawview/import", params={"name": "b.npz"}, content=_two_channel_file((1, 2), pair=None))
    assert r.json()["meta"]["v_ch"] is None
    csv = rf.load(_two_channel_file((1, 2), pair=None), "x.npz")
    assert list(rf.export_csv_iter(csv, csv.t_start, csv.t_start + 1e-4, [1, 2], None))[0] == "t_s,ch1_V,ch2_V\n"


def test_each_tab_has_its_own_lanes_pair_and_measurements(client):
    data = to_bytes(make())
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        for w in (a, b):
            for _ in range(4):
                w.receive_text()
        client.post("/rawview/import", params={"name": "s.npz"}, content=data)
        meta = recv_until(a, lambda m: m.get("type") == "rawview_meta")["data"]
        recv_until(a, lambda m: m.get("type") == "rawview_state")
        recv_until(b, lambda m: m.get("type") == "rawview_meta")
        recv_until(b, lambda m: m.get("type") == "rawview_state")
        a.send_text(json.dumps({"type": "rawview_config", "visible": [1], "v_ch": None, "i_ch": None,
                                "meas": ["VPP,CHAN1"]}))
        sa = recv_until(a, lambda m: m.get("type") == "rawview_state")["data"]
        b.send_text(json.dumps({"type": "rawview_config", "meas": ["VMAX,CHAN2", "PWIDth,CHAN2"], "i_threshold": 3}))
        sb = recv_until(b, lambda m: m.get("type") == "rawview_state")["data"]
        assert sa["visible"] == [1] and sa["v_ch"] is None and sa["meas"] == ["VPP,CHAN1"]
        assert sb["visible"] == [1, 2, 4] and (sb["v_ch"], sb["i_ch"]) == (1, 4)       # B kept its own view
        assert sb["meas"] == ["VMAX,CHAN2", "PWIDth,CHAN2"] and sb["i_threshold"] == 3.0
        for w, spec, other, only in ((a, "VPP,CHAN1", "VMAX,CHAN2", ["1"]), (b, "VMAX,CHAN2", "VPP,CHAN1", ["1", "2", "4"])):
            w.send_text(json.dumps({"type": "rawview_window", "req": 1, "t0": meta["t_start"], "t1": meta["t_end"]}))
            st = recv_until(w, lambda m: m.get("type") == "rawview_stats")["data"]["stats"]
            assert list(st["channels"]) == only and spec in st["measure"] and other not in st["measure"]


def test_malformed_uploads_are_a_400_not_a_500(client):
    import zipfile
    cases = {}
    mc = make()
    good = json.loads(str(np.load(io.BytesIO(to_bytes(mc)))["meta_json"]))

    def npz(meta=None, **arrays):
        m = dict(good)
        m.update(meta or {})
        buf = io.BytesIO()
        base = {f"raw_ch{c}": mc.channels[c].raw for c in (1, 2, 4)}
        base.update(arrays)
        np.savez(buf, meta_json=np.array(json.dumps(m)), **base)
        return buf.getvalue()

    cases["0-d array"] = npz(raw_ch1=np.array(5, dtype=np.uint8))
    cases["2-d array"] = npz(raw_ch1=np.zeros((10, 10), dtype=np.uint8))
    cases["channels as list"] = npz({"channels": [1, 2]})
    cases["channel 9"] = npz({"channels": {"9": good["channels"]["1"]}}, raw_ch9=mc.channels[1].raw)
    cases["channel 0"] = npz({"channels": {"0": good["channels"]["1"]}}, raw_ch0=mc.channels[1].raw)
    cases["text preamble"] = npz({"channels": {"1": dict(good["channels"]["1"], yinc="x")}})
    cases["preamble not an object"] = npz({"channels": {"1": 5}})
    cases["float raw"] = npz(raw_ch1=np.zeros(10, dtype=np.float64))
    cases["dt inf"] = npz({"dt": 1e999})
    cases["dt text"] = npz({"dt": "a"})
    cases["dt zero"] = npz({"dt": 0})
    cases["t0 nan"] = npz({"t0": float("nan")})
    for name, payload in cases.items():
        try:
            r = client.post("/rawview/import", params={"name": "x.npz"}, content=payload)
        except ValueError as exc:
            raise AssertionError(f"{name}: {exc}") from exc
        assert r.status_code == 400, (name, r.status_code, r.text[:200])
        assert r.json()["ok"] is False
    assert appmod._rawview.current is None                       # none of them replaced anything
    # and the same through the Power analysis importer where it shares the checks
    assert client.post("/analysis/import", params={"name": "x.npz"}, content=cases["dt inf"]).status_code == 400


def test_an_npz_that_unpacks_to_too_much_is_refused_by_both_importers(client, monkeypatch):
    monkeypatch.setattr(an, "MAX_NPZ_UNPACKED", 30_000)
    big = to_bytes(make())                                        # 3 x 20 kB raw arrays compress to far less
    assert len(big) < 30_000
    r = client.post("/rawview/import", params={"name": "big.npz"}, content=big)
    assert r.status_code == 400 and "unpack" in r.json()["error"]
    r = client.post("/analysis/import", params={"name": "big.npz"}, content=big)
    assert r.status_code == 400 and "unpack" in r.json()["error"]
    monkeypatch.setattr(an, "MAX_NPZ_UNPACKED", 10_000_000)
    assert client.post("/rawview/import", params={"name": "big.npz"}, content=big).status_code == 200


def test_save_raw_does_not_block_the_tab_and_only_the_requesting_tab_is_named(client):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        drain_initial(a)
        drain_initial(b)
        a.send_text(json.dumps({"type": "acq", "cmd": "single"}))
        recv_until(a, lambda m: m.get("type") == "capture")
        recv_until(a, lambda m: m.get("type") == "acq_state" and not m["data"]["armed"] and m["data"]["trig_status"] == "STOP")
        appmod._fake.throughput = 4e6                                # a read that takes a moment
        a.send_text(json.dumps({"type": "raw_save", "req": "tab-a-1"}))
        a.send_text(json.dumps({"type": "scpi", "cmd": "*IDN?"}))     # answered while the read is still running
        got = []
        recv_until(a, lambda m: m.get("type") == "scpi_response", collect=got)
        assert not any(isinstance(m, dict) and m.get("type") == "raw_dump_done" for m in got)
        done_a = recv_until(a, lambda m: m.get("type") == "raw_dump_done")["data"]
        done_b = recv_until(b, lambda m: m.get("type") == "raw_dump_done")["data"]
        assert done_a["req"] == "tab-a-1" and done_b["req"] == "tab-a-1"      # b sees whose it is, and can ignore it


def test_save_raw_refusals_echo_the_request_id(client):
    with client.websocket_connect("/ws") as ws:
        drain_initial(ws)
        ws.send_text(json.dumps({"type": "acq", "cmd": "free"}))
        settle(ws)
        ws.send_text(json.dumps({"type": "raw_save", "req": 77}))
        end = recv_until(ws, lambda m: m.get("type") == "raw_dump_end")["data"]
        assert end == {"ok": False, "req": 77}


def test_csv_and_npz_exports_follow_the_asking_tabs_own_selection(client):
    data = to_bytes(make())                                        # CH1, CH2, CH4 with the pair (1, 4)
    with client.websocket_connect("/ws") as ws, client.websocket_connect("/ws") as other:
        for w in (ws, other):
            for _ in range(4):
                w.receive_text()
        client.post("/rawview/import", params={"name": "s.npz"}, content=data)
        recv_until(ws, lambda m: m.get("type") == "rawview_meta")
        st = recv_until(ws, lambda m: m.get("type") == "rawview_state")["data"]
        tab = st["tab"]
        assert tab and len(tab) >= 16
        other_tab = recv_until(other, lambda m: m.get("type") == "rawview_state")["data"]["tab"]
        assert other_tab != tab
        rev = st["rev"]
        t = {"t0": 0.0, "t1": 1e-4, "rev": rev}
        # untouched tab: every channel it shows, with the pair it was given
        assert client.get("/rawview/export.csv", params={**t, "tab": tab}).text.splitlines()[0] == "t_s,ch1_V,ch2_V,ch4_A,p_W"
        ws.send_text(json.dumps({"type": "rawview_config", "visible": [2, 4], "v_ch": None, "i_ch": None}))
        recv_until(ws, lambda m: m.get("type") == "rawview_state")
        assert client.get("/rawview/export.csv", params={**t, "tab": tab}).text.splitlines()[0] == "t_s,ch2_V,ch4_V"
        ws.send_text(json.dumps({"type": "rawview_config", "visible": [1, 2], "v_ch": 2, "i_ch": 1}))
        recv_until(ws, lambda m: m.get("type") == "rawview_state")
        assert client.get("/rawview/export.csv", params={**t, "tab": tab}).text.splitlines()[0] == "t_s,ch1_A,ch2_V,p_W"
        # the other tab keeps its own: all channels with the file's pair
        assert client.get("/rawview/export.csv", params={**t, "tab": other_tab}).text.splitlines()[0] == "t_s,ch1_V,ch2_V,ch4_A,p_W"
        # an explicit query still wins, and an unknown tab falls back to every channel in volts
        assert client.get("/rawview/export.csv", params={**t, "tab": tab, "ch": "1,4", "vi": "1,4"}).text.splitlines()[0] == "t_s,ch1_V,ch4_A,p_W"
        assert client.get("/rawview/export.csv", params={**t, "tab": "nope"}).text.splitlines()[0] == "t_s,ch1_V,ch2_V,ch4_V"
        # the .npz records the asking tab's pair (2 = V, 1 = I), the other tab's is the file's (1, 4)
        mine = rf.load(client.get("/rawview/export.npz", params={"rev": rev, "tab": tab}).content, "a.npz")
        assert (mine.v_ch, mine.i_ch) == (2, 1) and mine.ch_list == [1, 2, 4]
        theirs = rf.load(client.get("/rawview/export.npz", params={"rev": rev, "tab": other_tab}).content, "b.npz")
        assert (theirs.v_ch, theirs.i_ch) == (1, 4)
        ws.send_text(json.dumps({"type": "rawview_config", "v_ch": None, "i_ch": None}))
        recv_until(ws, lambda m: m.get("type") == "rawview_state")
        none = rf.load(client.get("/rawview/export.npz", params={"rev": rev, "tab": tab}).content, "c.npz")
        assert (none.v_ch, none.i_ch) == (None, None)
        assert an.load_npz(io.BytesIO(client.get("/rawview/export.npz", params={"rev": rev, "tab": tab}).content)).n == 20_000


def test_csv_export_rules_for_hidden_channels_and_an_empty_selection(client):
    data = to_bytes(make())                                        # CH1, CH2, CH4 with the pair (1, 4)
    with client.websocket_connect("/ws") as ws:
        for _ in range(4):
            ws.receive_text()
        client.post("/rawview/import", params={"name": "s.npz"}, content=data)
        recv_until(ws, lambda m: m.get("type") == "rawview_meta")
        st = recv_until(ws, lambda m: m.get("type") == "rawview_state")["data"]
        tab, rev = st["tab"], st["rev"]
        q = {"t0": 0.0, "t1": 1e-4, "rev": rev, "tab": tab}
        # the tab hides CH4, the I channel of its pair: the p column is left out (it needs both V and I columns)
        ws.send_text(json.dumps({"type": "rawview_config", "visible": [1, 2]}))
        recv_until(ws, lambda m: m.get("type") == "rawview_state")
        assert client.get("/rawview/export.csv", params=q).text.splitlines()[0] == "t_s,ch1_V,ch2_V"
        # with both V and I shown, p_W comes back
        ws.send_text(json.dumps({"type": "rawview_config", "visible": [1, 4]}))
        recv_until(ws, lambda m: m.get("type") == "rawview_state")
        assert client.get("/rawview/export.csv", params=q).text.splitlines()[0] == "t_s,ch1_V,ch4_A,p_W"
        # no channel shown: refused, not silently every channel
        ws.send_text(json.dumps({"type": "rawview_config", "visible": []}))
        recv_until(ws, lambda m: m.get("type") == "rawview_state")
        r = client.get("/rawview/export.csv", params=q)
        assert r.status_code == 400 and "No channel is shown" in r.json()["error"]
        # an explicit request that contradicts itself is refused too
        r = client.get("/rawview/export.csv", params={"t0": 0, "t1": 1e-4, "ch": "1,2", "vi": "1,4"})
        assert r.status_code == 400 and "also exported" in r.json()["error"]
        assert client.get("/rawview/export.csv", params={"t0": 0, "t1": 1e-4, "ch": "7"}).status_code == 400
