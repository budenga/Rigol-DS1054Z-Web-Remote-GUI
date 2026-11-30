"""The RAW viewer: one shared open file, and a configuration per browser tab.

The file (and its ``rev``) is shared by all tabs, like the Power analysis capture. Everything a
tab chooses for looking at it (visible lanes, the V / I pair, measurement items, the current
threshold) lives in that tab's own ``RawViewConfig`` on its ``ClientSession``: one tab's
selection never replaces another's, and each answer is computed for the tab that asked.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from dataclasses import dataclass, field

from rigol import analysis as an
from rigol import measure as mz
from rigol import rawfile as rf
from rigol.raw_reader import RawResult

log = logging.getLogger(__name__)

MAX_MEAS = 400


@dataclass
class RawViewConfig:
    visible: list[int] = field(default_factory=list)
    v_ch: int | None = None
    i_ch: int | None = None
    meas: list[str] = field(default_factory=list)       # "ITEM,CHAN1[,CHAN2]" specs, measured on the A-B window
    i_threshold: float = 1.0

    def reset_for(self, mc: rf.MultiCapture) -> None:
        """A new file was opened: show every channel, with the file's V / I pair if it has one."""
        self.visible = mc.ch_list
        self.v_ch, self.i_ch = mc.v_ch, mc.i_ch

    def needed(self) -> set[int]:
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

    @property
    def pair(self) -> tuple[int, int] | None:
        return (self.v_ch, self.i_ch) if self.v_ch is not None and self.i_ch is not None else None


class RawViewService:
    def __init__(self, hub, last_dump=lambda: None, pair_provider=lambda: (None, None)):
        self.hub = hub
        self.last_dump = last_dump               # () -> (id, ts, RawResult) | None
        self.pair_provider = pair_provider       # () -> (v_ch, i_ch) chosen in the Power analysis view
        self.current: rf.MultiCapture | None = None
        self.rev = 0

    # ---------------------------------------------------------------- state

    def state(self, cfg: RawViewConfig, tab: str | None = None) -> dict:
        d = self.last_dump()
        return {"tab": tab,
            "has_file": self.current is not None, "rev": self.rev, "v_ch": cfg.v_ch,
            "i_ch": cfg.i_ch, "visible": list(cfg.visible), "meas": list(cfg.meas),
            "i_threshold": cfg.i_threshold, "last_dump_id": d[0] if d else None,
        }

    def meta(self) -> dict | None:
        c = self.current
        if c is None:
            return None
        m = c.summary()
        m["rev"] = self.rev
        return m

    def attach(self, cfg: RawViewConfig) -> None:
        """A tab connected: start it from the open file's defaults."""
        if self.current is not None:
            cfg.reset_for(self.current)

    async def _set_current(self, mc: rf.MultiCapture) -> None:
        self.current = mc
        self.rev += 1
        sessions = list(self.hub.sessions)
        for s in sessions:
            if s.rv is not None:
                s.rv.reset_for(mc)
        self._free_hidden()
        await self.hub.broadcast_json({"type": "rawview_meta", "data": self.meta()})
        for s in sessions:
            if s.rv is not None:
                await s.send_json({"type": "rawview_state", "data": self.state(s.rv, s.tab)})

    def _free_hidden(self) -> None:
        if self.current is None:
            return
        need: set[int] = set()
        for s in self.hub.sessions:
            if s.rv is not None:
                need |= s.rv.needed()
        self.current.release(keep=need)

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
        mc = _from_result(res, did, ts, self.pair_provider())
        await self._set_current(mc)
        return {"ok": True, "meta": self.meta()}

    async def configure(self, cfg: RawViewConfig, msg: dict) -> str | None:
        """Apply a ``rawview_config`` message to one tab's configuration. Returns a warning, or None."""
        mc = self.current
        warn = None
        if mc is not None:
            chs = mc.ch_list
            if "visible" in msg and isinstance(msg["visible"], list):
                cfg.visible = sorted({c for c in msg["visible"] if type(c) is int and c in chs})
            for key in ("v_ch", "i_ch"):
                if key in msg:
                    val = msg[key]
                    setattr(cfg, key, val if type(val) is int and val in chs else None)
            if cfg.v_ch is not None and cfg.v_ch == cfg.i_ch:
                cfg.i_ch = None
                warn = "V and I must be different channels"
        if "meas" in msg and isinstance(msg["meas"], list):
            cfg.meas = [s for s in msg["meas"][:MAX_MEAS] if mz.valid_app_spec(s)]
        thr = msg.get("i_threshold")
        if isinstance(thr, (int, float)) and not isinstance(thr, bool) and thr == thr and abs(thr) != float("inf"):
            cfg.i_threshold = float(thr)
        self._free_hidden()
        return warn

    # -------------------------------------------------------------- compute

    async def stats(self, cfg: RawViewConfig, t0: float, t1: float) -> tuple[dict | None, int]:
        mc, rev = self.current, self.rev
        if mc is None:
            return None, rev
        pair, thr = cfg.pair, an.AnalysisConfig(cfg.i_threshold)
        visible, meas = list(cfg.visible), list(cfg.meas)

        def work() -> dict:
            out: dict = {"channels": rf.channel_stats(mc, t0, t1, visible), "power": None,
                         "measure": {}, "measure_error": None}
            a, b = an.window_indices(mc, t0, t1)
            out["t0"], out["t1"] = (mc.t0 + a * mc.dt, mc.t0 + b * mc.dt) if b >= a else (t0, t0)
            out["n_window"] = max(0, b - a + 1)
            if pair:
                out["power"] = rf.power_stats(mc, t0, t1, pair[0], pair[1], thr)
            have = {f"CHAN{c}" for c in mc.channels}
            groups: dict[tuple, list[str]] = {}
            for sp in meas:
                item, a_src, b_src = mz.parse_spec(sp)
                if a_src not in have or (b_src and b_src not in have):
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

    async def envelope(self, cfg: RawViewConfig, t0: float, t1: float, width: int) -> tuple[dict | None, int]:
        mc, rev = self.current, self.rev
        if mc is None:
            return None, rev
        visible, v_ch, i_ch = list(cfg.visible), cfg.v_ch, cfg.i_ch
        env = await asyncio.to_thread(rf.envelope, mc, t0, t1, width, visible, v_ch, i_ch)
        return env, rev

    # --------------------------------------------------------------- export

    def config_of(self, tab_id: str | None) -> RawViewConfig | None:
        """The configuration of the tab that made an HTTP request (its id travels in ``?tab=``)."""
        s = self.hub.find_tab(tab_id)
        return s.rv if s is not None else None

    async def export_npz(self, cfg: RawViewConfig | None = None) -> bytes | None:
        """All channels, bit-exact. With the asking tab's ``cfg`` the file records that tab's V/I pair
        (or none), not the one the file was opened with."""
        mc = self.current
        if mc is None:
            return None
        pair = "auto" if cfg is None else cfg.pair

        def build() -> bytes:
            buf = io.BytesIO()
            rf.save_npz(mc, buf, pair=pair)
            return buf.getvalue()

        return await asyncio.to_thread(build)

    def csv_iter(self, t0: float, t1: float, chans: list[int] | None, pair: tuple[int, int] | None):
        mc = self.current
        return rf.export_csv_iter(mc, t0, t1, chans if chans else mc.ch_list, pair)


def _from_result(res: RawResult, dump_id: int, ts: float, pair=(None, None)) -> rf.MultiCapture:
    chans = {ch: rf.Channel(raw=res.raw[ch], pre=res.preambles[ch]) for ch in res.channels}
    first = res.preambles[res.channels[0]]
    v_ch, i_ch = rf._valid_pair(sorted(chans), *pair)     # the Power analysis pair, only if both are in the read
    meta = {"srate": res.srate, "mdep": res.mdep, "raw_seconds": res.seconds,
            "bytes_per_s": res.bytes_per_s}
    return rf.MultiCapture(chans, res.n, first.xinc, first.xorig, "raw", f"RAW read #{dump_id}",
                           ts or time.time(), v_ch, i_ch, meta)
