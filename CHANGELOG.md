# Changelog

All notable changes to this project are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- GitHub Actions workflow that runs the test suite on Linux and macOS.
- Scope view: **measurement picker** (*Choose…*) for all 37 DS1054Z measurements, per displayed channel, each computed by the app (`rigol/measure.py`, instant) or read from the scope (`:MEAS:ITEM?`). Shows the cost of the scope queries ("N scope queries ≈ X s per capture"), shared with the Power analysis view.
- Scope view: **Save RAW (.npz)** — the full memory of every enabled channel of the stopped scope (progress, cancel); opens in the Power analysis view.
- Scope view: **Save Canvas** now includes a header with the acquisition settings and a table of the active measurements below the plot.
- Loading bar for scope measurements still being read (panel, status pill, Power analysis results); `?dev=1` worst-case demos for the panel.
- Fake scope: `meas_delay_s` (0.4 s per `:MEAS:ITEM?` with `run.py --fake`), `:MEAS:ITEM?` answered for all 37 items.

- **RAW viewer**: a third view for any `.npz` saved by the app (and the app's CSV export) with every channel — lane per channel plus P = v·i, A/B cursors, per-channel statistics, the power block, the 37 measurements computed by the app on the A–B window, PNG / PNG (print) / CSV / `.npz` export. *Save RAW* offers **Open in RAW viewer**.
- `tools/raw_analyzer.py`: `info`, `stats`, `export` and `plot` for saved files, without a browser.
- Toasts can carry an action button.

### Fixed (review of this work)
- Delay/phase measurements no longer jump a period when an edge is cut by the screen start. When both channels run at the same frequency (periods within 5 %) the delay is folded into (-T/2, T/2] and the phase is delay/T × 360° in (-180°, 180°] (T = the like-polarity period of the first channel); otherwise the delay is to the second channel's first like-polarity edge at or after the first's and the phase is undefined, shown as "—".
- Vtop/Vbase no longer fall back to the extremes under modest noise: a continuous, density-weighted level (exact on clean signals, bounded steps on a square-to-triangle morph, ≤ ~0.15 code bias on sub-code noise).
- Variance shows no SI prefix on squared units (2.50e-3 V², not "2.50 mV²").
- The RAW viewer only treats two channels as V/I when the file says so; the CSV header carries units; a CH1+CH2 Save RAW is all volts.
- Save RAW downloads only in the tab that started it, no longer blocks that tab's other messages, and its button recovers after a reconnect.
- Each RAW viewer tab keeps its own lanes, V/I pair and measurements.
- A rejected Power analysis import never changes the server state; the RAW viewer CSV refuses an empty channel selection and leaves p_W out when the pair has a hidden channel.
- Malformed `.npz` uploads are a 400 with a clear message (not a 500), non-finite `dt`/`t0` and oversized archives are refused by both importers; `scope_params` survive re-saving.
- `raw_analyzer.py export` never truncates an existing file on a refused export; unreadable times are one-line errors.
- Clipped samples are flagged next to app measurements (panel, Save Canvas, RAW viewer); Save Canvas uses the capture's own V/div/probe/coupling; a link error while reading scope values keeps the capture.
- Edge search is vectorised (a noisy 4 M-sample window is measured in well under 2 s).

### Changed
- The latest-only window/view request worker and the envelope bucketing are shared by Power analysis and the RAW viewer; `plot.js` takes its lanes as a parameter (Power analysis looks the same).
- README screenshots are light-theme only and cover the new Scope view features; new README section on saving and analysing RAW data.
- A Single/Repeat capture is now shown as soon as its waveforms are read (about 1 s after the stop); scope measurements arrive afterwards in `capture_params` instead of delaying the image by ~0.4 s per item (about 10 s with the 18 default queries). Repeat re-arms only after they are read.
- Measurements default to the **app**: a fresh install sends no `:MEAS:ITEM?` at all. Existing users keep their six items (Freq, Period, Vpp, Vrms, Vmax, Vmin) but now computed by the app; switch the default source to *Scope* in the picker to get the scope's own values back.
- `.npz` files saved from the Scope view store V and I once (`raw_ch<n>`), not twice.
- The right-hand panel of the Scope view is 280 px wide (was 240) so more measurement columns fit.

### Fixed
- Single/Repeat captures never appeared at slow timebases: after `:SING` the scope reports RUN while it fills the pre-trigger memory, and the app took that for someone pressing RUN and switched to Free mode. RUN now counts as a manual RUN only when it outlasts a whole screen. The fake scope reproduces the RUN phase.
- `--debug` log files no longer repeat uvicorn lines.

## [0.1.0] - 2026-11-18

First usable release.

### Added
- Scope view: channel, timebase and trigger controls, trigger-driven Single/Repeat/Free captures, measurements, X/Y cursors, protocol decoder config, screenshots and exports.
- Power analysis view: V, I and P = v·i lanes with A/B window cursors; average and RMS V and I, average power (and Prms), peak power, energy (J, mWh), charge (mAh), pulse statistics; PNG, CSV and `.npz` export and import.
- RAW memory reads (6 k to 12 M points) in 250 000-point chunks.
- Built-in fake scope (`run.py --fake`) for development and tests without hardware.
- `--debug` file logging with a full SCPI trace, `--log-dir`, and a **Logs** button that opens the log folder.
- Command-line interface with discovery, SCPI shell and `raw-data`.
- Light, dark and system themes.
- pytest suite (73 tests), MIT license.

### Fixed
- NORM waveform reads timed out on the real scope: the DS1054Z answers two queries sent in one write with a single `;`-joined reply, so the transport now sends one query per write.

[Unreleased]: https://github.com/budenga/Rigol-DS1054Z-Web-Remote-GUI/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/budenga/Rigol-DS1054Z-Web-Remote-GUI/releases/tag/v0.1.0
