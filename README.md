# Rigol DS1054Z Web Remote

[![tests](https://github.com/budenga/Rigol-DS1054Z-Web-Remote-GUI/actions/workflows/tests.yml/badge.svg)](https://github.com/budenga/Rigol-DS1054Z-Web-Remote-GUI/actions/workflows/tests.yml)

Remote control GUI for the Rigol DS1054Z oscilloscope (and DS1000Z/MSO1000Z series), accessible from any browser on the local network.

## Features

- **Trigger-driven captures** — Single / Repeat / Free. In Single and Repeat every channel of a capture comes from the *same acquisition* (read while the scope is stopped). Free reads the screen without stopping and flags the capture "channels may be from different triggers".
- **Scope view** — responsive canvas (12×8 grid), full oscilloscope control (Run/Stop/Single/Auto, V/div, Time/div, trigger, coupling, probe), draggable X/Y cursors, protocol decoder config, screenshot overlay and exports:
  - **Image first** — a Single/Repeat capture is drawn about a second after the scope stops; scope-side measurements follow with a loading bar ("Scope measurements 7/18 · ~4 s") instead of delaying the image.
  - **Measurement picker** — any of the DS1054Z's 37 measurements (voltage, time, count, delay/phase, rate and area), per displayed channel. Each item is computed by the **app** from the captured points (instant, the default) or read from the **scope** (`:MEAS:ITEM?`, the exact Rigol value, about 0.41 s per item and channel on fw 00.04.04.SP4). The panel shows the cost of the scope-sourced selection ("N scope queries ≈ X s per capture").
  - **Save RAW (.npz)** — the full internal memory of every enabled channel of the stopped scope (see [Saving and analysing RAW data](#saving-and-analysing-raw-data)).
  - **Save Canvas** — the plot plus the capture's settings and a table of the measurements on screen.
- **RAW viewer** — a third view for any saved `.npz` with every channel: one lane per channel (plus P = v·i), A/B cursors, statistics, power block, gated measurements, PNG / CSV / `.npz` export; also `tools/raw_analyzer.py` for scripts
- **Power analysis view** — V, I and P = v·i in three lanes on a shared time axis, draggable t0–t1 window, average and RMS V / I, average power (and Prms), energy (J, mWh), charge (mAh), pulse statistics, a parameter picker that mixes computed values and scope `:MEAS:ITEM?` values, PNG / CSV / `.npz` export
- **RAW memory read** — reads the scope's internal memory (6 k … 12 M points) in 250 000-point chunks so averages and energy use millions of samples instead of the 1200 screen points
- **Light / dark / system themes**
- **Fake scope** — `python3.11 run.py --fake` develops and tests without hardware
- **Auto-discovery** — finds the scope on the network automatically (TCP probe on port 5555)
- **CLI** — commands for scripting and automation, interactive SCPI shell, `raw-data` to save RAW memory as `.npz`
- **Debug log file** — `--debug` writes a per-run log with the full SCPI trace; the **Logs** button opens the log folder (see [Debug logging](#debug-logging))
- **Double-click launcher** — `launch.command` for macOS, opens Terminal + browser

## Screenshots

Taken against the built-in fake scope (`python3.11 run.py --fake`).

**Scope view** — Single capture on three channels; the measurement panel mixes app-computed values and values read from the scope (tagged *scope*).

![Scope view with three channels and the measurement panel](screenshots/scope.png)

**Measurement picker** — the *Choose…* popover: 37 items in five groups, an App/Scope source per item, and the cost of the scope queries.

![Measurement picker with 37 items](screenshots/measurement-picker.png)

**Power analysis view** — V, I and P = v·i from a RAW memory read, A/B window cursors on a current pulse, and the Results table.

![Power analysis view](screenshots/power-analysis.png)

**Save Canvas** — the PNG written by *Save Canvas*: plot, capture settings and the table of measurements.

<img alt="PNG written by Save Canvas" src="screenshots/save-canvas.png" width="480">

## Requirements

- Python 3.11+ (macOS: `brew install python@3.11`)
- Rigol DS1054Z (or DS1074Z, DS1104Z, MSO1074Z, MSO1104Z, and "Plus" variants) connected via Ethernet
- The scope must be on the same network as the computer

## Quick Start

```bash
# Install dependencies (numpy is new; requirements-dev.txt adds pytest + httpx for the tests)
pip3.11 install -r requirements.txt

# Launch — auto-discovers the scope on the network
python3.11 run.py

# Or specify the scope IP directly
python3.11 run.py 192.168.1.100

# Or list all scopes found on the network
python3.11 run.py discover

# Or try everything against the built-in fake scope (no hardware)
python3.11 run.py --fake

# Or just double-click launch.command in Finder
```

Open `http://localhost:8082` (the default port) in any browser on the network.

## Scope view: measurements

The **Measurements** panel shows one row per chosen measurement and one column per displayed channel. **Choose…** opens the picker: all 37 DS1054Z measurements in five groups (Voltage 15, Time 10, Count 4, Delay & phase 4, Other 4), each with a checkbox and an **App / Scope** switch, plus a *Default source* for the ones you do not override. The two-source items (rise/fall delay and phase) take a "CHa → CHb" pair: the delay is folded into half a period when both channels run at the same frequency (within 5 %), otherwise it is the time to the second channel's first like-polarity edge at or after the first's; the phase (delay / period × 360°) exists only in the first case and shows "—" otherwise.

| Source | How | Speed |
|---|---|---|
| **App** (default) | computed by the server from the same 1200 screen points the plot shows (`rigol/measure.py`) | instant, arrives with the image |
| **Scope** | `:MEAS:ITEM? item,CHn` — the exact value the scope measures | ~0.41 s per item and channel (measured on a DS1054Z, fw 00.04.04.SP4); there is no bulk read |

The footer of the picker shows the cost of the current scope-sourced selection (for example "9 scope queries ≈ 3.7 s per capture", orange above 20). It is the size of the union of the Scope view's scope-sourced items and the Power analysis view's scope parameters: the server queries each spec once per capture. The two views keep independent selections. With only App-sourced items a capture sends no `:MEAS:ITEM?` at all. Values that come from the scope are tagged *scope*; while they are being read the cells show "…" and a loading bar appears (also in the status pill and, if you picked scope parameters there, in the Power analysis results). Items marked ≈ may differ slightly from the scope's own value because the scope's Vtop/Vbase algorithm is not public (the app uses the plateau of a 64-bin histogram, falling back to Vmax/Vmin). "Measure on capture" switches all measurements off.

**Save RAW (.npz)** (Screenshot & Save) reads the full internal memory of every enabled channel of the *stopped* scope and downloads `DS1054Z_raw_<timestamp>.npz` (`raw_ch<n>` per channel with its preamble). It shows progress and can be cancelled; the file also opens in the Power analysis view (**Open…**). **Save Canvas** writes the plot with a header (capture id and time, mode, time/div, sample rate, memory depth, V/div and probe per channel) and the measurement table below it, using the current theme.

## Power analysis: measuring average power and energy

1. Connect the voltage probe and the current probe (e.g. V on CH1, I on CH4 — the default; change it with the `V: CH1 · I: CH4` button).
2. Switch to **Power analysis**. Pick the **Source**:
   - **Screen (1200 pts)** — what is on the scope screen at the trigger.
   - **RAW memory** — the whole acquisition memory. Choose the **RAW depth** (only the values valid for the enabled channels are offered; with two channels: 6 k, 60 k, **600 k** (default), 6 M, 12 M). The depth is applied before arming and read back; a toast tells you if the scope coerced it.
3. Choose **Single** (arm once), **Repeat** (re-arm after each capture) or **Free**, and press **Capture** (`C`). RAW capture shows progress, ETA and a Cancel button; the real throughput is logged and shown in the toast.
4. Drag the **A / B cursors** (or type `t0` / `t1`, or use `[` `]` to nudge the active cursor by one pixel column, `Shift` for 10; `Tab` switches cursor, `A` window = all, `Z` zoom to window). The Results table updates for the window: Vavg, Iavg, Vrms, Irms, Pavg = mean(v·i) (not Vavg·Iavg), Prms, Ppeak, Energy = Pavg·Δt (J and mWh), Charge (mAh), window Δt, plus V drop, pulses and clipped-sample counts. Mouse wheel zooms around the pointer, dragging empty area pans.
5. **Parameters** picks what is shown in the Table and drawn on the Image; scope parameters (`:MEAS:ITEM?`, whole screen, queried only at capture time) are tagged "scope · full screen". The selection is remembered in the browser.
6. **Hold** keeps the current capture while Repeat keeps running. **PNG**, **PNG (print)** (light theme), **CSV** (window only), **Save .npz** (raw bytes + preambles, loads bit-exactly). **Open…** loads a `.npz` or the app's CSV export (`Save Data (CSV)` in the scope view).

Why Pavg and not Prms: energy is the integral of v·i, so `E = Pavg · Δt`. `Prms = sqrt(mean(p²))` has no physical meaning and overestimates energy for pulsed loads. **Irms** matters for I²R heating of cables and fuses; **Vrms · Irms** is the apparent power S and `Pavg / S` is the power factor.

Samples where the ADC clipped (raw 0 or 255) are excluded from every statistic and counted (warning row).

## Saving and analysing RAW data

**Save RAW (.npz)** in the Scope view reads the full internal memory of **every enabled channel** of the *stopped* scope (Single, or Stop first) and downloads `DS1054Z_raw_<timestamp>.npz`. It shows progress and a Cancel button. Time grows with channels × points (on a real scope, 3 channels × 6 M points took 48.6 s at 0.37 MB/s), so switch off channels you do not need or lower the memory depth first.

The file holds `meta_json` and one `raw_ch<n>` array per channel:

- `meta_json` — JSON text: `n` (points), `dt` and `t0` (sample interval and time of the first sample, s), `v_ch` / `i_ch` (the pair the Power analysis view opens), and `channels`, the RAW preamble of each channel (`yinc`, `yorig`, `yref`, …).
- `raw_ch<n>` — `uint8` samples straight from the scope; raw `0` and `255` mean the ADC clipped.

Open it in the **RAW viewer** (every channel; see below), in **Power analysis → Open…** (the V and I pair), or read it from Python:

```python
import json, numpy as np
z = np.load("DS1054Z_raw_20261130_151540.npz")
meta = json.loads(str(z["meta_json"]))
p = meta["channels"]["1"]                                  # RAW preamble of CH1
raw = z["raw_ch1"].astype(float)
v = (raw - p["yorig"] - p["yref"]) * p["yinc"]              # volts
v[(z["raw_ch1"] == 0) | (z["raw_ch1"] == 255)] = np.nan     # clipped samples
t = meta["t0"] + np.arange(meta["n"]) * meta["dt"]         # seconds
```

### RAW viewer

The third view, **RAW viewer**, opens any `.npz` saved by the app (Scope → Save RAW, Power analysis → Save .npz, `ds1054z-cli.py raw-data`) with **every channel in the file**, or the app's 1200-point CSV export (*Save Data (CSV)*). It is separate from Power analysis: opening a file here never changes the Power analysis capture, and captures keep working while a file is open.

![RAW viewer with three channels and the P lane](screenshots/raw-viewer.png)

- **Open…** loads a file; after **Save RAW** in the Scope view the toast offers **Open in RAW viewer** (no upload: the server hands over its last read), and **Open last Save RAW** does the same later.
- One lane per channel (toggle the CH chips), plus a **P = v·i** lane once you choose a voltage and a current channel (`V: CH1 · I: CH4`, or none). Same interactions as Power analysis: A/B cursors, wheel zoom around the pointer, drag to pan, `[` `]` (Shift = 10 px), `Tab`, `A`, `Z`, t0/t1 fields. Lanes are drawn from min/max envelopes, so a one-sample spike survives at any zoom.
- Results for the A–B window: per channel min, max, peak-to-peak, mean, RMS and clipped samples; the power block of the Power analysis view (Vavg, Iavg, Pavg, Irms, Ppeak, energy, charge) when V and I are chosen; and **Measurements…**, the same 37 items as the Scope view but always computed by the app **on the A–B window** (the scope can only measure its whole screen). Windows above 4 M samples ask you to narrow them for measurements.
- **PNG** and **PNG (print)** (light colours) include a header (file, date, channels, points, Δt, window) and the results table below the plot; **CSV** writes the window of the visible channels (refused above 2 M rows); **Save .npz** writes all channels, bit-exact, in the layout above.
- Memory: volts are computed per visible channel (4 bytes per sample) and released when a channel is hidden. A 4-channel × 24 M-point file is about 400 MB of volts if every channel is visible, so hide channels you do not need.

### Command-line analyser

`tools/raw_analyzer.py` works on the same files without a browser, using the same code (`rigol/rawfile.py`), so the numbers equal the RAW viewer's:

```bash
python3.11 tools/raw_analyzer.py info DS1054Z_raw_20261130_151540.npz
python3.11 tools/raw_analyzer.py stats DS1054Z_raw_20261130_151540.npz --t0=100ms --t1=250ms --ch 1,4 --json
python3.11 tools/raw_analyzer.py export DS1054Z_raw_20261130_151540.npz --out pulse.csv --t0=1.0 --t1=1.2
python3.11 tools/raw_analyzer.py export DS1054Z_raw_20261130_151540.npz --out overview.csv --max-points 20000
python3.11 tools/raw_analyzer.py plot DS1054Z_raw_20261130_151540.npz --out overview.png   # needs matplotlib
```

Times are seconds or carry a unit (`250ms`, `1.5us`); write negative values as `--t0=-100ms`. `export` refuses more than 2 M rows unless you decimate (`--every N`, `--max-points N`) or pass `--force`. Errors are one line and exit code 2.

## Debug logging

```bash
python3.11 run.py --debug                      # log file in the default location
python3.11 run.py --debug --log-dir ~/my-logs  # choose the directory
./launch.command --debug                       # the launcher forwards its arguments
python3.11 ds1054z-cli.py --debug 192.168.1.100 info   # CLI: option goes before the IP
```

- One file per run, `ds1054z_YYYYMMDD_HHMMSS.log` (`ds1054z-cli_…` for the CLI), UTF-8, rotated at 5 MB (5 backups). The 20 newest runs are kept.
- Default directory: `~/Library/Logs/Rigol_DS1054Z` on macOS (visible in Console.app), `~/.local/state/rigol_ds1054z/logs` elsewhere. The path is printed at start-up.
- The file records DEBUG for `rigol.*` and `server.*`: every SCPI write and query with the reply, block lengths, RAW chunk ranges and timings, trigger status changes, reconnects, and the uvicorn access log. The first lines hold the arguments, Python version and scope target; `*IDN?` is logged once connected. Binary payloads are never logged (lengths only) and text replies are cut at 200 characters.
- The console stays at INFO. `DS1054Z_DEBUG=1` still prints the transport trace on the console.
- The **Logs** button in the top bar opens the log folder in Finder (or the file manager). It works only from the machine running the server; from another computer the server refuses. Without `--debug` it opens the folder with earlier logs, or says there is none yet.
- Without `--debug` no file is created. When testing on real hardware, run with `--debug` and keep the log if something fails.

## CLI

```bash
# Discovery
python3.11 ds1054z-cli.py discover                          # find scopes on the network

# Information
python3.11 ds1054z-cli.py 192.168.1.100 info                # model, serial, firmware
python3.11 ds1054z-cli.py 192.168.1.100 settings            # full scope state (channels, trigger, timebase)

# Control
python3.11 ds1054z-cli.py 192.168.1.100 run                 # start acquisition
python3.11 ds1054z-cli.py 192.168.1.100 stop                # stop acquisition
python3.11 ds1054z-cli.py 192.168.1.100 single              # arm single trigger

# Capture
python3.11 ds1054z-cli.py 192.168.1.100 screenshot          # save PNG
python3.11 ds1054z-cli.py 192.168.1.100 screenshot --invert # white background (for printing)
python3.11 ds1054z-cli.py 192.168.1.100 screenshot --grayscale
python3.11 ds1054z-cli.py 192.168.1.100 save-data           # export waveform CSV (active channels)
python3.11 ds1054z-cli.py 192.168.1.100 save-data --mode RAW --channels 1,2
python3.11 ds1054z-cli.py 192.168.1.100 raw-data --channels 1,4 --mdep 600000 --out capture.npz   # chunked RAW read
python3.11 ds1054z-cli.py 192.168.1.100 raw-data --channels 1,4 --single --out capture.npz        # arm and wait first

# Measurements
python3.11 ds1054z-cli.py 192.168.1.100 measure 1 freq      # read frequency on CH1
python3.11 ds1054z-cli.py 192.168.1.100 measure 2 vpp       # read Vpp on CH2

# SCPI
python3.11 ds1054z-cli.py 192.168.1.100 cmd ":TRIG:STAT?"   # send raw SCPI command
python3.11 ds1054z-cli.py 192.168.1.100 shell               # interactive SCPI shell

# Web GUI
python3.11 ds1054z-cli.py 192.168.1.100 web                 # launch the web server
```

## How It Works

The scope exposes SCPI commands over raw TCP on port 5555. The app connects directly — no VISA, no drivers, no VXI-11 (which is 27x slower).

**Backend** (Python 3.11 / FastAPI): one persistent TCP connection to the scope; a priority queue serializes all SCPI communication (the scope only handles one session at a time; user controls first, screenshots last). A shared acquisition manager owns the trigger watching, snapshots, RAW reads and a 5 s state poll, so N browser tabs cause no extra scope traffic. A capture is broadcast as soon as its waveforms are read; scope-side measurements (slow: ~0.4 s each) follow in a separate message while the scope is still stopped. The analysis engine (numpy) computes window statistics and drawing envelopes.

**Frontend** (vanilla JS ES modules / Canvas 2D, no build step): the scope view draws committed captures; the Power analysis view draws from a server-built min/max envelope so peaks survive at any zoom, even with 12 M points.

The scope parses each write as one SCPI program message, so **queries must be sent one per write** (two queries in one write come back as a single `;`-joined reply and the read times out). The transport never pipelines queries; setters may share a write with one trailing query.

There is **no continuous waveform streaming**: captures are trigger-driven. Idle traffic is just the 5 s state poll.

## Tests

```bash
pip3.11 install -r requirements-dev.txt
python3.11 -m pytest          # analysis golden values, RAW chunking, acquisition state machine, server end-to-end
```

## Project Structure

```
Rigol_DS1054Z/
├── run.py                  # Web server entry (auto-discover, IP, or --fake)
├── ds1054z-cli.py          # CLI (incl. raw-data), SCPI shell, discovery
├── tools/raw_analyzer.py   # offline analyser for saved .npz files (info, stats, export, plot)
├── launch.command          # macOS double-click launcher
├── requirements*.txt       # runtime (fastapi, uvicorn, numpy) / dev (pytest, httpx)
├── Docs/                   # your local copies of Rigol's manuals (PDFs are git-ignored)
├── screenshots/            # images used in this README
├── LICENSE                 # MIT
├── tests/                  # pytest suite + fixtures/ (a real 24 V capture)
│
├── rigol/                  # scope communication + analysis (no web code)
│   ├── transport.py        # one persistent raw-TCP SCPI socket, block reads, trailing-byte drain
│   ├── scheduler.py        # async priority queue (single SCPI session)
│   ├── scope.py            # DS1054Z high-level async API
│   ├── acquisition.py      # Single/Repeat/Free manager, trigger watcher, RAW flow
│   ├── raw_reader.py       # chunked RAW memory read
│   ├── logsetup.py         # console + --debug rotating file logging
│   ├── analysis.py         # window stats, envelope, npz/csv I/O (numpy)
│   ├── rawfile.py          # multi-channel files for the RAW viewer and the CLI analyser (numpy)
│   ├── measure.py          # the 37 scope measurements computed from the captured points (numpy)
│   ├── capture.py          # ScreenCapture container
│   ├── fake_scope.py       # hardware-free SCPI server (run.py --fake)
│   ├── waveform.py         # preamble + volt conversion helpers
│   └── discovery.py        # network discovery
│
├── server/
│   ├── app.py              # FastAPI routes, lifespan, analysis import/export
│   ├── ws_handler.py       # per-socket receive/command/analysis tasks
│   ├── hub.py              # client registry + broadcast
│   ├── analysis_service.py # shared current analysis capture
│   └── rawview_service.py  # the RAW viewer's open file
│
└── static/                 # browser frontend
    ├── index.html  style.css (theme tokens)  app.js  bus.js  theme.js  toast.js  popover.js
    ├── renderer.js layout.js cursors.js controls.js screenshot.js acquisition.js paramsync.js
    ├── measurements.js meas_catalog.js meas_picker.js canvas_export.js   # measurement panel, picker, Save Canvas
    ├── rawview/            # view.js results.js (the RAW viewer)
    └── analysis/           # view.js plot.js results.js params.js format.js export.js (dev.js with ?dev=1)
```

## Scope Configuration

On the oscilloscope: **Utility → IO Setting → LAN Config** — note the IP address. The scope must have a static IP or DHCP reservation for reliable connection.

Recommended firmware: **00.04.04.SP3** or later.

## Documentation

Rigol's official manuals are not redistributed here. Download them from Rigol's website (search for "DS1000Z programming guide"):
- Programming Guide: full SCPI command reference
- User Guide and Quick Guide
- MSO1000Z/DS1000Z datasheet

If you keep a local copy, put it in `Docs/` (ignored by git).

## Related Project

The same transport, scheduler and discovery modules can be reused for other Rigol instruments, for example the DL3021A electronic load.

## License

MIT — see [LICENSE](LICENSE). Changes are listed in [CHANGELOG.md](CHANGELOG.md). Not affiliated with or endorsed by RIGOL Technologies.
