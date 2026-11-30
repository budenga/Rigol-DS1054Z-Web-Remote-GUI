"""WebSocket session handler.

All SCPI traffic is owned by the shared ``AcquisitionManager``; a socket only
runs three small tasks:

* a receive loop (never blocks on the scope; ``cancel`` bypasses the queue),
* a command worker that handles the other messages in order,
* an analysis worker that answers only the *latest* window/view request.

Server -> client binary frame (screen capture, one per channel)::

    [0x43 'C', ch u8, capture_id u32 LE, 44-byte preamble <ddiddii, raw bytes]

and then the JSON ``capture`` message that commits it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math

from fastapi import WebSocket, WebSocketDisconnect

from rigol.acquisition import AcquisitionManager, valid_param_spec
from rigol.measure import valid_app_spec
from rigol.transport import TransportError
from .analysis_service import AnalysisService
from .rawview_service import RawViewConfig, RawViewService
from .hub import ClientHub, ClientSession

log = logging.getLogger(__name__)

_bg_tasks: set = set()          # keeps running Save RAW tasks alive
PENDING_KINDS = ("analysis_window", "analysis_view", "rawview_window", "rawview_view")
MAX_PARAMS = 200
MAX_APP_PARAMS = 600        # 37 items x 4 channels, plus two-source pairs


def _num(x, default=None):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


async def handle_websocket(
    ws: WebSocket, hub: ClientHub, manager: AcquisitionManager, analysis: AnalysisService,
    rawview: RawViewService,
) -> None:
    session = ClientSession(ws)
    session.rv = RawViewConfig()
    rawview.attach(session.rv)
    hub.add(session)
    tasks = [
        asyncio.create_task(_command_worker(session, manager, analysis, rawview), name="ws-commands"),
        asyncio.create_task(_analysis_worker(session, analysis, rawview), name="ws-analysis"),
    ]
    try:
        await session.send_json({"type": "state", "data": manager.scope.state_to_dict()})
        await session.send_json({"type": "acq_state", "data": manager.acq_state()})
        await session.send_json({"type": "analysis_state", "data": analysis.state()})
        meta = analysis.meta()
        if meta:
            await session.send_json({"type": "analysis_meta", "data": meta})
        await session.send_json({"type": "rawview_state", "data": rawview.state(session.rv, session.tab)})
        rmeta = rawview.meta()
        if rmeta:
            await session.send_json({"type": "rawview_meta", "data": rmeta})
        await _receive_loop(session, manager)
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass        # client left / server shutting down: the finally block does the cleanup
    finally:
        session.alive = False
        hub.remove(session)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _receive_loop(session: ClientSession, manager: AcquisitionManager) -> None:
    while True:
        text = await session.ws.receive_text()
        try:
            msg = json.loads(text)
        except ValueError:
            await session.send_json({"type": "error", "msg": "Bad JSON message"})
            continue
        if not isinstance(msg, dict):
            continue
        t = msg.get("type")
        if t in PENDING_KINDS:
            session.pending[t] = msg            # superseded requests are simply overwritten
            session.wake.set()
        elif (t == "acq" and msg.get("cmd") == "cancel") or t == "raw_cancel":
            asyncio.create_task(manager.command("cancel"))   # never wait behind other commands
        else:
            session.cmd_queue.put_nowait(msg)


async def _command_worker(
    session: ClientSession, manager: AcquisitionManager, analysis: AnalysisService,
    rawview: RawViewService,
) -> None:
    while True:
        msg = await session.cmd_queue.get()
        try:
            await _dispatch(session, manager, analysis, rawview, msg)
        except asyncio.CancelledError:
            raise
        except TransportError as exc:
            await session.send_json({"type": "error", "msg": f"Scope error: {exc}"})
        except Exception as exc:
            log.exception("message %s failed", msg.get("type"))
            await session.send_json({"type": "error", "msg": f"Internal error: {exc}"})


async def _dispatch(session, manager, analysis, rawview, msg: dict) -> None:
    t = msg.get("type")
    if t == "control":
        await manager.control(str(msg.get("cmd", "")), msg.get("args") or {})
    elif t == "acq":
        await manager.command(str(msg.get("cmd", "")))
    elif t == "params":
        items = msg.get("items")
        if isinstance(items, list):
            session.params = [p for p in items[:MAX_PARAMS] if valid_param_spec(p)]
    elif t == "app_params":
        items = msg.get("items")
        if isinstance(items, list):
            session.app_params = [p for p in items[:MAX_APP_PARAMS] if valid_app_spec(p)]
            await manager.refresh_app_params()
    elif t == "raw_config":
        n = _num(msg.get("mdep"))
        if n is not None:
            await manager.set_raw_mdep(int(n))
    elif t == "raw_capture":
        await manager.raw_capture(str(msg.get("mode", "single")))
    elif t == "raw_save":
        # a RAW read takes seconds to minutes: run it as a task so this tab's other messages are not
        # blocked meanwhile (the busy guards live in dump_raw); `req` is echoed so only this tab downloads
        req = msg.get("req") if isinstance(msg.get("req"), (int, str)) else None
        task = asyncio.create_task(manager.dump_raw(req), name="raw-save")
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    elif t == "screenshot":
        args = msg.get("args") or {}
        try:
            png = await manager.screenshot(bool(args.get("invert")), bool(args.get("grayscale")))
            await session.send_json({"type": "screenshot", "data": base64.b64encode(png).decode()})
        except TransportError as exc:
            await session.send_json({"type": "error", "msg": f"Screenshot failed: {exc}"})
    elif t == "scpi":
        resp = await manager.scpi(str(msg.get("cmd", "")))
        await session.send_json({"type": "scpi_response", "data": resp})
    elif t == "analysis_select":
        err = await analysis.select(str(msg.get("source", "last_screen")))
        if err:
            await session.send_json({"type": "toast", "level": "warn", "msg": err})
    elif t == "analysis_config":
        err = await analysis.configure(
            msg.get("v_ch"), msg.get("i_ch"), _num(msg.get("i_threshold")))
        if err:
            await session.send_json({"type": "toast", "level": "warn", "msg": err})
    elif t == "analysis_hold":
        await analysis.set_hold(bool(msg.get("on")))
    elif t == "rawview_config":
        warn = await rawview.configure(session.rv, msg)
        await session.send_json({"type": "rawview_state", "data": rawview.state(session.rv, session.tab)})
        if warn:
            await session.send_json({"type": "toast", "level": "warn", "msg": warn})
    else:
        log.warning("Unknown message type: %r", t)


async def _analysis_worker(session: ClientSession, analysis: AnalysisService,
                           rawview: RawViewService) -> None:
    """Answer only the newest pending window / view request of each kind (no queue while dragging)."""
    while True:
        await session.wake.wait()
        session.wake.clear()
        if not session.alive:
            return
        for kind in PENDING_KINDS:
            msg = session.pending.pop(kind, None)
            if msg is None:
                continue
            try:
                await _answer(session, analysis, rawview, kind, msg)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("%s failed", kind)
                await session.send_json({"type": "error", "msg": f"Analysis failed: {exc}"})
        if session.pending:
            session.wake.set()


async def _answer(session: ClientSession, analysis: AnalysisService, rawview: RawViewService,
                  kind: str, msg: dict) -> None:
    req = msg.get("req")
    t0, t1 = _num(msg.get("t0")), _num(msg.get("t1"))
    if t0 is None or t1 is None:
        await session.send_json({"type": "error", "msg": "Window bounds must be finite numbers"})
        return
    prefix, what = kind.split("_", 1)                 # ("analysis" | "rawview", "window" | "view")
    service = analysis if prefix == "analysis" else rawview
    args = () if prefix == "analysis" else (session.rv,)
    if what == "window":
        stats, rev = await service.stats(*args, t0, t1)
        if kind in session.pending:
            return                                  # superseded while computing: drop
        await session.send_json(
            {"type": f"{prefix}_stats", "data": {"req": req, "rev": rev, "stats": stats}})
    else:
        width = int(_num(msg.get("width"), 800))
        env, rev = await service.envelope(*args, t0, t1, width)
        if kind in session.pending:
            return
        await session.send_json(
            {"type": f"{prefix}_envelope", "data": {"req": req, "rev": rev, "env": env}})
