/**
 * measurements.js — the Measurements panel of the Scope view.
 *
 * Rows = the measurements the user picked (meas_picker.js, 37 to choose from), columns = the
 * displayed channels. Each item has a source:
 *   App    computed by the server from the captured points; arrives *with* the capture
 *   Scope  `:MEAS:ITEM?`, the scope's own value (~0.4 s each); arrives after the image, in
 *          `capture_params`, with a loading bar while it is being read
 * "Measure on capture" stays the master switch (off = nothing is measured, App or Scope).
 * The selection persists in localStorage (`ds1054z.meas.v2`); the old six-item selection
 * (Freq, Period, Vpp, Vrms, Vmax, Vmin) is the default, now sourced from the app.
 */

import { formatMeasurement, ALL_ITEMS, itemInfo, specKey } from './meas_catalog.js';
import { loadPref, savePref, on } from './bus.js';
import { registerParamSource, registerAppParamSource, syncParams } from './paramsync.js';
import { initMeasPicker } from './meas_picker.js';

const STORE = 'ds1054z.meas.v2';
const DEFAULT_ITEMS = ['FREQuency', 'PERiod', 'VPP', 'VRMS', 'VMAX', 'VMIN'];
const CH_NAMES = [1, 2, 3, 4];

let _tbody = null;
let _enabled = true;
let _chOn = [false, false, false, false];
/** {defaultSource: 'app'|'scope', sel: {ITEMNAME: {src: null|'app'|'scope', a, b}}} */
let _cfg = null;
/** the committed capture: {id, channels, app, scope, pending, done, total, eta, partial, meta} */
let _cap = null;
let _els = {};

// --- configuration -------------------------------------------------------------------

export function defaultConfig() {
    const sel = {};
    for (const it of DEFAULT_ITEMS) sel[it.toUpperCase()] = { src: null, a: 1, b: 2 };
    return { defaultSource: 'app', sel };
}

function _validConfig(c) {
    if (!c || typeof c !== 'object' || !c.sel || typeof c.sel !== 'object') return null;
    const out = { defaultSource: c.defaultSource === 'scope' ? 'scope' : 'app', sel: {} };
    for (const [k, e] of Object.entries(c.sel)) {
        const info = itemInfo(k);
        if (!info || !e || typeof e !== 'object') continue;
        const ok = (n) => Number.isInteger(n) && n >= 1 && n <= 4;
        const a = ok(e.a) ? e.a : 1;
        let b = ok(e.b) ? e.b : 2;
        if (b === a) b = a === 4 ? 3 : a + 1;
        out.sel[info.item.toUpperCase()] = { src: e.src === 'app' || e.src === 'scope' ? e.src : null, a, b };
    }
    return out;
}

export function getConfig() { return _cfg; }

export function isEnabled() { return _enabled; }

export function resolvedSource(item) {
    const e = _cfg.sel[item.toUpperCase()];
    return (e && e.src) || _cfg.defaultSource;
}

/** Apply a change to the selection (the picker calls this), persist and re-sync. */
export function editConfig(mutator) {
    mutator(_cfg);
    savePref(STORE, _cfg);
    syncParams();
    _renderTable();
}

export function resetConfig() {
    editConfig((c) => { const d = defaultConfig(); c.defaultSource = d.defaultSource; c.sel = d.sel; });
}

/** [{item, info, src, a, b}] in catalogue order. */
function _selected() {
    const out = [];
    for (const info of ALL_ITEMS) {
        const e = _cfg.sel[info.item.toUpperCase()];
        if (e) out.push({ item: info.item, info, src: resolvedSource(info.item), a: e.a, b: e.b });
    }
    return out;
}

/** The specs of the current selection for one source kind, on the displayed channels. */
function _specsFor(kind) {
    const out = [];
    if (!_enabled) return out;
    for (const s of _selected()) {
        if (s.src !== kind) continue;
        if (s.info.two) {
            if (_chOn[s.a - 1] && _chOn[s.b - 1]) out.push(specKey(s.item, s.a, s.b));
        } else {
            for (const ch of CH_NAMES) if (_chOn[ch - 1]) out.push(specKey(s.item, ch));
        }
    }
    return out;
}

// --- init ----------------------------------------------------------------------------

export function initMeasurements() {
    _tbody = document.getElementById('meas-tbody');
    _els = {
        note: document.getElementById('meas-note'),
        progress: document.getElementById('meas-progress'),
        progText: document.getElementById('meas-progress-text'),
        progBar: document.getElementById('meas-progress-bar'),
        chooseBtn: document.getElementById('meas-choose'),
        pop: document.getElementById('meas-pop'),
    };
    _enabled = loadPref('ds1054z.measOnCapture', true);
    _cfg = _validConfig(loadPref(STORE, null)) || defaultConfig();
    const cb = document.getElementById('meas-enable');
    if (cb) {
        cb.checked = _enabled;
        cb.addEventListener('change', () => {
            _enabled = cb.checked;
            savePref('ds1054z.measOnCapture', _enabled);
            syncParams();
            _renderTable();
        });
    }
    registerParamSource(() => _specsFor('scope'));
    registerAppParamSource(() => _specsFor('app'));
    initMeasPicker({
        button: _els.chooseBtn, pop: _els.pop, getConfig, editConfig, resetConfig, resolvedSource,
    });
    on('capture_params_progress', _onProgress);
    on('capture_params', _onParams);
    on('capture_app_params', _onAppParams);
    _renderTable();
    syncParams();
}

/** Track which channels are displayed (to query only those). */
export function updateMeasurementChannels(state) {
    const now = CH_NAMES.map((ch) => !!state[`ch${ch}`]?.on);
    if (now.join() !== _chOn.join()) {
        _chOn = now;
        syncParams();
        _renderTable();
    }
}

// --- captures ------------------------------------------------------------------------

/** A capture was committed (its image is drawn). @param {object} cap the `capture` message data */
export function updateMeasurements(cap) {
    _cap = {
        id: cap.id,
        channels: cap.channels || [],
        app: cap.app_params || {},
        clipped: cap.clipped || {},
        scope: cap.scope_params || {},
        pending: !!cap.params_pending,
        total: cap.params_total || 0,
        done: 0,
        eta: null,
        partial: false,
        meta: cap,
    };
    _renderTable();
    _renderProgress();
}

function _onProgress(d) {
    if (!_cap || d.id !== _cap.id) return;                   // a stale capture
    _cap.done = d.done;
    _cap.total = d.total;
    _cap.eta = d.eta_s;
    _renderProgress();
}

function _onParams(d) {
    if (!_cap || d.id !== _cap.id) return;
    _cap.scope = d.scope_params || {};
    _cap.pending = false;
    _cap.partial = !!d.partial;
    _renderTable();
    _renderProgress();
}

function _onAppParams(d) {
    if (!_cap || d.id !== _cap.id) return;
    _cap.app = d.app_params || {};
    _renderTable();
}

// --- rendering -----------------------------------------------------------------------

function _esc(s) {
    return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/** What the table shows for one spec: {text, pending, undefinedValue}. */
function _cell(item, spec, src) {
    if (!_enabled || !_cap) return { text: '—', pending: false };
    const pool = src === 'scope' ? _cap.scope : _cap.app;
    if (spec in pool) return { text: formatMeasurement(item, pool[spec]), pending: false };
    if (src === 'scope' && _cap.pending) return { text: '…', pending: true };   // still to come
    return { text: '—', pending: false };
}

/** Samples of CH<ch> the ADC clipped in the capture on screen (0 when unknown). */
function _clippedOf(ch) {
    return (_cap && _cap.clipped && _cap.clipped[String(ch)]) || 0;
}

function _labelHtml(s) {
    const tag = s.src === 'scope' ? '<span class="ml-tag" title="Read from the scope (:MEAS:ITEM?)">scope</span>' : '';
    const full = `${s.info.group}: ${s.info.label}${s.src === 'scope' ? ' (from the scope)' : ' (computed by the app)'}`;
    return `<td class="meas-label" title="${_esc(full)}"><span class="ml-name">${_esc(s.info.label)}</span>${tag}</td>`;
}

function _renderTable() {
    if (!_tbody || !_cfg) return;
    const rows = _selected();
    const html = [];
    for (const s of rows) {
        if (s.info.two) {
            const spec = specKey(s.item, s.a, s.b);
            const c = _cell(s.item, spec, s.src);
            const pair = `CH${s.a}→CH${s.b}`;
            html.push(`<tr>${_labelHtml(s)}<td class="meas-pair${c.pending ? ' pending' : ''}" colspan="4" title="${_esc(pair)}">` +
                `<span class="mp-pair">${pair}</span> ${_esc(c.text)}</td></tr>`);
            continue;
        }
        const cells = CH_NAMES.map((ch) => {
            const c = _cell(s.item, specKey(s.item, ch), s.src);
            const text = _chOn[ch - 1] || (_cap && _cap.channels.includes(ch)) ? c.text : '—';
            const nclip = s.src === 'app' ? _clippedOf(ch) : 0;          // app values ignore clipped samples
            const warn = nclip ? ` clip` : '';
            const title = nclip ? `${text}: ${nclip.toLocaleString('en-US')} clipped samples ignored` : text;
            return `<td class="meas-ch${ch}${c.pending ? ' pending' : ''}${warn}" title="${_esc(title)}">${_esc(text)}</td>`;
        });
        html.push(`<tr>${_labelHtml(s)}${cells.join('')}</tr>`);
    }
    if (!rows.length) {
        html.push('<tr><td colspan="5" class="meas-empty">Nothing selected. Use “Choose…”.</td></tr>');
    }
    _tbody.innerHTML = html.join('');
    _renderNote();
}

function _renderNote() {
    if (!_els.note) return;
    let msg;
    if (!_enabled) msg = 'Not measured (switched off).';
    else if (!_cap) msg = 'Values appear with the next capture.';
    else {
        msg = 'Whole screen, at capture time.';
        const missing = _specsFor('scope').some((sp) => !(sp in _cap.scope)) && !_cap.pending;
        if (_cap.partial) msg = 'Scope values were interrupted; capture again for the rest.';
        else if (missing) msg = 'New scope items are read with the next capture.';
        // the clipped explanation stays whatever else the note says: the cells stay amber
        const clipped = _cap.channels.filter((ch) => _clippedOf(ch) > 0 && _selected().some((s) => s.src === 'app' && !s.info.two));
        if (clipped.length) {
            msg += ` ⚠ Amber: ${clipped.map((ch) => `CH${ch} has ${_clippedOf(ch).toLocaleString('en-US')} clipped samples`).join(', ')}; app values ignore them.`;
        }
    }
    _els.note.textContent = msg;
}

function _renderProgress() {
    const box = _els.progress;
    if (!box) return;
    const show = !!(_cap && _cap.pending && _cap.total > 0 && _enabled);
    box.hidden = !show;
    if (!show) return;
    const eta = _cap.eta != null && _cap.done > 0 ? ` · ~${Math.max(0, Math.ceil(_cap.eta))} s` : '';
    _els.progText.textContent = `Scope measurements ${_cap.done}/${_cap.total}${eta}`;
    _els.progBar.style.transform = `scaleX(${_cap.total ? _cap.done / _cap.total : 0})`;
}

// --- for Save Canvas ------------------------------------------------------------------

/**
 * Exactly what the panel shows for the committed capture, for the PNG export.
 * @returns {{id:number, channels:number[], pending:boolean, partial:boolean, enabled:boolean,
 *            rows:{label:string, unit:string, src:string, two:boolean, pair?:string, cells:{ch:number,text:string}[], text?:string}[]}|null}
 */
export function getMeasurementTable() {
    if (!_cap || !_cfg) return null;
    const channels = _cap.channels;
    const rows = _selected().map((s) => {
        if (s.info.two) {
            const c = _cell(s.item, specKey(s.item, s.a, s.b), s.src);
            return { label: s.info.label, unit: s.info.unit, src: s.src, two: true, pair: `CH${s.a}→CH${s.b}`, text: c.text, cells: [] };
        }
        const cells = channels.map((ch) => ({
            ch, text: _cell(s.item, specKey(s.item, ch), s.src).text, clipped: s.src === 'app' ? _clippedOf(ch) : 0,
        }));
        return { label: s.info.label, unit: s.info.unit, src: s.src, two: false, cells };
    });
    return { id: _cap.id, channels, pending: _cap.pending, partial: _cap.partial, enabled: _enabled, rows, meta: _cap.meta,
             clipped: Object.fromEntries(channels.map((ch) => [ch, _clippedOf(ch)])) };
}

// --- dev (?dev=1): worst-case data for the panel, in memory only (nothing is saved or sent) ---

/** @param {{pending?:boolean}} [opts] all 37 items on all four channels, extreme values, half from the scope */
export function devShowWorstCase(opts = {}) {
    _enabled = true;
    _cfg = { defaultSource: 'app', sel: {} };
    ALL_ITEMS.forEach((info, k) => {
        _cfg.sel[info.item.toUpperCase()] = { src: k % 2 ? 'scope' : null, a: 1 + (k % 4), b: 1 + ((k + 1) % 4) };
    });
    const extreme = [1.2345e308, 1e-300, -9.9999e99, 0, 123456789.123, -1e-15, null, NaN, 0.5, 3, 1.5e-9, 42];
    const app = {};
    const scope = {};
    let n = 0;
    for (const s of _selected()) {
        const specs = s.info.two ? [specKey(s.item, s.a, s.b)] : CH_NAMES.map((ch) => specKey(s.item, ch));
        for (const sp of specs) {
            const val = extreme[n++ % extreme.length];
            if (s.src === 'scope') scope[sp] = val; else app[sp] = val;
        }
    }
    const pending = !!opts.pending;
    updateMeasurements({ id: 1, channels: [1, 2, 3, 4], app_params: app, scope_params: pending ? {} : scope,
                         params_pending: pending, params_total: 18 });
    if (pending) _onProgress({ id: 1, done: 7, total: 18, eta_s: 4.5 });
}
