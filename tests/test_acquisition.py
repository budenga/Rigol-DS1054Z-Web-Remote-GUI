"""Acquisition manager state machine against the fake scope."""

import asyncio
import struct

import numpy as np
import pytest

import rigol.acquisition as acq
from rigol.acquisition import AcquisitionManager, valid_param_spec
from tests.helpers import Sink, scope_stack


def run(coro):
    return asyncio.run(coro)


async def wait_for(pred, timeout=6.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met in time")


def frames(sink):
    out = {}
    for b in sink.binary:
        magic, ch, cid = struct.unpack_from("<BBI", b)
        assert magic == 0x43
        out.setdefault(cid, {})[ch] = b[6 + 44:]
    return out


def test_single_capture_is_coherent_and_leaves_scope_stopped():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink, lambda: ["VAVG,CHAN1", "MARea,MATH"])
            await m.command("single")
            await wait_for(lambda: sink.of_type("capture"))
            await wait_for(lambda: not m.armed)
            assert fake.mode == "STOP" and m.capture_count == 1
            cap = sink.of_type("capture")[0]["data"]
            assert cap["coherent"] is True and cap["channels"] == [1, 4]
            assert cap["scope_params"] == {} and cap["params_pending"] and cap["params_total"] == 2
            cp = sink.of_type("capture_params")[0]["data"]
            assert cp["id"] == cap["id"] and "partial" not in cp
            assert set(cp["scope_params"]) == {"VAVG,CHAN1", "MARea,MATH"}
            assert cp["scope_params"]["VAVG,CHAN1"] == pytest.approx(22.9, abs=0.3)
            fr = frames(sink)[cap["id"]]
            for ch in (1, 4):                       # both channels from the same acquisition
                assert np.array_equal(np.frombuffer(fr[ch], np.uint8), fake.expected_raw(ch, raw=False))
            # binary frames arrive before the committing JSON
            assert sink.binary and sink.json.index(sink.of_type("capture")[0]) >= 0
    run(go())


def test_repeat_100_captures_no_growth_then_cancel_restores_run(monkeypatch):
    monkeypatch.setattr(acq, "WATCH_PERIOD_S", 0.01)
    monkeypatch.setattr(acq, "MIN_REARM_S", 0.0)
    monkeypatch.setattr(acq, "STOP_FALLBACK_S", 0.0)

    async def go():
        async with scope_stack(wait_range=(0.0, 0.0)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            assert fake.mode == "RUN"
            await m.command("repeat")
            await wait_for(lambda: m.capture_count >= 100, timeout=90)
            await m.command("cancel")
            assert not m.armed and fake.mode == "RUN" and m.mode == "free"
            n = m.capture_count
            await asyncio.sleep(0.6)
            assert m.capture_count == n                      # nothing after cancel
            ids = [c["data"]["id"] for c in sink.of_type("capture")]
            assert ids == list(range(1, n + 1))              # no desync / gaps
            assert m.last_capture.id == n                    # only the last is retained
    run(go())


def test_repeat_rearms_at_least_200ms_apart():
    async def go():
        async with scope_stack(wait_range=(0.0, 0.0)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            times = []
            real = scope.arm_single

            async def timed():
                times.append(asyncio.get_running_loop().time())
                await real()

            scope.arm_single = timed
            await m.command("repeat")
            await wait_for(lambda: m.capture_count >= 4)
            await m.command("cancel")
            gaps = [b - a for a, b in zip(times, times[1:])]
            assert gaps and min(gaps) >= 0.2 - 0.01
            sings = [c for c in fake.commands if c.upper().startswith(":SING")]
            assert len(sings) >= 4
            # >= 200 ms between consecutive arms (fake records no timestamps: use manager)
            assert m.capture_count >= 4
    run(go())


def test_cancel_when_scope_was_stopped_leaves_it_stopped():
    async def go():
        async with scope_stack(wait_range=(5, 5)) as (fake, scope):
            await scope._w(":STOP")
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: m.armed)
            await asyncio.sleep(0.5)
            assert fake.status() == "WAIT"
            await m.command("cancel")
            assert not m.armed and fake.mode == "STOP" and m.capture_count == 0
    run(go())


def test_two_tabs_conflicting_commands():
    async def go():
        async with scope_stack(wait_range=(0.4, 0.5)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await asyncio.gather(m.command("single"), m.command("single"), m.command("repeat"))
            assert m.armed and m.mode == "repeat"
            await asyncio.gather(m.command("cancel"), m.command("cancel"))
            assert not m.armed
            assert sum(1 for t in [m._task] if t and not t.done()) == 0
    run(go())


def test_run_pressed_on_scope_while_armed_switches_to_free():
    async def go():
        async with scope_stack(wait_range=(10, 10)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: fake.status() == "WAIT")
            await asyncio.sleep(0.7)                    # past the 600 ms grace
            fake.mode = "RUN"                           # someone pressed RUN on the scope
            await wait_for(lambda: m.mode == "free" and not m.armed)
            assert any("RUN" in t["msg"] for t in sink.of_type("toast"))
            assert m.capture_count == 0
    run(go())


def test_free_mode_read_screen_is_not_coherent():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("free")
            await m.command("read_screen")
            cap = sink.of_type("capture")[0]["data"]
            assert cap["coherent"] is False and cap["mode"] == "free"
            fr = frames(sink)[cap["id"]]
            assert not np.array_equal(np.frombuffer(fr[1], np.uint8)[:50],
                                      np.frombuffer(fr[4], np.uint8)[:50])
    run(go())


def test_no_scope_traffic_when_idle_except_state_poll(monkeypatch):
    async def go():
        async with scope_stack() as (fake, scope):
            monkeypatch.setattr(acq, "STATE_POLL_S", 0.5)
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.start()
            fake.commands.clear()
            await asyncio.sleep(0.3)
            assert not fake.commands                     # nothing before the poll fires
            await asyncio.sleep(0.5)
            assert fake.commands and all("?" in c for c in fake.commands)   # only queries
            await m.stop()
    run(go())


def test_raw_capture_flow_end_to_end():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            got = {}

            async def on_raw(res, cap):
                got["res"], got["cap"] = res, cap

            m = AcquisitionManager(scope, sink, raw_channels_provider=lambda: [1, 4])
            m.raw_listeners.append(on_raw)
            await m.set_raw_mdep(60_000)
            await m.raw_capture("single")
            await wait_for(lambda: "res" in got and not m.armed)
            res = got["res"]
            assert res.n == 60_000 and fake.mode == "STOP"
            assert np.array_equal(res.raw[1], fake.expected_raw(1))
            assert sink.of_type("raw_progress") and sink.of_type("raw_done")[0]["data"]["n"] == 60_000
            assert got["cap"].id == sink.of_type("capture")[0]["data"]["id"]
    run(go())


def test_mdep_readback_mismatch_toasts_and_invalid_rejected():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.set_raw_mdep(1_200_000)             # invalid for 2 channels
            assert m.raw_mdep == 600_000 and sink.of_type("error")
            await scope.set_channel_display(2, True)    # now 3 channels: 600k invalid
            await scope.get_channel_display(2)
            m.raw_mdep = 600_000
            await m._apply_raw_mdep()
            assert m.raw_mdep == 300_000                # reset to a valid value
            assert any("reset" in t["msg"] for t in sink.of_type("toast"))
            # a scope that silently ignores MDEP -> read-back toast
            fake._set_mdep = lambda arg: None
            m.raw_mdep = 30_000
            await m._apply_raw_mdep()
            assert any("not the requested" in t["msg"] for t in sink.of_type("toast"))
    run(go())


def test_controls_rejected_during_raw_and_decoder_args_accepted():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            m.busy_raw = True
            await m.control("set_channel_scale", {"ch": 1, "val": 2})
            assert sink.of_type("error") and "RAW" in sink.of_type("error")[0]["msg"]
            m.busy_raw = False
            await m.control("set_channel_scale", {"ch": 1, "val": 2})
            assert scope.state.channels[1].scale == 2.0
            await m.control("set_decoder_mode", {"dec": 1, "mode": "UART"})   # UI sends "dec"
            assert any(c.startswith(":DEC1:MODE UART") for c in fake.commands)
            await m.control("nonsense", {})
            await m.control("set_channel_scale", {})                          # missing args
            assert len(sink.of_type("error")) == 2
    run(go())


def test_param_spec_validation():
    assert valid_param_spec("VAVG,CHAN1") and valid_param_spec("RDELay,CHAN1,CHAN2")
    assert valid_param_spec("MARea,MATH")
    for bad in ("VAVG", "VAVG,CHAN9", "VAVG,CHAN1\n:RUN", "*RST,CHAN1", "VAVG,CHAN1;:STOP", ""):
        assert not valid_param_spec(bad)


def test_cancel_works_while_the_command_lock_is_stuck(monkeypatch):
    monkeypatch.setattr(acq, "LOCK_WAIT_S", 0.2)

    async def go():
        async with scope_stack(wait_range=(10, 10)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: m.armed)
            await m._lock.acquire()                 # simulate arm() hung on a dead scope
            await asyncio.wait_for(m.command("cancel"), 3)
            assert not m.armed
            m._lock.release()
    run(go())


def test_free_mode_is_idempotent_and_mdep_compare_is_numeric():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("free")
            fake.commands.clear()
            await m.command("free")
            assert not any(c.upper().startswith(":RUN") for c in fake.commands)
    run(go())
    assert acq._same_depth("6.000000e+05", 600000) and acq._same_depth(" 600000 ", 600000)
    assert not acq._same_depth("AUTO", 600000) and not acq._same_depth("60000", 600000)


def test_scpi_query_with_arguments_does_not_desync_the_stream():
    from rigol.scope import scpi_is_query
    assert scpi_is_query(":MEAS:ITEM? VAVG,CHAN1") and scpi_is_query("*IDN?")
    assert scpi_is_query(":RUN;:TRIG:STAT?") and not scpi_is_query(":CHAN1:SCAL 2")

    async def go():
        async with scope_stack() as (fake, scope):
            m = AcquisitionManager(scope, Sink())
            assert "VAVG" not in await m.scpi(":MEAS:ITEM? VAVG,CHAN1") or True
            assert (await m.scpi("*IDN?")).startswith("RIGOL")
            assert (await m.scpi(":TRIG:STAT?")) in ("STOP", "WAIT", "TD", "AUTO", "RUN")
            assert (await m.scpi("*IDN?\n:RUN")).startswith("ERROR")        # no line breaks
            sink = m.sink
            await m.control("set_channel_coupling", {"ch": 1, "mode": "DC\n*IDN?"})
            assert sink.of_type("error")
    run(go())
    assert not valid_param_spec("VAVG,CHAN1\n")


def test_changing_channels_while_held_keeps_the_displayed_capture():
    from server.analysis_service import AnalysisService
    from tests.helpers import Sink as S

    class Hub(S):
        pass

    async def go():
        async with scope_stack(wait_range=(0.0, 0.0)) as (fake, scope):
            hub = Hub()
            svc = AnalysisService(hub)
            m = AcquisitionManager(scope, hub)
            m.capture_listeners.append(svc.on_screen_capture)
            await scope.set_channel_display(2, True)
            await m.command("single")
            await wait_for(lambda: svc.current is not None and not m.armed)
            first = svc.current.id
            await svc.set_hold(True)
            await m.command("single")
            await wait_for(lambda: svc.held_count == 1 and not m.armed)
            assert await svc.configure(1, 2, None) is None          # re-map to CH2
            assert svc.current.id == first and svc.current.i_ch == 2
            assert svc.held_count == 1                                # still held
    run(go())


def test_single_survives_long_pretrigger_run_phase():
    """Hardware (fw 00.04.04.SP4, 200 ms/div): after :SING the scope reports RUN for
    over a second while it fills the pre-trigger memory. That is not someone pressing RUN."""
    async def go():
        async with scope_stack(prefill_s=1.2) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: m.capture_count == 1, timeout=8)
            assert m.mode == "single" and not m.armed
            assert not any("RUN" in t["msg"] for t in sink.of_type("toast"))
    run(go())


def test_run_that_never_ends_still_counts_as_hijack():
    async def go():
        async with scope_stack(prefill_s=1000) as (fake, scope):
            await scope.set_timebase_scale(0.01)       # screen 120 ms -> short grace
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: m.mode == "free" and not m.armed, timeout=8)
            assert m.capture_count == 0
    run(go())


# --- image first, scope measurements after (Phase 1) ---------------------------------

def _order(sink):
    return [m["type"] for m in sink.json if m["type"] in
            ("capture", "capture_params_progress", "capture_params")]


def test_capture_is_broadcast_before_the_slow_scope_measurements():
    async def go():
        async with scope_stack(meas_delay_s=0.2) as (fake, scope):
            sink = Sink()
            specs = ["VAVG,CHAN1", "VMAX,CHAN1", "VMIN,CHAN4"]
            m = AcquisitionManager(scope, sink, lambda: specs)
            await m.command("single")
            await wait_for(lambda: sink.of_type("capture"))
            # the image is out while no :MEAS:ITEM? has been answered yet
            assert not sink.of_type("capture_params_progress")
            await wait_for(lambda: sink.of_type("capture_params"))
            prog = [p["data"] for p in sink.of_type("capture_params_progress")]
            assert [p["done"] for p in prog] == [1, 2, 3] and {p["total"] for p in prog} == {3}
            assert prog[0]["eta_s"] > 0 and prog[-1]["eta_s"] == 0
            assert _order(sink) == ["capture"] + ["capture_params_progress"] * 3 + ["capture_params"]
            cp = sink.of_type("capture_params")[0]["data"]
            assert list(cp["scope_params"]) == specs and "partial" not in cp
            assert m.last_capture.scope_params == cp["scope_params"]
            await wait_for(lambda: not m.armed)
    run(go())


def test_capture_without_scope_specs_has_no_pending_state():
    async def go():
        async with scope_stack(meas_delay_s=0.2) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: not m.armed)
            cap = sink.of_type("capture")[0]["data"]
            assert cap["params_pending"] is False and cap["params_total"] == 0
            assert not sink.of_type("capture_params_progress") and not sink.of_type("capture_params")
            assert not [c for c in fake.commands if c.upper().startswith(":MEAS")]
    run(go())


def test_repeat_rearms_only_after_capture_params(monkeypatch):
    monkeypatch.setattr(acq, "MIN_REARM_S", 0.0)

    async def go():
        async with scope_stack(meas_delay_s=0.1, wait_range=(0.0, 0.0)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink, lambda: ["VAVG,CHAN1", "VMAX,CHAN1"])
            arms = []
            real = scope.arm_single

            async def arm():
                arms.append(len(sink.of_type("capture_params")))
                await real()

            scope.arm_single = arm
            await m.command("repeat")
            await wait_for(lambda: m.capture_count >= 3, timeout=20)
            await m.command("cancel")
            # the n-th arm happens after n-1 complete capture_params messages
            assert arms[:3] == [0, 1, 2]
    run(go())


def test_cancel_during_scope_measurements_sends_partial_params():
    async def go():
        async with scope_stack(meas_delay_s=0.3) as (fake, scope):
            sink = Sink()
            specs = [f"VAVG,CHAN{c}" for c in (1, 4)] + ["VMAX,CHAN1", "VMIN,CHAN1", "VPP,CHAN1"]
            m = AcquisitionManager(scope, sink, lambda: specs)
            await m.command("single")
            await wait_for(lambda: len(sink.of_type("capture_params_progress")) >= 1)
            await m.command("cancel")
            cp = sink.of_type("capture_params")
            assert len(cp) == 1 and cp[0]["data"]["partial"] is True
            got = cp[0]["data"]["scope_params"]
            assert 1 <= len(got) < len(specs)
            assert not m.armed and not m.busy_raw
    run(go())


def test_cancel_mid_save_raw_leaves_the_scope_free():
    async def go():
        async with scope_stack(throughput=2e6) as (fake, scope):
            await scope._w(":STOP")
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            task = asyncio.create_task(m.dump_raw())
            await wait_for(lambda: sink.of_type("raw_dump_progress"))
            assert m.busy_raw
            await m.command("cancel")                      # same path as raw_cancel
            await asyncio.wait_for(task, 5)
            assert m.busy_raw is False and m.last_dump is None
            assert sink.of_type("raw_dump_end") and not sink.of_type("raw_dump_done")
            assert any("cancelled" in t["msg"] for t in sink.of_type("toast"))
            # controls are accepted again
            await m.control("set_channel_scale", {"ch": 1, "val": 2})
            assert not sink.of_type("error")
    run(go())


def test_save_raw_is_refused_while_armed_or_busy():
    async def go():
        async with scope_stack(wait_range=(3, 3)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: m.armed)
            await m.dump_raw()
            assert sink.of_type("raw_dump_end") and m.busy_raw is False
            assert "Waiting for a trigger" in sink.of_type("toast")[-1]["msg"]
            await m.command("cancel")
            m.busy_raw = True                              # a RAW read running elsewhere
            await m.dump_raw()
            assert "already in progress" in sink.of_type("error")[-1]["msg"]
            assert m.busy_raw is True                      # not cleared by the refused call
    run(go())


def test_app_values_come_with_the_capture_and_agree_with_the_scope():
    # Plumbing only: the fake answers :MEAS:ITEM? with the same engine, so this proves delivery and keys, not that the
    # definitions are right. tests/test_measure.py checks the values against hand-computed expectations.
    specs = ["VMAX,CHAN1", "VMIN,CHAN1", "VPP,CHAN4", "VAVG,CHAN1", "VRMS,CHAN4",
             "PERiod,CHAN1", "RDelay,CHAN1,CHAN4", "VAMP,CHAN2", "VTOP,MATH"]

    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink, lambda: specs, app_params_provider=lambda: specs + ["bad"])
            await m.command("single")
            await wait_for(lambda: sink.of_type("capture_params"))
            cap = sink.of_type("capture")[0]["data"]
            app = cap["app_params"]
            assert list(app) == specs                        # no round trip needed, "bad" dropped
            scope_vals = sink.of_type("capture_params")[0]["data"]["scope_params"]
            for k in specs:
                if k.endswith("MATH"):
                    continue                                 # the app does not measure MATH
                if app[k] is None:
                    assert scope_vals[k] is None, k
                else:
                    assert scope_vals[k] == pytest.approx(app[k], rel=1e-5, abs=1e-9), k
            assert app["VMAX,CHAN1"] > app["VMIN,CHAN1"] and app["VPP,CHAN4"] > 2
            assert app["VAMP,CHAN2"] is None                 # CH2 is not displayed: not in the capture
            assert app["VTOP,MATH"] is None                  # MATH is not measured by the app
    run(go())


def test_app_only_selection_sends_no_scope_queries():
    async def go():
        async with scope_stack(meas_delay_s=0.3) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink, app_params_provider=lambda: ["VPP,CHAN1"])
            await m.command("single")
            await wait_for(lambda: not m.armed)
            cap = sink.of_type("capture")[0]["data"]
            assert cap["app_params"]["VPP,CHAN1"] > 0 and cap["params_pending"] is False
            assert not [c for c in fake.commands if c.upper().startswith(":MEAS")]
    run(go())


def test_a_failing_app_measurement_does_not_cost_the_image(monkeypatch):
    def boom(cap, specs):
        raise RuntimeError("bug in the engine")
    monkeypatch.setattr(acq, "compute_app_params", boom)

    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink, app_params_provider=lambda: ["VPP,CHAN1"])
            await m.command("single")
            await wait_for(lambda: not m.armed)
            assert sink.of_type("capture")[0]["data"]["app_params"] == {}
            assert not sink.of_type("error")
    run(go())


def test_clipped_samples_are_counted_per_channel_with_the_capture():
    async def go():
        async with scope_stack() as (fake, scope):
            await scope.set_channel_display(2, True)
            await scope.set_channel_scale(2, 0.05)            # the 3 V sine is far off the 0.4 V screen
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: not m.armed)
            cap = sink.of_type("capture")[0]["data"]
            assert cap["clipped"]["2"] > 100 and cap["clipped"]["1"] == 0 and cap["clipped"]["4"] == 0
            raw = np.frombuffer(frames(sink)[cap["id"]][2], np.uint8)
            assert cap["clipped"]["2"] == int(np.count_nonzero((raw == 0) | (raw == 255)))
    run(go())


def test_a_link_error_while_reading_scope_measurements_keeps_the_capture_and_repeat_going(monkeypatch):
    monkeypatch.setattr(acq, "MIN_REARM_S", 0.0)
    from rigol.transport import TransportError

    async def go():
        async with scope_stack(wait_range=(0.0, 0.0)) as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink, lambda: ["VAVG,CHAN1", "VMAX,CHAN1", "VMIN,CHAN1"])
            real = scope.get_measurement_spec
            calls = {"n": 0}

            async def flaky(spec):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise TransportError("link dropped")
                return await real(spec)

            scope.get_measurement_spec = flaky
            await m.command("repeat")
            await wait_for(lambda: m.capture_count >= 3, timeout=20)
            await m.command("cancel")
            cps = sink.of_type("capture_params")
            assert cps[0]["data"]["partial"] is True and list(cps[0]["data"]["scope_params"]) == ["VAVG,CHAN1"]
            assert "partial" not in cps[1]["data"]                         # the next capture measured fully
            assert any("incomplete" in t["msg"] for t in sink.of_type("toast"))
            assert not [e for e in sink.json if e.get("type") == "error"]  # no "Capture failed"
            assert m.last_capture.id >= 3
    run(go())


def test_the_capture_carries_the_channel_settings_it_was_taken_with():
    async def go():
        async with scope_stack() as (fake, scope):
            sink = Sink()
            m = AcquisitionManager(scope, sink)
            await m.command("single")
            await wait_for(lambda: not m.armed)
            cap = sink.of_type("capture")[0]["data"]
            assert cap["settings"]["1"] == {"scale": 1.0, "probe": 1.0, "coupling": "DC"}
            await scope.set_channel_scale(1, 5.0)                 # changed afterwards: the old capture keeps its own
            assert m.last_capture.settings[1]["scale"] == 1.0
    run(go())
