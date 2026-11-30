/**
 * screenshot.js — Screenshot overlay and save functions for Rigol DS1054Z Web Remote.
 *
 * Features:
 * - Toggle button to show/hide screenshot overlay on the canvas
 * - Opacity slider (0-100%)
 * - Receive screenshot data (base64 PNG) from WebSocket
 * - Save buttons: screenshot (normal, inverted, grayscale), canvas PNG, CSV data
 */

import { sendMessage } from './app.js';
import {
    setScreenshotImage,
    setScreenshotVisible,
    setScreenshotOpacity,
    getChannelData,
    getChannelStates,
} from './renderer.js';
import { composeCanvasPng } from './canvas_export.js';
import { getMeasurementTable } from './measurements.js';
import { formatSI } from './controls.js';
import { on, emit } from './bus.js';
import { toast } from './toast.js';

let _overlayVisible = false;
let _currentImg = null;

/**
 * Initialise the screenshot module. Call once after DOM ready.
 */
export function initScreenshot() {
    // Toggle
    const toggle = document.getElementById('screenshot-toggle');
    const opacityRow = document.getElementById('opacity-row');
    toggle.addEventListener('change', () => {
        _overlayVisible = toggle.checked;
        setScreenshotVisible(_overlayVisible);
        opacityRow.style.display = _overlayVisible ? 'flex' : 'none';

        // If enabling and we have no screenshot yet, request one
        if (_overlayVisible && !_currentImg) {
            sendMessage({ type: 'screenshot', args: {} });
        }
    });

    // Opacity slider
    const slider = document.getElementById('opacity-slider');
    const sliderVal = document.getElementById('opacity-val');
    slider.addEventListener('input', () => {
        const pct = parseInt(slider.value, 10);
        sliderVal.textContent = pct + '%';
        setScreenshotOpacity(pct / 100);
    });

    // Save buttons
    document.getElementById('btn-screenshot').addEventListener('click', () => {
        sendMessage({ type: 'screenshot', args: {} });
    });
    document.getElementById('btn-screenshot-inv').addEventListener('click', () => {
        sendMessage({ type: 'screenshot', args: { invert: true } });
    });
    document.getElementById('btn-screenshot-gray').addEventListener('click', () => {
        sendMessage({ type: 'screenshot', args: { grayscale: true } });
    });
    document.getElementById('btn-save-canvas').addEventListener('click', _saveCanvas);
    document.getElementById('btn-save-csv').addEventListener('click', _saveCSV);
    _initSaveRaw();
}

// --- Save RAW (.npz): the whole memory of every enabled channel of the stopped scope ---

let _rawBusy = false;
let _rawReq = null;                   // id of the Save RAW this tab started; other tabs' reads are not ours
let _lostTimer = 0;                   // after a reconnect: if none of our own progress arrives, the read is gone
let _progressSinceReconnect = true;   // a raw_dump_progress with our request id arrived since the last reconnect
let _acq = null;

function _initSaveRaw() {
    const btn = document.getElementById('btn-save-raw');
    const box = document.getElementById('raw-save-status');
    const text = document.getElementById('raw-save-text');
    const bar = document.getElementById('raw-save-bar');
    btn.addEventListener('click', () => {
        if (btn.disabled) return;
        _rawBusy = true;
        _progressSinceReconnect = true;
        _rawReq = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
        _setRawProgress(text, bar, box, 'Reading RAW memory…', 0);
        if (!sendMessage({ type: 'raw_save', req: _rawReq })) {
            _rawBusy = false;
            box.hidden = true;
            toast('Not connected to the server', 'error');
        }
        _renderRawButton(btn);
    });
    document.getElementById('raw-save-cancel').addEventListener('click', () => {
        sendMessage({ type: 'raw_cancel' });
    });
    const lost = () => {                  // our read is not running any more and no file is coming
        clearTimeout(_lostTimer);
        if (!_rawBusy) return;
        _rawBusy = false;
        _rawReq = null;
        box.hidden = true;
        _renderRawButton(btn);
        toast('The RAW read finished while the connection was down. Open it with "Open last Save RAW" in the RAW viewer.', 'warn', 12000);
    };
    on('acq_state', (s) => {
        _acq = s;
        // After a reconnect our read counts as alive only once a progress message with our request id arrives
        // (a busy scope may be someone else's read). A state that says "not busy" ends the wait at once.
        if (_rawBusy && !_progressSinceReconnect && !s.busy_raw) lost();
        _renderRawButton(btn);
    });
    on('ws_open', () => {                 // keep our request id: a read still running will report to it
        if (!_rawBusy) return;
        _progressSinceReconnect = false;
        clearTimeout(_lostTimer);
        _lostTimer = setTimeout(() => { if (!_progressSinceReconnect) lost(); }, 10000);
    });
    on('raw_dump_end', (d) => {           // refused, failed or cancelled: no file follows
        if (d.req !== _rawReq) return;
        clearTimeout(_lostTimer);
        _rawBusy = false;
        box.hidden = true;
        _renderRawButton(btn);
    });
    on('raw_dump_progress', (d) => {
        if (!_rawBusy || d.req !== _rawReq) return;
        _progressSinceReconnect = true;
        clearTimeout(_lostTimer);
        const idx = Math.max(0, (d.channels || []).indexOf(d.ch));
        const nch = Math.max(1, (d.channels || []).length);
        const frac = Math.min(1, (idx + d.done / d.total) / nch);
        _setRawProgress(text, bar, box,
            `Reading RAW… CH${d.ch} ${Math.round(100 * d.done / d.total)} % · ETA ${d.eta_s.toFixed(1)} s`, frac);
    });
    on('raw_dump_done', async (d) => {
        if (d.req !== _rawReq) return;             // another tab started it: that tab downloads, this one does not
        clearTimeout(_lostTimer);
        _rawBusy = false;
        _rawReq = null;
        box.hidden = true;
        _renderRawButton(btn);
        try {
            const r = await fetch(`/scope/raw.npz?id=${d.id}`);
            if (!r.ok) {
                let msg = `Save RAW failed (${r.status})`;
                try { msg = (await r.json()).error || msg; } catch { /* not JSON */ }
                toast(msg, 'error');
                return;
            }
            _downloadBlob(await r.blob(), _rawFilename());
            const mb = (d.bytes_per_s / 1e6).toFixed(2);
            toast(`RAW saved: ${d.n.toLocaleString('en-US')} points × ${d.channels.length} ch in ${d.seconds.toFixed(1)} s (${mb} MB/s)`, 'ok', undefined,
                { label: 'Open in RAW viewer', onClick: () => emit('rawview_open_dump', d.id) });
        } catch {
            toast('Cannot reach the server to download the RAW file', 'error');
        }
    });
    _renderRawButton(btn);
}

function _setRawProgress(text, bar, box, msg, frac) {
    text.textContent = msg;
    text.title = msg;
    bar.style.transform = `scaleX(${frac})`;
    box.hidden = false;
}

function _renderRawButton(btn) {
    btn.disabled = _rawBusy || !!(_acq && (_acq.busy_raw || _acq.armed));
}

/**
 * Handle incoming screenshot data (base64 PNG string).
 * @param {string} b64data
 */
export function handleScreenshotData(b64data) {
    const img = new Image();
    img.onload = () => {
        _currentImg = img;
        setScreenshotImage(img);

        // If the overlay is visible, the renderer will draw it.
        // Also offer a download.
        _downloadBlob(_b64toBlob(b64data, 'image/png'), _screenshotFilename());
    };
    img.src = 'data:image/png;base64,' + b64data;
}

// --- Save Canvas as PNG ---

async function _saveCanvas() {
    const canvas = document.getElementById('scope-canvas');
    let blob = null;
    try {
        blob = await composeCanvasPng(canvas, getMeasurementTable(), getChannelStates());
    } catch (e) {
        console.error('[Save Canvas]', e);
    }
    if (!blob) {                                   // never lose the plot because the table failed
        blob = await new Promise((res) => canvas.toBlob(res, 'image/png'));
    }
    if (blob) _downloadBlob(blob, _canvasFilename());
}

// --- Save Data as CSV ---

function _saveCSV() {
    const channelData = getChannelData();
    if (channelData.size === 0) return;

    const lines = ['Channel,Sample,Raw,Volts,Time_s'];

    for (const [ch, data] of channelData) {
        const { raw, preamble } = data;
        for (let i = 0; i < raw.length; i++) {
            const val = raw[i];
            let volts = '';
            if (val !== 0 && val !== 255) {
                volts = ((val - preamble.yorig - preamble.yref) * preamble.yinc).toFixed(6);
            }
            const time = (preamble.xorig + i * preamble.xinc).toExponential(11);
            lines.push(`CH${ch},${i},${val},${volts},${time}`);
        }
    }

    const csv = lines.join('\n');
    const blob = new Blob([csv], { type: 'text/csv' });
    _downloadBlob(blob, _csvFilename());
}

// --- Helpers ---

function _downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

function _b64toBlob(b64, mime) {
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) {
        arr[i] = bin.charCodeAt(i);
    }
    return new Blob([arr], { type: mime });
}

function _timestamp() {
    const d = new Date();
    return d.getFullYear().toString()
        + (d.getMonth() + 1).toString().padStart(2, '0')
        + d.getDate().toString().padStart(2, '0')
        + '_'
        + d.getHours().toString().padStart(2, '0')
        + d.getMinutes().toString().padStart(2, '0')
        + d.getSeconds().toString().padStart(2, '0');
}

function _screenshotFilename() {
    return `DS1054Z_screenshot_${_timestamp()}.png`;
}

function _canvasFilename() {
    return `DS1054Z_canvas_${_timestamp()}.png`;
}

function _rawFilename() {
    return `DS1054Z_raw_${_timestamp()}.npz`;
}

function _csvFilename() {
    return `DS1054Z_data_${_timestamp()}.csv`;
}
