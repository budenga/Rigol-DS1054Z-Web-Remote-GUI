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
    csv = client.get("/rawview/export.csv", params={"t0": 0.0, "t1": 0.0005, "rev": rev})
    lines = csv.text.strip().split("\n")
    assert lines[0] == "t_s,ch1_V,ch2_V,ch4_A,p_W" and 40 < len(lines) < 60
    assert client.get("/rawview/export.csv", params={"rev": rev + 5}).status_code == 409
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
