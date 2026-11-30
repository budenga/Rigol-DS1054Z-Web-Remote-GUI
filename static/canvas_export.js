/**
 * canvas_export.js — "Save Canvas": the scope plot plus, below it, a header with the
 * acquisition settings and the table of the measurements shown for that capture.
 *
 * Everything is drawn off-screen at the plot's device resolution with the current theme's
 * tokens; the table is exactly what the Measurements panel shows for the committed capture
 * (see measurements.js getMeasurementTable): values per channel in channel colours, a
 * "scope" tag for values read from the scope, "pending" for those not yet arrived.
 */

import { themeColors } from './theme.js';
import { formatSI } from './controls.js';

const FONT_FALLBACK = "ui-sans-serif, -apple-system, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif";
const MONO_FALLBACK = "ui-monospace, 'SF Mono', Menlo, Consolas, monospace";

function _fonts() {
    const cs = getComputedStyle(document.documentElement);
    return {
        ui: cs.getPropertyValue('--font').trim() || FONT_FALLBACK,
        mono: cs.getPropertyValue('--mono').trim() || MONO_FALLBACK,
    };
}

function _stamp(ts) {
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function _depth(mdep) {
    const n = Number(mdep);
    return Number.isFinite(n) && n > 0 ? formatSI(n, 'pts') : String(mdep || '');
}

/**
 * The text lines of the header (CSS px layout is done by the caller).
 * @returns {{title:string, settings:string, channels:{ch:number,text:string}[]}}
 */
export function describeCapture(meta, chStates) {
    const mode = { single: 'Single', repeat: 'Repeat', free: 'Free' }[meta.mode] || meta.mode || '';
    const coh = meta.coherent === false ? 'not coherent (channels from different triggers)' : 'coherent';
    const title = `Rigol DS1054Z · capture #${meta.id} · ${_stamp(meta.ts)} · ${mode} · ${coh}`;
    const parts = [];
    if (meta.tdiv) parts.push(`${formatSI(meta.tdiv, 's')}/div`);
    if (meta.srate) parts.push(formatSI(meta.srate, 'Sa/s'));
    if (meta.mdep) parts.push(`memory ${_depth(meta.mdep)}`);
    const channels = (meta.channels || []).map((ch) => {
        const s = meta.settings?.[ch] || chStates?.[ch];     // the capture's own settings; today's only as a fallback
        const text = s ? `${formatSI(s.scale, 'V')}/div · ${s.probe}x · ${s.coupling}` : '';
        return { ch, text };
    });
    return { title, settings: parts.join(' · '), channels };
}

/**
 * @param {HTMLCanvasElement} canvas the scope canvas (device pixels)
 * @param {object|null} table getMeasurementTable()
 * @param {object} chStates renderer channel states {ch: {scale, probe, coupling}}
 * @returns {Promise<Blob|null>}
 */
export function composeCanvasPng(canvas, table, chStates) {
    const dpr = canvas.getBoundingClientRect().width > 0 ? canvas.width / canvas.getBoundingClientRect().width : 1;
    const wCss = canvas.width / dpr;
    const hCss = canvas.height / dpr;
    const c = themeColors();
    const f = _fonts();
    const pad = 14;
    const lineH = 19;

    // measuring context
    const probe = document.createElement('canvas').getContext('2d');
    const font = (size, family, weight = 400) => `${weight} ${size}px ${family}`;

    let header = null;
    let blocks = [];
    let rows = [];
    let foot = [];
    let tableH = 0;
    let headH = 0;
    let layout = null;

    if (table) {
        header = describeCapture(table.meta || { id: table.id, channels: table.channels }, chStates);
        header.strip = _wrapStrip(probe, header.channels, wCss - 2 * pad, (sz, w) => font(sz, f.mono, w));
        headH = pad + lineH * 2 + header.strip.length * lineH;
        rows = table.rows;
        const nch = table.channels.length;
        probe.font = font(11, f.mono);
        const valW = Math.max(74, ...rows.flatMap((r) => r.cells.map((x) => probe.measureText(x.text).width + 14)));
        probe.font = font(12, f.ui, 600);
        const labelW = Math.max(96, ...rows.map((r) => probe.measureText(r.label).width + (r.src === 'scope' ? 46 : 0) + 14));
        const pairW = rows.some((r) => r.two)
            ? Math.max(0, ...rows.filter((r) => r.two).map((r) => probe.measureText(`${r.pair}   ${r.text}`).width + 14)) : 0;
        const blockW = Math.max(labelW + nch * valW, labelW + pairW);
        const nBlocks = Math.max(1, Math.min(3, Math.floor((wCss - 2 * pad + 16) / (blockW + 16))));
        const perBlock = Math.ceil(rows.length / nBlocks) || 1;
        for (let b = 0; b < nBlocks && b * perBlock < rows.length; b++) blocks.push(rows.slice(b * perBlock, (b + 1) * perBlock));
        layout = { nch, valW, labelW, blockW };
        tableH = rows.length ? lineH + perBlock * lineH + 6 : lineH;
        if (!table.enabled) foot.push('Measurements are switched off.');
        else if (!rows.length) foot.push('No measurements selected.');
        if (rows.some((r) => r.src === 'scope')) foot.push('scope = read from the oscilloscope (:MEAS:ITEM?); the others are computed by the app from the captured points.');
        if (table.pending) foot.push('pending = the scope was still reading these values when the image was saved.');
        if (table.partial) foot.push('The scope values were interrupted; missing values are shown as —.');
        const clippedChs = table.channels.filter((ch) => table.clipped?.[ch] > 0 && rows.some((r) => r.src === 'app' && !r.two));
        if (clippedChs.length) {
            foot.push('Amber values: ' + clippedChs.map((ch) => `CH${ch} had ${table.clipped[ch].toLocaleString('en-US')} clipped samples`).join(', ') + '; app values ignore them.');
        }
    }
    const footH = foot.length * 15 + (foot.length ? 8 : 0);
    const totalCss = hCss + (table ? headH + tableH + footH + pad : 0);

    const out = document.createElement('canvas');
    out.width = canvas.width;
    out.height = Math.round(totalCss * dpr);
    const ctx = out.getContext('2d');
    ctx.fillStyle = c['surface-1'];
    ctx.fillRect(0, 0, out.width, out.height);
    ctx.drawImage(canvas, 0, 0);                       // device pixels, untouched
    if (!table) return new Promise((res) => out.toBlob(res, 'image/png'));

    ctx.scale(dpr, dpr);
    let y = hCss + pad;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.fillStyle = c['text-bright'];
    _fitText(ctx, header.title, pad, y + lineH / 2, wCss - 2 * pad, (sz) => font(sz, f.ui, 600), 13);
    y += lineH;
    ctx.fillStyle = c['text-dim'];
    _fitText(ctx, header.settings, pad, y + lineH / 2, wCss - 2 * pad, (sz) => font(sz, f.mono), 12);
    y += lineH;
    for (const rowOfChannels of header.strip) {
        let x = pad;
        for (const h of rowOfChannels) {
            ctx.font = font(12, f.mono, 700);
            ctx.fillStyle = c[`ch${h.ch}`];
            const lab = `CH${h.ch}`;
            ctx.fillText(lab, x, y + lineH / 2);
            x += ctx.measureText(lab).width + 6;
            ctx.font = font(12, f.mono);
            ctx.fillStyle = c['text-dim'];
            ctx.fillText(h.text, x, y + lineH / 2);
            x += ctx.measureText(h.text).width + 22;
        }
        y += lineH;
    }
    y += 4;

    // the table
    let bx = pad;
    for (const rowsOfBlock of blocks) {
        let by = y;
        const { nch, valW, labelW } = layout;
        ctx.strokeStyle = c.border;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(bx, by + lineH - 0.5);
        ctx.lineTo(bx + layout.blockW, by + lineH - 0.5);
        ctx.stroke();
        ctx.font = font(11, f.ui, 600);
        ctx.fillStyle = c['text-dim'];
        ctx.textAlign = 'left';
        ctx.fillText('Measurement', bx, by + lineH / 2);
        ctx.textAlign = 'right';
        table.channels.forEach((ch, k) => {
            ctx.fillStyle = c[`ch${ch}`];
            ctx.fillText(`CH${ch}`, bx + labelW + (k + 1) * valW - 8, by + lineH / 2);
        });
        by += lineH;
        for (const r of rowsOfBlock) {
            ctx.textAlign = 'left';
            ctx.font = font(12, f.ui, 500);
            ctx.fillStyle = c['text-bright'];
            ctx.fillText(r.label, bx, by + lineH / 2);
            if (r.src === 'scope') {
                const lw = ctx.measureText(r.label).width;
                ctx.font = font(9, f.ui, 600);
                ctx.fillStyle = c.accent;
                ctx.fillText('SCOPE', bx + lw + 5, by + lineH / 2 + 0.5);
            }
            ctx.font = font(11, f.mono);
            if (r.two) {
                ctx.textAlign = 'right';
                ctx.fillStyle = c['text-bright'];
                const txt = _show(r.text, table);
                ctx.fillText(txt, bx + layout.blockW - 8, by + lineH / 2);
                const tw = ctx.measureText(txt).width;
                ctx.fillStyle = c['text-dim'];
                ctx.fillText(r.pair, bx + layout.blockW - 8 - tw - 10, by + lineH / 2);
            } else {
                ctx.textAlign = 'right';
                r.cells.forEach((cell, k) => {
                    const pend = r.src === 'scope' && table.pending && cell.text === '…';
                    ctx.fillStyle = pend ? c['text-dim'] : cell.clipped ? c.warning : c[`ch${cell.ch}`];
                    ctx.fillText(_show(cell.text, table), bx + labelW + (k + 1) * valW - 8, by + lineH / 2);
                });
            }
            by += lineH;
        }
        bx += layout.blockW + 16;
    }
    y += tableH;

    ctx.textAlign = 'left';
    ctx.font = font(11, f.ui);
    ctx.fillStyle = c['text-dim'];
    for (const line of foot) {
        ctx.fillText(line, pad, y + 8);
        y += 15;
    }
    return new Promise((res) => out.toBlob(res, 'image/png'));
}

/** Split the per-channel settings over as many lines as the width needs. */
function _wrapStrip(ctx, channels, maxW, fontFn) {
    const rows = [];
    let cur = [];
    let x = 0;
    for (const h of channels) {
        ctx.font = fontFn(12, 700);
        const w = ctx.measureText(`CH${h.ch}`).width + 6;
        ctx.font = fontFn(12, 400);
        const full = w + ctx.measureText(h.text).width + 22;
        if (cur.length && x + full > maxW) { rows.push(cur); cur = []; x = 0; }
        cur.push(h);
        x += full;
    }
    if (cur.length) rows.push(cur);
    return rows;
}

/** Draw ``text`` at one line, shrinking the font (down to 10 px) and then clipping with an ellipsis. */
function _fitText(ctx, text, x, y, maxW, fontFn, size) {
    let sz = size;
    ctx.font = fontFn(sz);
    while (sz > 10 && ctx.measureText(text).width > maxW) { sz -= 1; ctx.font = fontFn(sz); }
    let t = text;
    while (t.length > 1 && ctx.measureText(t).width > maxW) t = t.slice(0, -2) + '…';
    ctx.fillText(t, x, y);
}

/** "…" (still to come) is written out in the image. */
function _show(text) {
    return text === '…' ? 'pending' : text;
}
