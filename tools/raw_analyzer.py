#!/usr/bin/env python3
"""Command-line analyser for the .npz files saved by the app (Scope -> Save RAW, Power analysis ->
Save .npz, ``ds1054z-cli.py raw-data``) and for the app's CSV export. No browser needed; it uses
``rigol/rawfile.py``, so the numbers equal the RAW viewer's.

    python3 tools/raw_analyzer.py info  FILE
    python3 tools/raw_analyzer.py stats FILE [--t0 T] [--t1 T] [--ch 1,2] [--vi V,I | --no-power] [--json]
    python3 tools/raw_analyzer.py export FILE --out OUT.csv [--t0 T] [--t1 T] [--ch 1,2]
                                         [--every N | --max-points N] [--force]
    python3 tools/raw_analyzer.py plot  FILE [--out OUT.png] [--t0 T] [--t1 T] [--ch 1,2]   (needs matplotlib)

Times are seconds, or with a unit (``250ms``, ``1.5us``). Errors print one line and exit with 2.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from rigol import analysis as an  # noqa: E402
from rigol import rawfile as rf  # noqa: E402

_UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9}


def _umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


class CliError(Exception):
    pass


def parse_time(text: str) -> float:
    m = re.fullmatch(r"\s*([-+]?[0-9.]+(?:[eE][-+]?\d+)?)\s*(s|ms|us|µs|ns)?\s*", text)
    if not m:
        raise CliError(f"Cannot read the time {text!r} (use seconds, or e.g. 250ms, 1.5us)")
    try:
        return float(m.group(1)) * _UNITS[m.group(2) or "s"]
    except ValueError:
        raise CliError(f"Cannot read the time {text!r} (use seconds, or e.g. 250ms, 1.5us)") from None


def _channels(arg: str | None, mc: rf.MultiCapture) -> list[int]:
    if not arg:
        return mc.ch_list
    try:
        chs = [int(x) for x in arg.split(",") if x.strip()]
    except ValueError:
        raise CliError(f"--ch must be a comma-separated list of channel numbers, got {arg!r}") from None
    missing = [c for c in chs if c not in mc.channels]
    if missing:
        raise CliError(f"CH{missing[0]} is not in the file (channels {mc.ch_list})")
    return chs


def _load(path: str) -> rf.MultiCapture:
    p = Path(path)
    if not p.is_file():
        raise CliError(f"No such file: {path}")
    try:
        return rf.load(p.read_bytes(), p.name)
    except an.AnalysisError as exc:
        raise CliError(str(exc)) from None


def _window(args, mc) -> tuple[float, float]:
    t0 = parse_time(args.t0) if args.t0 else mc.t_start
    t1 = parse_time(args.t1) if args.t1 else mc.t_end
    return t0, t1


def _fmt(x, unit="") -> str:
    if x is None:
        return "n/a"
    if x == 0:
        return f"0 {unit}".strip()
    for exp, pre in ((9, "G"), (6, "M"), (3, "k"), (0, ""), (-3, "m"), (-6, "µ"), (-9, "n")):
        if abs(x) >= 10 ** exp * 0.9995:
            return f"{x / 10 ** exp:.4g} {pre}{unit}".strip()
    return f"{x:.4g} {unit}".strip()


def cmd_info(args) -> int:
    mc = _load(args.file)
    print(f"file:      {mc.name}")
    print(f"source:    {mc.source}")
    print(f"channels:  {', '.join(f'CH{c}' for c in mc.ch_list)}")
    print(f"points:    {mc.n:,} per channel")
    print(f"dt:        {_fmt(mc.dt, 's')} ({_fmt(1 / mc.dt, 'Sa/s')})")
    print(f"t0:        {mc.t0!r} s")
    print(f"span:      {_fmt(mc.t_end - mc.t_start, 's')}  ({mc.t_start:.9g} .. {mc.t_end:.9g} s)")
    print("V / I:     " + (f"CH{mc.v_ch} / CH{mc.i_ch}" if mc.v_ch is not None else "none chosen"))
    for c in mc.ch_list:
        ch = mc.channels[c]
        if ch.pre is not None:
            p = ch.pre
            print(f"CH{c}:       yinc {p.yinc:.6g} V/count, yorig {p.yorig:g}, yref {p.yref}, clipped {mc.clipped(c):,}")
        else:
            print(f"CH{c}:       float volts, clipped {mc.clipped(c):,}")
    return 0


def cmd_stats(args) -> int:
    mc = _load(args.file)
    t0, t1 = _window(args, mc)
    chans = _channels(args.ch, mc)
    out: dict = {"file": mc.name, "t0": t0, "t1": t1,
                 "channels": rf.channel_stats(mc, t0, t1, chans), "power": None}
    pair = None
    if not args.no_power:
        if args.vi:
            try:
                pair = tuple(int(x) for x in args.vi.split(","))
                assert len(pair) == 2
            except (ValueError, AssertionError):
                raise CliError("--vi must look like 1,4 (voltage channel, current channel)") from None
        elif mc.v_ch is not None and mc.i_ch is not None:
            pair = (mc.v_ch, mc.i_ch)
        if pair:
            try:
                out["power"] = {"v_ch": pair[0], "i_ch": pair[1],
                                **rf.power_stats(mc, t0, t1, pair[0], pair[1])}
            except an.AnalysisError as exc:
                raise CliError(str(exc)) from None
    if args.json:
        print(json.dumps(out, indent=2, allow_nan=False))
        return 0
    n = out["channels"][chans[0]]["n_window"] if chans else 0
    print(f"{mc.name}: window {t0:.9g} .. {t1:.9g} s ({n:,} samples)")
    print(f"{'':6}{'min':>12}{'max':>12}{'pk-pk':>12}{'mean':>12}{'rms':>12}{'clipped':>10}")
    for c in chans:
        d = out["channels"][c]
        unit = "A" if pair and c == pair[1] else "V"
        print(f"CH{c:<4}" + "".join(f"{_fmt(d[k], unit):>12}" for k in ("min", "max", "vpp", "mean", "rms"))
              + f"{d['n_clipped']:>10,}")
    if out["power"]:
        p = out["power"]
        print(f"\nP = v*i (V = CH{p['v_ch']}, I = CH{p['i_ch']}):")
        for key, label, unit in (("v_avg", "Vavg", "V"), ("i_avg", "Iavg", "A"), ("p_avg", "Pavg", "W"),
                                 ("i_rms", "Irms", "A"), ("p_max", "Ppeak", "W"), ("energy_j", "Energy", "J"),
                                 ("energy_mwh", "Energy", "Wh"), ("charge_mah", "Charge", "Ah"),
                                 ("dt_window", "Window dt", "s")):
            val = p[key] / 1000 if key in ("energy_mwh", "charge_mah") and p[key] is not None else p[key]
            print(f"  {label:<10}{_fmt(val, unit)}")
    return 0


def cmd_export(args) -> int:
    mc = _load(args.file)
    t0, t1 = _window(args, mc)
    chans = _channels(args.ch, mc)
    a, b = an.window_indices(mc, t0, t1)
    n = max(0, b - a + 1)
    step = 1
    if args.every is not None:
        if args.every < 1:
            raise CliError("--every must be at least 1")
        step = args.every
    elif args.max_points is not None:
        if args.max_points < 1:
            raise CliError("--max-points must be at least 1")
        step = max(1, math.ceil(n / args.max_points))
    pair = (mc.v_ch, mc.i_ch) if mc.v_ch is not None and mc.i_ch is not None \
        and mc.v_ch in chans and mc.i_ch in chans else None
    out = Path(args.out)
    try:
        if out.exists() and out.resolve() == Path(args.file).resolve():
            raise CliError("--out is the input file; choose another name")
        # Everything is checked and written to a temporary file next to the target first, so a refused or
        # failed export never truncates a file that is already there.
        rows = 0
        tmp = tempfile.NamedTemporaryFile("w", newline="", dir=out.resolve().parent, prefix=out.name + ".",
                                          suffix=".tmp", delete=False)
        try:
            with tmp:
                for chunk in rf.export_csv_iter(mc, t0, t1, chans, pair, step=step, force=args.force):
                    tmp.write(chunk)
                    rows += chunk.count("\n")
            # NamedTemporaryFile is 0600: give the result the mode of the file it replaces, or the
            # usual 0666 & ~umask for a new one
            os.chmod(tmp.name, stat.S_IMODE(out.stat().st_mode) if out.exists() else 0o666 & ~_umask())
            os.replace(tmp.name, out)
        except BaseException:
            Path(tmp.name).unlink(missing_ok=True)
            raise
    except an.AnalysisError as exc:
        raise CliError(str(exc)) from None
    except OSError as exc:
        raise CliError(f"Cannot write {args.out}: {exc.strerror or exc}") from None
    print(f"{args.out}: {rows - 1:,} rows (every {step}), channels {', '.join(f'CH{c}' for c in chans)}"
          + (", p = v*i" if pair else ""))
    return 0


def cmd_plot(args) -> int:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        raise CliError("plot needs matplotlib (pip install matplotlib); the other commands do not") from None
    mc = _load(args.file)
    t0, t1 = _window(args, mc)
    chans = _channels(args.ch, mc)
    env = rf.envelope(mc, t0, t1, 2000, chans)
    if env["mode"] == "empty":
        raise CliError("The window contains no samples")
    colors = {1: "#b58900", 2: "#007f99", 3: "#b0009e", 4: "#0058d6"}
    fig, axes = plt.subplots(len(chans), 1, sharex=True, figsize=(11, 2.2 * len(chans) + 0.8), squeeze=False)
    for ax, c in zip(axes[:, 0], chans):
        key = f"ch{c}"
        if env["mode"] == "samples":
            t = np.asarray(env["t"])
            y = np.array([np.nan if x is None else x for x in env[key]])
            ax.plot(t, y, color=colors.get(c), lw=0.8)
        else:
            n, w = env["n"], env["width"]
            tt = env["t_a"] + (((np.arange(w) * n) // w + ((np.arange(w) + 1) * n) // w - 1) / 2) * mc.dt
            lo = np.array([np.nan if x is None else x for x in env[f"{key}_min"]])
            hi = np.array([np.nan if x is None else x for x in env[f"{key}_max"]])
            ax.fill_between(tt, lo, hi, color=colors.get(c), lw=0.5)
        ax.set_ylabel(f"CH{c} [V]")
        ax.grid(alpha=0.3)
    axes[-1, 0].set_xlabel("t [s]")
    fig.suptitle(f"{mc.name}   {mc.n:,} points, dt {_fmt(mc.dt, 's')}")
    fig.tight_layout()
    out = args.out or str(Path(args.file).with_suffix(".png"))
    try:
        fig.savefig(out, dpi=130)
    except OSError as exc:
        raise CliError(f"Cannot write {out}: {exc.strerror or exc}") from None
    print(out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="raw_analyzer.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, window=True):
        p.add_argument("file", help="an .npz saved by the app, or the app's CSV export")
        if window:
            p.add_argument("--t0", help="window start (s, or 250ms / 1.5us); default: start of the file")
            p.add_argument("--t1", help="window end; default: end of the file")
            p.add_argument("--ch", help="channels, e.g. 1,4 (default: all in the file)")

    common(sub.add_parser("info", help="what is in the file"), window=False)
    s = sub.add_parser("stats", help="per-channel statistics and the power block for a window")
    common(s)
    s.add_argument("--vi", help="voltage,current channels for the power block (default: the file's pair)")
    s.add_argument("--no-power", action="store_true", help="skip the power block")
    s.add_argument("--json", action="store_true", help="machine-readable output")
    e = sub.add_parser("export", help="CSV of a window")
    common(e)
    e.add_argument("--out", required=True, help="output CSV path")
    g = e.add_mutually_exclusive_group()
    g.add_argument("--every", type=int, metavar="N", help="keep every N-th sample")
    g.add_argument("--max-points", type=int, metavar="N", help="decimate to at most N rows")
    e.add_argument("--force", action="store_true", help="allow more than 2 million rows")
    pl = sub.add_parser("plot", help="PNG of the channels (needs matplotlib)")
    common(pl)
    pl.add_argument("--out", help="output PNG (default: next to the file)")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return {"info": cmd_info, "stats": cmd_stats, "export": cmd_export, "plot": cmd_plot}[args.cmd](args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
