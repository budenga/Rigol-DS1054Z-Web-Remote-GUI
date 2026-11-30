/**
 * view.js (RAW viewer) — a third top-level view for any .npz saved by the app, with every channel
 * in the file. Same tools as Power analysis (A/B cursors, wheel zoom, drag pan, keyboard), one lane
 * per visible channel plus an optional P = v·i lane, per-channel statistics, the power block and
 * gated app measurements for the A–B window, PNG / PNG (print) / CSV / Save .npz.
 *
 * The file lives in the server (RawViewService), separate from the Power analysis capture:
 * opening one here never changes the other view. Client → server: rawview_config / _window / _view.
 * Server → client: rawview_state / _meta / _stats / _envelope.
 */

import { sendMessage } from '../app.js';
import { on, emit, loadPref, savePref } from '../bus.js';
import { toast } from '../toast.js';
import { themeColors, lightColors } from '../theme.js';
import { openPopover, closePopover } from '../popover.js';
import { throttle, debounce } from '../timing.js';
import { Plot } from '../analysis/plot.js';
import { composePng, downloadBlob, fetchOk, stamp } from '../analysis/export.js';
import { formatTime, parseTime, formatInt } from '../analysis/format.js';
import { initMeasPicker } from '../meas_picker.js';
import { specKey, itemInfo } from '../meas_catalog.js';
import { renderChannels, renderPower, renderMeas, pngBlocks } from './results.js';

const $ = (id) => document.getElementById(id);
const MEAS_STORE = 'ds1054z.rawview.meas.v1';
const DEFAULT_MEAS = ['VMAX', 'VMIN', 'VPP', 'VRMS', 'PERiod', 'FREQuency'];

let plot = null;
let colors = null;
let meta = null;                      // rawview_meta of the open file
let rs = { has_file: false, rev: 0, v_ch: null, i_ch: null, visible: [], meas: [], i_threshold: 1, last_dump_id: null };
let stats = null;
let tabId = null;                    // this tab's id on the server: HTTP exports use its lanes and V/I pair
let reqW = 0;
let reqV = 0;
let cfg = null;                       // {defaultSource, sel: {ITEM: {src, a, b}}} (picker format; always app)
let els = {};

const isVisible = () => !els.view.hidden;

// --- measurement selection ---

function _defaultCfg() {
    const sel = {};
    for (const it of DEFAULT_MEAS) sel[it.toUpperCase()] = { src: null, a: 1, b: 2 };
    return { defaultSource: 'app', sel };
}

function _loadCfg() {
    const c = loadPref(MEAS_STORE, null);
    if (!c || typeof c !== 'object' || !c.sel || typeof c.sel !== 'object') return _defaultCfg();
    const out = { defaultSource: 'app', sel: {} };
    for (const [k, e] of Object.entries(c.sel)) {
        const info = itemInfo(k);
        if (!info) continue;
        const ok = (n) => Number.isInteger(n) && n >= 1 && n <= 4;
        const a = ok(e?.a) ? e.a : 1;
        let b = ok(e?.b) ? e.b : 2;
        if (b === a) b = a === 4 ? 3 : a + 1;
        out.sel[info.item.toUpperCase()] = { src: null, a, b };
    }
    return out;
}

/** The specs the server should measure on the window: items x visible channels (pairs for two-source). */
function _desiredMeas(visible = rs.visible) {
    const out = [];
    const chs = meta ? meta.channels : [];
    for (const [key, e] of Object.entries(cfg.sel)) {
        const info = itemInfo(key);
        if (!info) continue;
        if (info.two) {
            if (chs.includes(e.a) && chs.includes(e.b)) out.push(specKey(info.item, e.a, e.b));
        } else {
            for (const ch of visible) out.push(specKey(info.item, ch));
        }
    }
    return out;
}

// --- init ---

export function initRawView() {
    els = {
        view: $('view-rawview'), canvas: $('rv-canvas'), empty: $('rv-empty'), info: $('rv-info'),
        t0: $('rv-t0'), t1: $('rv-t1'), ithr: $('rv-ithr'), chips: $('rv-chips'),
        pairBtn: $('rv-pair-btn'), pairPop: $('rv-pair-pop'), vch: $('rv-vch'), ich: $('rv-ich'),
        file: $('rv-file'), openLast: $('rv-open-last'), chTable: $('rv-ch-table'),
        powerCard: $('rv-power-card'), powerBody: $('rv-power-body'), powerMeta: $('rv-power-meta'),
        measCard: $('rv-meas-card'), measTable: $('rv-meas-table'), measNote: $('rv-meas-note'),
        resultsMeta: $('rv-results-meta'), note: $('rv-note'),
    };
    colors = themeColors();
    cfg = _loadCfg();

    plot = new Plot(els.canvas, {
        getColors: () => colors,
        onWindow: (a, b, final) => {
            _syncInputs();
            if (final) flushWindow(a, b); else sendWindowThrottled(a, b);
        },
        onView: () => requestViewDebounced(),
    }, []);
    const sendWindowThrottled = throttle((a, b) => flushWindow(a, b), 50);

    initMeasPicker({
        button: $('rv-meas-btn'), pop: $('rv-meas-pop'), hideSource: true,
        getConfig: () => cfg,
        resolvedSource: () => 'app',
        editConfig: (mut) => { mut(cfg); savePref(MEAS_STORE, cfg); _pushConfig(); },
        resetConfig: () => { cfg = _defaultCfg(); savePref(MEAS_STORE, cfg); _pushConfig(); },
    });

    _bindToolbar();
    _bindUnderBar();
    _bindKeys();

    on('rawview_meta', _onMeta);
    on('rawview_state', _onState);
    on('rawview_stats', _onStats);
    on('rawview_envelope', _onEnvelope);
    on('rawview_open_dump', (id) => openDump(id));
    document.addEventListener('themechange', () => { colors = themeColors(); plot.draw(); });
    _render();
}

/** Called when the view becomes visible. */
export function onRawViewActive() {
    plot?._resize();
    if (meta) requestViewDebounced();
}

// --- server messages ---

function _onMeta(m) {
    const wasFull = !meta || _windowIsFull();
    const newFile = !meta || meta.rev !== m.rev;
    meta = m;
    stats = null;
    if (newFile) plot.setView(m.t_start, m.t_end);
    plot.setCapture({ t_start: m.t_start, t_end: m.t_end, dt: m.dt, n: m.n });
    if (wasFull || newFile) plot.setWindow(m.t_start, m.t_end);
    els.empty.hidden = true;
    els.info.hidden = false;
    els.info.textContent = `${m.name || 'file'} · ${formatInt(m.n)} pts · Δt ${formatTime(m.dt, 4)}/sample`;
    plot.setLanes(_lanes());
    // a new file (or a reconnect): tell the server which measurements this tab wants. Done here and on
    // the user's own edits only, never in reaction to the state echo: two tabs with different
    // selections would otherwise overwrite each other's specs forever.
    sendMessage({ type: 'rawview_config', meas: _desiredMeas(newFile ? m.channels : rs.visible) });
    flushWindow(plot.win.a, plot.win.b);
    requestView();
    _syncInputs();
    _render();
}

function _onState(s) {
    const old = rs;
    rs = s;
    if (s.tab) tabId = s.tab;
    if (document.activeElement !== els.ithr) els.ithr.value = String(s.i_threshold);
    const lanesChanged = JSON.stringify([old.visible, old.v_ch, old.i_ch]) !== JSON.stringify([s.visible, s.v_ch, s.i_ch]);
    if (meta && s.has_file) {
        if (lanesChanged || old.rev !== s.rev) {
            plot.setLanes(_lanes());
            flushWindow(plot.win.a, plot.win.b);
            requestView();
        } else if (JSON.stringify(old.meas) !== JSON.stringify(s.meas) || old.i_threshold !== s.i_threshold) {
            flushWindow(plot.win.a, plot.win.b);               // new specs or threshold: measure the window again
        }
    }
    els.openLast.hidden = s.last_dump_id == null;
    _render();
}

function _onStats(d) {
    if (!meta || d.rev !== meta.rev || d.req < reqW) return;
    stats = d.stats;
    _renderResults();
}

function _onEnvelope(d) {
    if (!meta || d.rev !== meta.rev || d.req < reqV) return;
    plot.setEnvelope(d.env);
}

// --- requests ---

function flushWindow(a, b) {
    if (!meta) return;
    sendMessage({ type: 'rawview_window', req: ++reqW, t0: a, t1: b });
}

function requestView() {
    if (!meta) return;
    sendMessage({ type: 'rawview_view', req: ++reqV, t0: plot.view.v0, t1: plot.view.v1, width: plot.plotWidth });
}
const requestViewDebounced = debounce(() => requestView(), 50);

function _pushConfig(extra = {}) {
    sendMessage({ type: 'rawview_config', visible: rs.visible, v_ch: rs.v_ch, i_ch: rs.i_ch,
                  meas: _desiredMeas(), ...extra });
}

// --- rendering ---

function _lanes() {
    const lanes = rs.visible.map((c) => ({
        id: `ch${c}`, label: `CH${c}`, unit: c === rs.i_ch ? 'A' : 'V', token: `ch${c}`,
    }));
    if (rs.v_ch != null && rs.i_ch != null) lanes.push({ id: 'p', label: 'P', unit: 'W', token: 'math' });
    return lanes;
}

function _windowIsFull() {
    if (!meta) return true;
    const h = meta.dt / 2;
    return Math.abs(plot.win.a - meta.t_start) < h && Math.abs(plot.win.b - meta.t_end) < h;
}

function _render() {
    const has = !!meta;
    els.empty.hidden = has;
    _renderChips();
    els.pairBtn.textContent = rs.v_ch != null && rs.i_ch != null ? `V: CH${rs.v_ch} · I: CH${rs.i_ch}` : 'V / I: none';
    els.pairBtn.disabled = !has;
    $('rv-meas-btn').disabled = !has;
    _renderResults();
}

function _renderChips() {
    const chs = meta ? meta.channels : [];
    els.chips.innerHTML = chs.map((c) =>
        `<button class="rv-chip ch${c}" data-ch="${c}" aria-pressed="${rs.visible.includes(c)}" title="Show / hide CH${c}">CH${c}</button>`).join('');
}

function _renderResults() {
    if (!meta) {
        els.chTable.innerHTML = '';
        els.powerCard.hidden = true;
        els.measCard.hidden = true;
        els.resultsMeta.textContent = '';
        els.note.textContent = '';
        return;
    }
    renderChannels(els.chTable, stats, rs);
    els.resultsMeta.textContent = stats && stats.n_window
        ? `Δt ${formatTime(stats.n_window * meta.dt, 4)} · ${formatInt(stats.n_window)} samples` : (stats ? 'empty window' : '');
    const hasPower = rs.v_ch != null && rs.i_ch != null;
    els.powerCard.hidden = !hasPower;
    if (hasPower) {
        renderPower(els.powerBody, stats?.power);
        els.powerMeta.textContent = `V CH${rs.v_ch} · I CH${rs.i_ch}`;
    }
    const n = renderMeas(els.measTable, stats, cfg, rs, meta.channels);
    els.measCard.hidden = n === 0;
    const clipped = rs.visible.filter((ch) => (stats?.channels?.[ch]?.n_clipped || 0) > 0);
    els.measNote.textContent = stats?.measure_error || ('Computed by the app on the A–B window.'
        + (clipped.length ? ` ⚠ Amber: ${clipped.map((ch) => `CH${ch} has ${formatInt(stats.channels[ch].n_clipped)} clipped samples`).join(', ')} (ignored).` : ''));
    els.measNote.classList.toggle('warn', !!stats?.measure_error);
    const m = meta.meta || {};
    const parts = [];
    if (meta.source === 'raw' && m.bytes_per_s) parts.push(`RAW read at ${(m.bytes_per_s / 1e6).toFixed(2)} MB/s`);
    if (m.srate) parts.push(`${(m.srate / 1e6).toFixed(3)} MSa/s`);
    els.note.textContent = parts.join(' · ');
}

function _syncInputs() {
    if (document.activeElement !== els.t0) { els.t0.value = formatTime(plot.win.a); els.t0.classList.remove('invalid'); }
    if (document.activeElement !== els.t1) { els.t1.value = formatTime(plot.win.b); els.t1.classList.remove('invalid'); }
}

// --- opening files ---

async function _post(url, body) {
    let r;
    try {
        r = await fetch(url, { method: 'POST', body });
    } catch (e) {
        return { ok: false, error: `Upload failed: ${e.message}` };
    }
    try {
        return { status: r.status, ...(await r.json()) };
    } catch {
        return { ok: false, status: r.status, error: `Server answered ${r.status}` };
    }
}

async function openFile(file) {
    const r = await _post(`/rawview/import?${new URLSearchParams({ name: file.name })}`, file);
    if (!r.ok) { toast(r.error || 'Could not open the file', 'error'); return; }
    toast(`Opened ${file.name}`, 'ok');
}

/** Open the server's last Save RAW read (no upload); `id` of a specific one, else the latest. */
export async function openDump(id) {
    emit('request_view', 'rawview');
    const r = await _post(`/rawview/from-dump${id != null ? `?id=${id}` : ''}`);
    if (!r.ok) { toast(r.error || 'Could not open the RAW read', 'error'); return; }
    toast('Opened the last Save RAW read', 'ok');
}

// --- toolbar ---

function _bindToolbar() {
    const openDialog = () => els.file.click();
    $('rv-open').addEventListener('click', openDialog);
    $('rv-empty-open').addEventListener('click', openDialog);
    els.file.addEventListener('change', () => {
        const f = els.file.files[0];
        els.file.value = '';
        if (f) openFile(f);
    });
    els.openLast.addEventListener('click', () => openDump(null));

    els.chips.addEventListener('click', (e) => {
        const b = e.target.closest('button[data-ch]');
        if (!b) return;
        const ch = Number(b.dataset.ch);
        const vis = rs.visible.includes(ch) ? rs.visible.filter((c) => c !== ch) : [...rs.visible, ch].sort();
        if (!vis.length) { toast('Keep at least one channel visible', 'warn'); return; }
        rs = { ...rs, visible: vis };                      // the specs follow the visible channels
        _pushConfig();
    });

    els.pairBtn.addEventListener('click', () => {
        if (els.pairPop.classList.contains('open')) { closePopover(els.pairPop); return; }
        const opts = (meta ? meta.channels : []).map((c) => `<option value="${c}">CH${c}</option>`).join('');
        els.vch.innerHTML = opts;
        els.ich.innerHTML = opts;
        if (rs.v_ch != null) els.vch.value = String(rs.v_ch);
        if (rs.i_ch != null) els.ich.value = String(rs.i_ch);
        openPopover(els.pairPop, els.pairBtn);
    });
    $('rv-pair-apply').addEventListener('click', () => {
        const v = Number(els.vch.value), i = Number(els.ich.value);
        if (v === i) { toast('Voltage and current must be different channels', 'warn'); return; }
        _pushConfig({ v_ch: v, i_ch: i });
        closePopover(els.pairPop);
    });
    $('rv-pair-off').addEventListener('click', () => { _pushConfig({ v_ch: null, i_ch: null }); closePopover(els.pairPop); });

    els.ithr.addEventListener('change', () => {
        const v = parseFloat(els.ithr.value.replace(',', '.'));
        if (!Number.isFinite(v) || v < 0) { els.ithr.value = String(rs.i_threshold); return; }
        sendMessage({ type: 'rawview_config', i_threshold: v });       // the state echo re-requests the window
    });
}

function _bindUnderBar() {
    const apply = (which, el) => {
        const t = parseTime(el.value);
        if (!meta || !Number.isFinite(t)) { el.classList.add('invalid'); return; }
        const c = Math.max(meta.t_start, Math.min(meta.t_end, t));
        plot.setWindow(which === 'a' ? c : plot.win.a, which === 'b' ? c : plot.win.b);
        el.classList.remove('invalid');
        _syncInputs();
        flushWindow(plot.win.a, plot.win.b);
    };
    for (const [which, el] of [['a', els.t0], ['b', els.t1]]) {
        el.addEventListener('change', () => apply(which, el));
        el.addEventListener('keydown', (e) => { if (e.key === 'Enter') el.blur(); });
        el.addEventListener('blur', () => _syncInputs());
    }
    $('rv-all').addEventListener('click', windowAll);
    $('rv-zoomwin').addEventListener('click', () => { if (meta) plot.zoomToWindow(); });
    $('rv-resetzoom').addEventListener('click', () => { if (meta) plot.resetView(); });

    const guard = (fn) => async () => {
        if (!meta) { toast('Nothing open yet', 'warn'); return; }
        try { await fn(); } catch (e) { toast(e.message, 'error'); }
    };
    const png = (print) => async () => {
        const c = print ? lightColors() : colors;
        const blocks = pngBlocks({ meta, stats, rs, cfg, win: [plot.win.a, plot.win.b] });
        const blob = await composePng(plot, c, { ...blocks });
        downloadBlob(blob, `DS1054Z_rawview${print ? '_print' : ''}_${stamp()}.png`);
    };
    $('rv-png').addEventListener('click', guard(png(false)));
    $('rv-png-print').addEventListener('click', guard(png(true)));
    $('rv-csv').addEventListener('click', guard(async () => {
        const r = await fetchOk(`/rawview/export.csv?t0=${encodeURIComponent(plot.win.a)}&t1=${encodeURIComponent(plot.win.b)}&rev=${meta.rev}&tab=${encodeURIComponent(tabId || '')}`);
        downloadBlob(await r.blob(), `DS1054Z_rawview_${stamp()}.csv`);
    }));
    $('rv-npz').addEventListener('click', guard(async () => {
        const r = await fetchOk(`/rawview/export.npz?rev=${meta.rev}&tab=${encodeURIComponent(tabId || '')}`);
        downloadBlob(await r.blob(), `DS1054Z_raw_${stamp()}.npz`);
    }));
}

function windowAll() {
    if (!meta) return;
    plot.setWindow(meta.t_start, meta.t_end);
    _syncInputs();
    flushWindow(plot.win.a, plot.win.b);
}

// --- keyboard (only while this view is visible; ignored inside inputs) ---

function _bindKeys() {
    document.addEventListener('keydown', (e) => {
        if (!isVisible() || e.metaKey || e.ctrlKey || e.altKey) return;
        const t = e.target;
        if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
        if (e.key === '[' || e.key === ']') {
            e.preventDefault();
            plot.moveActiveCursor((e.key === ']' ? 1 : -1) * (e.shiftKey ? 10 : 1));
            _syncInputs();
        } else if (e.key === 'Tab' && !e.shiftKey && (t === document.body || t === els.canvas)) {
            e.preventDefault();
            plot.switchActiveCursor();
        } else if (e.key === 'a' || e.key === 'A') {
            e.preventDefault();
            windowAll();
        } else if (e.key === 'z' || e.key === 'Z') {
            e.preventDefault();
            if (meta) plot.zoomToWindow();
        }
    });
}
