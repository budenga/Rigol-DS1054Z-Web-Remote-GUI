"""The RAW viewer's own "current file" (independent of the Power analysis capture)."""

from __future__ import annotations

import asyncio
import io
import logging
import time

from rigol import analysis as an
from rigol import measure as mz
from rigol import rawfile as rf
from rigol.raw_reader import RawResult

log = logging.getLogger(__name__)

MAX_MEAS = 400


class RawViewService:
    def __init__(self, hub, last_dump=lambda: None):
        self.hub = hub
        self.last_dump = last_dump               # () -> (id, ts, RawResult) | None
        self.current: rf.MultiCapture | None = None
        self.rev = 0
        self.v_ch: int | None = None
        self.i_ch: int | None = None
        self.visible: list[int] = []
        self.meas: list[str] = []                # "ITEM,CHAN1[,CHAN2]" specs, measured on the A-B window
        self.cfg = an.AnalysisConfig()

    # ---------------------------------------------------------------- state

    def state(self) -> dict:
        d = self.last_dump()
        return {
            "has_file": self.current is not None, "rev": self.rev, "v_ch": self.v_ch,
            "i_ch": self.i_ch, "visible": list(self.visible), "meas": list(self.meas),
            "i_threshold": self.cfg.i_threshold, "last_dump_id": d[0] if d else None,
        }

    def meta(self) -> dict | None:
        c = self.current
        if c is None:
            return None
        m = c.summary()
        m["rev"] = self.rev
        return m

    async def publish(self) -> None:
        await self.hub.broadcast_json({"type": "rawview_state", "data": self.state()})

    async def _set_current(self, mc: rf.MultiCapture) -> None:
        self.current = mc
        self.rev += 1
        self.visible = mc.ch_list
        pair = (mc.v_ch, mc.i_ch)
        self.v_ch, self.i_ch = (pair if len(mc.channels) >= 2 else (None, None))
        self._free_hidden()
        await self.hub.broadcast_json({"type": "rawview_meta", "data": self.meta()})
        await self.publish()

    def _needed(self) -> set[int]:
        need = set(self.visible)
        if self.v_ch is not None and self.i_ch is not None:
            need |= {self.v_ch, self.i_ch}
        for sp in self.meas:
            parsed = mz.parse_spec(sp)
            if parsed:
                for src in parsed[1:]:
                    if src and src.startswith("CHAN"):
                        need.add(int(src[4]))
        return need

    def _free_hidden(self) -> None:
        if self.current is not None:
            self.current.release(keep=self._needed())

    # ------------------------------------------------------------- commands

    async def import_file(self, name: str, data: bytes) -> dict:
        """Load an ``.npz`` / app CSV. Raises ``AnalysisError`` (RawFileError)."""
        mc = await asyncio.to_thread(rf.load, data, name)
        await self._set_current(mc)
        return {"ok": True, "meta": self.meta()}

    async def from_dump(self, dump_id: int | None) -> dict:
        """Open the server's last Save RAW read directly (no upload)."""
        d = self.last_dump()
        if d is None:
            raise rf.RawFileError("No RAW read yet")
        did, ts, res = d
        if dump_id is not None and dump_id != did:
            raise rf.RawFileError("A newer RAW read replaced this one; open the latest")
        mc = _from_result(res, did, ts)
        await self._set_current(mc)
        return {"ok": True, "meta": self.meta()}

    async def configure(self, msg: dict) -> str | None:
        """Apply a ``rawview_config`` message. Returns a warning for the user, or None."""
        mc = self.current
        warn = None
        if mc is not None:
            chs = mc.ch_list
            if "visible" in msg and isinstance(msg["visible"], list):
                self.visible = sorted({c for c in msg["visible"] if type(c) is int and c in chs})
            for key, attr in (("v_ch", "v_ch"), ("i_ch", "i_ch")):
                if key in msg:
                    val = msg[key]
                    setattr(self, attr, val if type(val) is int and val in chs else None)
            if self.v_ch is not None and self.v_ch == self.i_ch:
                self.i_ch = None
                warn = "V and I must be different channels"
            if "meas" in msg and isinstance(msg["meas"], list):
                self.meas = [s for s in msg["meas"][:MAX_MEAS] if mz.valid_app_spec(s)]
        thr = msg.get("i_threshold")
        if isinstance(thr, (int, float)) and thr == thr and abs(thr) != float("inf"):
            self.cfg.i_threshold = float(thr)
        self._free_hidden()
        await self.publish()
        return warn

    # -------------------------------------------------------------- compute

    async def stats(self, t0: float, t1: float) -> tuple[dict | None, int]:
        mc, rev = self.current, self.rev
        if mc is None:
            return None, rev
        v_ch, i_ch, cfg = self.v_ch, self.i_ch, an.AnalysisConfig(self.cfg.i_threshold)
        visible, meas = list(self.visible), list(self.meas)

        def work() -> dict:
            out: dict = {"channels": rf.channel_stats(mc, t0, t1, visible), "power": None,
                         "measure": {}, "measure_error": None}
            a, b = an.window_indices(mc, t0, t1)
            out["t0"], out["t1"] = (mc.t0 + a * mc.dt, mc.t0 + b * mc.dt) if b >= a else (t0, t0)
            out["n_window"] = max(0, b - a + 1)
            if v_ch is not None and i_ch is not None:
                out["power"] = rf.power_stats(mc, t0, t1, v_ch, i_ch, cfg)
            groups: dict[tuple, list[str]] = {}
            for sp in meas:
                item, a_src, b_src = mz.parse_spec(sp)
                if a_src not in [f"CHAN{c}" for c in mc.channels] or (
                        b_src and b_src not in [f"CHAN{c}" for c in mc.channels]):
                    out["measure"][sp] = None
                    continue
                groups.setdefault((int(a_src[4]), int(b_src[4]) if b_src else None), []).append(sp)
            try:
                for (ch, ch2), specs in groups.items():
                    items = [mz.parse_spec(sp)[0] for sp in specs]
                    res = rf.measure_window(mc, t0, t1, ch, items, ch2)
                    for sp, it in zip(specs, items):
                        out["measure"][sp] = res[it]
            except an.WindowTooLarge as exc:
                out["measure_error"] = str(exc)
                for sp in meas:
                    out["measure"].setdefault(sp, None)
            return out

        return await asyncio.to_thread(work), rev

    async def envelope(self, t0: float, t1: float, width: int) -> tuple[dict | None, int]:
        mc, rev = self.current, self.rev
        if mc is None:
            return None, rev
        visible, v_ch, i_ch = list(self.visible), self.v_ch, self.i_ch
        env = await asyncio.to_thread(rf.envelope, mc, t0, t1, width, visible, v_ch, i_ch)
        return env, rev

    # --------------------------------------------------------------- export

    async def export_npz(self) -> bytes | None:
        mc = self.current
        if mc is None:
            return None

        def build() -> bytes:
            buf = io.BytesIO()
            rf.save_npz(mc, buf)
            return buf.getvalue()

        return await asyncio.to_thread(build)

    def csv_iter(self, t0: float, t1: float):
        mc = self.current
        p = (self.v_ch, self.i_ch) if self.v_ch is not None and self.i_ch is not None else None
        return rf.export_csv_iter(mc, t0, t1, list(self.visible), p)


def _from_result(res: RawResult, dump_id: int, ts: float) -> rf.MultiCapture:
    chans = {ch: rf.Channel(raw=res.raw[ch], pre=res.preambles[ch]) for ch in res.channels}
    first = res.preambles[res.channels[0]]
    v_ch, i_ch = rf._pick_pair(sorted(chans), None, None)
    meta = {"srate": res.srate, "mdep": res.mdep, "raw_seconds": res.seconds,
            "bytes_per_s": res.bytes_per_s}
    return rf.MultiCapture(chans, res.n, first.xinc, first.xorig, "raw", f"RAW read #{dump_id}",
                           ts or time.time(), v_ch, i_ch, meta)
