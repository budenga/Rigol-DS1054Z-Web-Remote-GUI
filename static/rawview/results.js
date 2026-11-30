/**
 * results.js (RAW viewer) — the tables next to the plot and the blocks drawn around the plot in the PNG.
 *
 * Three blocks for the A–B window: per-channel statistics, the power block (the same numbers as the
 * Power analysis view) when a V and an I channel are chosen, and the app measurements of the picked
 * items per visible channel (computed on the window, unlike the scope's whole-screen values).
 */

import { formatSI, formatInt, formatTime, formatMilli } from '../analysis/format.js';
import { formatMeasurement, itemInfo, specKey } from '../meas_catalog.js';

function _esc(s) {
    return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

export const unitOf = (ch, rs) => (ch === rs.i_ch ? 'A' : 'V');

const CH_COLS = [
    ['min', 'Min'], ['max', 'Max'], ['vpp', 'Pk-pk'], ['mean', 'Mean'], ['rms', 'RMS'],
];

/** Text cells of the channel table: [{ch, cells: [..], clipped, unit}] */
export function channelRows(stats, rs) {
    const rows = [];
    for (const ch of rs.visible) {
        const d = stats?.channels?.[ch];
        const unit = unitOf(ch, rs);
        const cells = CH_COLS.map(([k]) => (d && d[k] != null ? formatSI(d[k], unit) : '—'));
        rows.push({ ch, unit, cells, clipped: d ? d.n_clipped : null });
    }
    return rows;
}

export function renderChannels(table, stats, rs) {
    const head = `<thead><tr><th></th>${CH_COLS.map(([, l]) => `<th>${l}</th>`).join('')}<th>Clip</th></tr></thead>`;
    const body = channelRows(stats, rs).map((r) => `<tr><td class="ch${r.ch}">CH${r.ch}</td>` +
        r.cells.map((c) => `<td>${_esc(c)}</td>`).join('') +
        `<td class="${r.clipped ? 'warn' : ''}">${r.clipped == null ? '—' : formatInt(r.clipped)}</td></tr>`).join('');
    table.innerHTML = head + `<tbody>${body}</tbody>`;
}

const POWER_ROWS = [
    ['v_avg', 'Vavg', 'V'], ['i_avg', 'Iavg', 'A'], ['p_avg', 'Pavg', 'W'], ['i_rms', 'Irms', 'A'],
    ['p_max', 'Ppeak', 'W'], ['energy_j', 'Energy', 'J'], ['energy_mwh', 'Energy', 'Wh', 'milli'],
    ['charge_mah', 'Charge', 'Ah', 'milli'], ['dt_window', 'Window Δt', 's'],
];

/** [{label, text}] of the power block. */
export function powerRows(power) {
    if (!power) return [];
    return POWER_ROWS.map(([k, label, unit, kind]) => {
        const v = power[k];
        return { label, text: v == null ? 'n/a' : kind === 'milli' ? formatMilli(v, unit) : formatSI(v, unit) };
    });
}

export function renderPower(body, power) {
    body.innerHTML = powerRows(power).map((r) =>
        `<tr><td class="r-name">${_esc(r.label)}</td><td class="r-val">${_esc(r.text)}</td></tr>`).join('');
}

/**
 * The selected measurement items (cfg.sel) as rows: [{label, unit, two, pair?, cells:[{ch, text}], text?}].
 * Single-source items give one value per visible channel, two-source ones a single "CHa→CHb" value.
 */
function _val(stats, item, spec, current) {
    if (!stats) return '…';
    if (!(spec in (stats.measure || {}))) return '…';           // not requested yet (undefined is "—")
    return formatMeasurement(item, stats.measure[spec], current);
}

export function measRows(stats, cfg, rs, fileChannels) {
    const rows = [];
    for (const [key, e] of Object.entries(cfg.sel)) {
        const info = itemInfo(key);
        if (!info) continue;
        if (info.two) {
            if (!fileChannels.includes(e.a) || !fileChannels.includes(e.b)) continue;
            rows.push({ label: info.label, two: true, pair: `CH${e.a}→CH${e.b}`,
                        text: _val(stats, info.item, specKey(info.item, e.a, e.b), false), cells: [] });
        } else {
            const cells = rs.visible.map((ch) => ({
                ch, text: _val(stats, info.item, specKey(info.item, ch), ch === rs.i_ch),
                clipped: stats?.channels?.[ch]?.n_clipped || 0,        // clipped samples are ignored in the window
            }));
            rows.push({ label: info.label, two: false, cells });
        }
    }
    return rows;
}

export function renderMeas(table, stats, cfg, rs, fileChannels) {
    const rows = measRows(stats, cfg, rs, fileChannels);
    const head = `<tr><th></th>${rs.visible.map((c) => `<th class="ch${c}">CH${c}</th>`).join('')}</tr>`;
    table.tHead.innerHTML = head;
    table.tBodies[0].innerHTML = rows.map((r) => r.two
        ? `<tr><td class="meas-label">${_esc(r.label)}</td><td class="meas-pair" colspan="${Math.max(1, rs.visible.length)}"><span class="mp-pair">${r.pair}</span> ${_esc(r.text)}</td></tr>`
        : `<tr><td class="meas-label">${_esc(r.label)}</td>${r.cells.map((c) => `<td class="meas-ch${c.ch}${c.clipped ? ' clip' : ''}"${c.clipped ? ` title="${c.clipped.toLocaleString('en-US')} clipped samples ignored"` : ''}>${_esc(c.text)}</td>`).join('')}</tr>`).join('');
    return rows.length;
}

// --- PNG blocks ------------------------------------------------------------------------

const LINE = 18;

/**
 * Header above and results table below the plot.
 * @returns {{top:number, drawTop:Function, bottom:number, drawBottom:Function}}
 */
export function pngBlocks({ meta, stats, rs, cfg, win }) {
    const when = new Date((meta.ts || Date.now() / 1000) * 1000).toLocaleString();
    const chs = rs.visible.map((c) => `CH${c}`).join(' ');
    const lines = [
        `${meta.name || 'RAW file'} · ${when}`,
        `${chs} · ${formatInt(meta.n)} points · Δt ${formatTime(meta.dt, 4)}/sample · window ${formatTime(win[0], 5)} … ${formatTime(win[1], 5)}`,
    ];
    const chRows = channelRows(stats, rs);
    const pw = powerRows(stats?.power);
    const mrows = measRows(stats, cfg, rs, meta.channels);
    const pwLines = [];
    for (let k = 0; k < pw.length; k += 5) pwLines.push(pw.slice(k, k + 5));
    const notes = [];
    if (stats?.measure_error) notes.push(`⚠ ${stats.measure_error}`);
    const clippedChs = mrows.filter((r) => !r.two).length ? rs.visible.filter((ch) => (stats?.channels?.[ch]?.n_clipped || 0) > 0) : [];
    if (clippedChs.length) notes.push('Amber values: ' + clippedChs.map((ch) => `CH${ch} has ${formatInt(stats.channels[ch].n_clipped)} clipped samples in the window`).join(', ') + '; they are ignored.');
    const bottom = 10 + LINE * (1 + chRows.length) + notes.length * LINE + (pwLines.length ? LINE * pwLines.length + 4 : 0)
        + (mrows.length ? LINE * (1 + mrows.length) + 6 : 0) + 8;

    const drawTop = (ctx, w, y, c) => {
        ctx.fillStyle = c['text-bright'];
        ctx.font = '600 13px ui-sans-serif, sans-serif';
        ctx.textBaseline = 'middle';
        ctx.textAlign = 'left';
        ctx.fillText(lines[0], 10, y + 12);
        ctx.fillStyle = c['text-dim'];
        ctx.font = '12px ui-monospace, Menlo, Consolas, monospace';
        ctx.fillText(lines[1], 10, y + 12 + LINE);
    };

    const drawBottom = (ctx, w, y0, c) => {
        let y = y0 + 10;
        ctx.textBaseline = 'middle';
        const col0 = 10;
        const colW = Math.min(110, (w - 120) / 6);
        const head = ['', ...CH_COLS.map(([, l]) => l), 'Clip'];
        ctx.font = '600 11px ui-sans-serif, sans-serif';
        ctx.fillStyle = c['text-dim'];
        head.forEach((h, k) => { ctx.textAlign = k ? 'right' : 'left'; ctx.fillText(h, k ? col0 + 60 + k * colW : col0, y + LINE / 2); });
        y += LINE;
        ctx.font = '12px ui-monospace, Menlo, Consolas, monospace';
        for (const r of chRows) {
            ctx.textAlign = 'left';
            ctx.fillStyle = c[`ch${r.ch}`];
            ctx.fillText(`CH${r.ch}`, col0, y + LINE / 2);
            ctx.textAlign = 'right';
            r.cells.forEach((t, k) => ctx.fillText(t, col0 + 60 + (k + 1) * colW, y + LINE / 2));
            ctx.fillStyle = r.clipped ? c.warning : c['text-dim'];
            ctx.fillText(r.clipped == null ? '—' : formatInt(r.clipped), col0 + 60 + 6 * colW, y + LINE / 2);
            y += LINE;
        }
        if (pwLines.length) {
            y += 4;
            ctx.textAlign = 'left';
            ctx.fillStyle = c['text-bright'];
            pwLines.forEach((row, k) => {
                const prefix = k === 0 ? `P = v·i (CH${rs.v_ch}, CH${rs.i_ch}):  ` : '    ';
                ctx.fillText(prefix + row.map((r) => `${r.label} ${r.text}`).join(' · '), col0, y + LINE / 2);
                y += LINE;
            });
        }
        if (mrows.length) {
            y += 6;
            ctx.font = '600 11px ui-sans-serif, sans-serif';
            ctx.fillStyle = c['text-dim'];
            ctx.textAlign = 'left';
            ctx.fillText('Measurements (app, on the window)', col0, y + LINE / 2);
            rs.visible.forEach((ch, k) => { ctx.textAlign = 'right'; ctx.fillStyle = c[`ch${ch}`]; ctx.fillText(`CH${ch}`, col0 + 120 + (k + 1) * colW, y + LINE / 2); });
            y += LINE;
            ctx.font = '12px ui-monospace, Menlo, Consolas, monospace';
            for (const r of mrows) {
                ctx.textAlign = 'left';
                ctx.fillStyle = c['text-bright'];
                ctx.fillText(r.label, col0, y + LINE / 2);
                ctx.textAlign = 'right';
                if (r.two) ctx.fillText(`${r.pair}  ${r.text}`, col0 + 120 + colW * 2, y + LINE / 2);
                else r.cells.forEach((cell, k) => { ctx.fillStyle = cell.clipped ? c.warning : c[`ch${cell.ch}`]; ctx.fillText(cell.text, col0 + 120 + (k + 1) * colW, y + LINE / 2); });
                y += LINE;
            }
        }
        ctx.textAlign = 'left';
        ctx.font = '11px ui-sans-serif, sans-serif';
        for (const note of notes) {
            y += 6;
            ctx.fillStyle = c.warning;
            ctx.fillText(note, col0, y + LINE / 2 - 6);
        }
    };
    return { top: 12 + LINE * 2 + 6, drawTop, bottom, drawBottom };
}
