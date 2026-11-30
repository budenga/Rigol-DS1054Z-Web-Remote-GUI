"""FastAPI application: static GUI, WebSocket endpoint and analysis import/export."""

import asyncio
import io
import logging
import math
import platform
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from rigol import analysis as an
from rigol import logsetup
from rigol.acquisition import AcquisitionManager
from rigol.scheduler import SCPIScheduler
from rigol.scope import DS1054Z
from rigol.transport import RawTCPTransport
from .analysis_service import AnalysisService
from .hub import ClientHub
from .rawview_service import RawViewService
from .ws_handler import handle_websocket

log = logging.getLogger(__name__)

# Configured by run.py before uvicorn starts
SCOPE_HOST = "192.168.1.100"
SCOPE_PORT = 5555
USE_FAKE = False          # run.py --fake: start the fake scope in this process
DEBUG = False             # run.py --debug: write a DEBUG log file
LOG_DIR = None            # run.py --log-dir (default: logsetup.default_log_dir())
FAKE_PORT = 5556          # 0 = ephemeral (tests)
FAKE_WAIT = (0.3, 1.5)
FAKE_THROUGHPUT = 3e6     # bytes/s, so RAW progress is visible with the fake
FAKE_MEAS_DELAY = 0.4     # s per :MEAS:ITEM?, like the real scope, so the "pending" UI is visible

STATIC_DIR = Path(__file__).parent.parent / "static"
MAX_IMPORT_BYTES = 600 * 1024 * 1024

_transport: RawTCPTransport | None = None
_scheduler: SCPIScheduler | None = None
_scope: DS1054Z | None = None
_hub: ClientHub | None = None
_manager: AcquisitionManager | None = None
_analysis: AnalysisService | None = None
_rawview: RawViewService | None = None
_fake = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _transport, _scheduler, _scope, _hub, _manager, _analysis, _rawview, _fake

    path = logsetup.setup_logging(DEBUG, LOG_DIR)      # idempotent; uvicorn has reset its own loggers by now
    if path:
        log.info("Debug log file: %s", path)
        log.debug("argv=%s", sys.argv)
        log.debug("python=%s on %s", sys.version.split()[0], platform.platform())
        log.debug("scope target=%s:%s fake=%s", SCOPE_HOST, SCOPE_PORT, USE_FAKE)

    host, port = SCOPE_HOST, SCOPE_PORT
    if USE_FAKE:
        from rigol.fake_scope import FakeScope
        _fake = FakeScope(port=FAKE_PORT, throughput=FAKE_THROUGHPUT, wait_range=FAKE_WAIT,
                           meas_delay_s=FAKE_MEAS_DELAY)
        await _fake.start()
        host, port = "127.0.0.1", _fake.port
        log.warning("Using the FAKE scope on %s:%d - no hardware is touched", host, port)

    _transport = RawTCPTransport(host, port)
    await _transport.connect()
    _scheduler = SCPIScheduler(_transport)
    _scheduler.start()
    _scope = DS1054Z(_scheduler)
    log.info("Connected: %s", await _scope.get_idn())
    await _scope.get_full_state()
    log.info("State synced")

    _hub = ClientHub()
    _manager = AcquisitionManager(_scope, _hub, params_provider=_hub.params_union,
                                  app_params_provider=_hub.app_params_union)
    _analysis = AnalysisService(_hub, raw_pending=lambda: _manager.then_raw)
    _rawview = RawViewService(_hub, last_dump=lambda: _manager.last_dump,
                              pair_provider=lambda: (_analysis.v_ch, _analysis.i_ch))
    _manager.raw_channels_provider = lambda: [_analysis.v_ch, _analysis.i_ch]
    _manager.capture_listeners.append(_analysis.on_screen_capture)
    _manager.params_listeners.append(_analysis.on_capture_params)
    _manager.raw_listeners.append(_analysis.on_raw)
    _manager.raw_failed_listeners.append(_analysis.on_raw_failed)
    await _manager.start()

    yield

    await _manager.stop()
    await _scheduler.stop()
    await _transport.disconnect()
    if _fake:
        await _fake.stop()
    logsetup.shutdown_logging()


app = FastAPI(lifespan=lifespan)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


async def _screenshot(invert: bool):
    if not _manager:
        return Response(status_code=503, content="Not connected")
    try:
        png = await _manager.screenshot(invert=invert)
        return Response(content=png, media_type="image/png")
    except Exception as exc:
        return Response(status_code=500, content=str(exc))


@app.get("/screenshot")
async def screenshot():
    return await _screenshot(False)


@app.get("/screenshot/invert")
async def screenshot_invert():
    return await _screenshot(True)


# --- Scope view: Save RAW ------------------------------------------------------

@app.get("/scope/raw.npz")
async def scope_raw_npz(id: int | None = None):
    """The last "Save RAW" read: every enabled channel (``raw_ch<n>``) plus the V/I pair, so
    the file also opens in the Power analysis view."""
    if not _manager or not _analysis:
        return _err(503, "Not ready")
    dump = _manager.last_dump
    if dump is None:
        return _err(404, "No RAW read yet")
    dump_id, ts, res = dump
    if id is not None and id != dump_id:
        return _err(409, "A newer RAW read replaced this one; save again")
    # The V/I pair of the Power analysis view only goes into the file when both channels are in the read;
    # otherwise the file records "no pair" (the first channels stand in for analysis.load_npz only).
    v_ch, i_ch = _analysis.v_ch, _analysis.i_ch
    pair = (v_ch, i_ch) if v_ch != i_ch and v_ch in res.raw and i_ch in res.raw else None
    if pair is None:
        v_ch = res.channels[0]
        i_ch = res.channels[1] if len(res.channels) > 1 else v_ch

    def build() -> bytes:
        cap = an.from_raw(res, v_ch, i_ch, meta={"source": "scope_view"}, id_=dump_id, ts=ts)
        buf = io.BytesIO()
        an.save_npz(cap, buf, channels={c: (res.raw[c], res.preambles[c]) for c in res.channels}, pair=pair)
        return buf.getvalue()

    data = await asyncio.to_thread(build)
    name = f"DS1054Z_raw_{time.strftime('%Y%m%d_%H%M%S', time.localtime(ts))}.npz"
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'})


# --- log folder --------------------------------------------------------------

_LOCAL_CLIENTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "testclient"}


@app.post("/logs/open")
async def logs_open(request: Request):
    """Open the log folder in the file manager of the machine running the server.

    Loopback clients only: the server listens on all interfaces, and a page on another
    machine must not be able to pop windows on this one.
    """
    if not request.client or request.client.host not in _LOCAL_CLIENTS:
        return _err(403, "Only available from the machine running the server")
    current = logsetup.log_path()
    folder = current.parent if current else Path(LOG_DIR).expanduser() if LOG_DIR \
        else logsetup.default_log_dir()
    if not folder.is_dir():
        return _err(404, "No log folder yet. Start the server with --debug to create one.")
    if not logsetup.open_folder(folder):
        return _err(501, f"Cannot open a file manager here. Logs are in {folder}")
    return {"ok": True, "path": str(folder), "active": current is not None}


# --- RAW viewer ----------------------------------------------------------------

@app.post("/rawview/import")
async def rawview_import(request: Request, name: str = ""):
    """Raw request body (no multipart): an app ``.npz`` or the app's CSV export."""
    if not _rawview:
        return _err(503, "Not ready")
    data, problem = await _read_body(request)
    if problem:
        return problem
    try:
        return JSONResponse(await _rawview.import_file(name, data))
    except an.AnalysisError as exc:
        return _err(400, str(exc))


@app.post("/rawview/from-dump")
async def rawview_from_dump(id: int | None = None):
    """Open the server's last Save RAW read in the RAW viewer (no upload)."""
    if not _rawview:
        return _err(503, "Not ready")
    try:
        return JSONResponse(await _rawview.from_dump(id))
    except an.AnalysisError as exc:
        return _err(409 if "newer" in str(exc) else 404, str(exc))


@app.get("/rawview/export.npz")
async def rawview_export_npz(rev: int | None = None, tab: str | None = None):
    if not _rawview:
        return _err(503, "Not ready")
    if rev is not None and rev != _rawview.rev:
        return _err(409, "The open file changed; export again")
    data = await _rawview.export_npz(_rawview.config_of(tab))
    if data is None:
        return _err(404, "No file open")
    mc = _rawview.current
    base = Path(mc.name).stem if mc.name and not mc.name.startswith("RAW read") else f"DS1054Z_raw_{_stamp(mc)}"
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{quote(base)}.npz"'})


@app.get("/rawview/export.csv")
async def rawview_export_csv(t0: float | None = None, t1: float | None = None,
                             rev: int | None = None, ch: str | None = None, vi: str | None = None,
                             tab: str | None = None):
    """Which channels and whether p = v*i is included: ``ch`` / ``vi`` ("v,i") when given, else the asking
    tab's own selection (``tab`` = the id from its ``rawview_state``: visible lanes and V/I pair), else
    every channel without p."""
    mc = _rawview.current if _rawview else None
    if mc is None:
        return _err(404, "No file open")
    if rev is not None and rev != _rawview.rev:
        return _err(409, "The open file changed; export again")
    a = mc.t_start if t0 is None else t0
    b = mc.t_end if t1 is None else t1
    if not (math.isfinite(a) and math.isfinite(b)):
        return _err(400, "t0 and t1 must be finite numbers")
    lo, hi = an.window_indices(mc, a, b)
    if hi - lo + 1 > an.MAX_CSV_EXPORT:
        return _err(413, f"Window has {hi - lo + 1:,} samples; CSV export is limited to "
                         f"{an.MAX_CSV_EXPORT:,}. Narrow the window.")
    cfg = _rawview.config_of(tab)
    explicit_pair = bool(vi)
    try:
        chans = [int(x) for x in ch.split(",") if x.strip()] if ch else (list(cfg.visible) if cfg else None)
        pair = tuple(int(x) for x in vi.split(",")) if vi else (cfg.pair if cfg else None)
        if pair is not None and (len(pair) != 2 or pair[0] == pair[1] or any(c not in mc.channels for c in pair)):
            raise ValueError
    except ValueError:
        return _err(400, "ch must be a list of channel numbers and vi a pair of different channels of the file")
    if chans is not None and not chans:
        return _err(400, "No channel is shown in this tab; show at least one channel to export")
    if chans is not None and any(c not in mc.channels for c in chans):
        return _err(400, f"ch must name channels of the file ({mc.ch_list})")
    if pair is not None and chans is not None and any(c not in chans for c in pair):
        if explicit_pair:
            return _err(400, "vi must name channels that are also exported (they are the V and I of the p column)")
        pair = None              # the tab's own pair has a hidden channel: no p_W column (it needs both V and I columns)
    name = f"DS1054Z_rawview_{_stamp(mc)}.csv"
    return StreamingResponse(
        _rawview.csv_iter(a, b, chans, pair), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'})


# --- analysis import / export ------------------------------------------------

def _err(status: int, msg: str, **extra) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg, **extra}, status_code=status)


async def _read_body(request: Request) -> tuple[bytes, JSONResponse | None]:
    """The raw request body, refusing anything above MAX_IMPORT_BYTES (also for chunked uploads)."""
    try:
        if int(request.headers.get("content-length", "0")) > MAX_IMPORT_BYTES:
            return b"", _err(413, "File is too large")
    except ValueError:
        pass
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_IMPORT_BYTES:
            return b"", _err(413, "File is too large")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        return b"", _err(400, "The file is empty")
    return data, None


@app.post("/analysis/import")
async def analysis_import(request: Request, name: str = "", v_ch: int | None = None,
                          i_ch: int | None = None):
    """Raw request body (no multipart). ``.csv`` or ``.npz`` by the ``name`` extension."""
    if not _analysis:
        return _err(503, "Not ready")
    data, problem = await _read_body(request)
    if problem:
        return problem
    try:
        result = await _analysis.import_file(name, data, v_ch, i_ch)
    except an.ChannelsMissing as exc:
        return _err(422, str(exc), channels=exc.present)
    except an.AnalysisError as exc:
        return _err(400, str(exc))
    return JSONResponse(result)


def _stamp(cap) -> str:
    return time.strftime("%Y%m%d_%H%M%S", time.localtime(cap.ts or time.time()))


@app.get("/analysis/export.npz")
async def analysis_export_npz(rev: int | None = None):
    if not _analysis:
        return _err(503, "Not ready")
    if rev is not None and rev != _analysis.rev:
        return _err(409, "The displayed capture changed; export again")
    data = await _analysis.export_npz()
    if data is None:
        return _err(404, "No capture to export")
    name = f"DS1054Z_capture_{_stamp(_analysis.current)}.npz"
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'})


@app.get("/analysis/export.csv")
async def analysis_export_csv(t0: float | None = None, t1: float | None = None,
                              rev: int | None = None):
    cap = _analysis.current if _analysis else None
    if cap is None:
        return _err(404, "No capture to export")
    if rev is not None and rev != _analysis.rev:
        return _err(409, "The displayed capture changed; export again")
    a = cap.t_start if t0 is None else t0
    b = cap.t_end if t1 is None else t1
    if not (math.isfinite(a) and math.isfinite(b)):
        return _err(400, "t0 and t1 must be finite numbers")
    lo, hi = an.window_indices(cap, a, b)
    if hi - lo + 1 > an.MAX_CSV_EXPORT:
        return _err(413, f"Window has {hi - lo + 1:,} samples; CSV export is limited to "
                         f"{an.MAX_CSV_EXPORT:,}. Narrow the window.")
    name = f"DS1054Z_window_{_stamp(cap)}.csv"
    return StreamingResponse(
        an.export_window_csv_iter(cap, a, b), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{quote(name)}"'})


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    if not _manager or not _hub or not _analysis or not _rawview:
        await ws.close(code=1011, reason="Scope not connected")
        return
    try:
        await handle_websocket(ws, _hub, _manager, _analysis, _rawview)
    except WebSocketDisconnect:
        log.info("WebSocket client disconnected")
    except Exception as exc:
        log.error("WebSocket error: %s", exc)


class _NoCacheStatic(StaticFiles):
    """Always revalidate: the GUI is edited in place and must never run stale JS/CSS."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


# Static files (CSS, JS)
app.mount("/static", _NoCacheStatic(directory=str(STATIC_DIR)), name="static")
