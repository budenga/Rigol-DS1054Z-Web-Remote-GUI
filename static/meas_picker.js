/**
 * meas_picker.js — the "Choose…" popover of the Measurements panel: all 37 items in five
 * groups, each with a checkbox, its unit and an App / Scope source toggle; a default source;
 * "CHa → CHb" selectors for the two-source items; the cost of the scope queries (shared with
 * the Power analysis view) and "Reset to default".
 */

import { GROUPS, itemInfo } from './meas_catalog.js';
import { openPopover, closePopover } from './popover.js';
import { on } from './bus.js';
import { scopeCost, costText } from './paramsync.js';

function _esc(s) {
    return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/** Item-specific tooltips (the SCPI name is the default). */
const HELP = {
    RDELAY: 'Delay from the first rising edge of the first channel to the second\'s. Folded into half a period when both run at the same frequency (within 5 %).',
    FDELAY: 'Delay from the first falling edge of the first channel to the second\'s. Folded into half a period when both run at the same frequency (within 5 %).',
    RPHASE: 'Phase = delay / period * 360 deg. Shown only when the second channel runs at the first one\'s frequency (within 5 %); otherwise — (no common period).',
    FPHASE: 'Phase = delay / period * 360 deg. Shown only when the second channel runs at the first one\'s frequency (within 5 %); otherwise — (no common period).',
};

const SRC_HELP = {
    app: 'Computed by the app from the captured points: instant.',
    scope: 'Read from the scope (:MEAS:ITEM?): the exact Rigol value, ~0.4 s per item and channel.',
};

/**
 * @param {{button:HTMLElement, pop:HTMLElement, getConfig:Function, editConfig:Function,
 *          resetConfig:Function, resolvedSource:Function}} api
 */
export function initMeasPicker(api) {
    const { button, pop } = api;
    if (!button || !pop) return;
    let costEl = null;

    const render = () => {
        const scroll = pop.scrollTop;
        const cfg = api.getConfig();
        const parts = [];
        const hs = !!api.hideSource;
        parts.push(`<div class="mp-head">
            <h3>Measurements</h3>
            ${hs ? '' : `<div class="mp-default" role="radiogroup" aria-label="Default source">
                <span>Default source</span>
                <div class="segmented small">
                    <button role="radio" data-def="app" aria-checked="${cfg.defaultSource === 'app'}" title="${_esc(SRC_HELP.app)}">App</button>
                    <button role="radio" data-def="scope" aria-checked="${cfg.defaultSource === 'scope'}" title="${_esc(SRC_HELP.scope)}">Scope</button>
                </div>
            </div>`}
        </div>`);
        for (const [group, items] of GROUPS) {
            parts.push(`<h4>${_esc(group)} <small>${items.length}</small></h4><ul class="mp-list">`);
            for (const [item, label, unit] of items) {
                const info = itemInfo(item);
                const e = cfg.sel[item.toUpperCase()];
                const src = api.resolvedSource(item);
                const approx = info.approx && src === 'app'
                    ? '<span class="mp-approx" title="The app value may differ slightly from the scope\'s (it depends on how Vtop/Vbase are found)">≈</span>' : '';
                const pair = info.two && e ? `<span class="mp-pair-sel">
                        <select data-k="a" aria-label="From channel">${[1, 2, 3, 4].map((n) => `<option value="${n}"${e.a === n ? ' selected' : ''}>CH${n}</option>`).join('')}</select>→
                        <select data-k="b" aria-label="To channel">${[1, 2, 3, 4].map((n) => `<option value="${n}"${e.b === n ? ' selected' : ''}>CH${n}</option>`).join('')}</select>
                    </span>` : '';
                parts.push(`<li class="mp-row${e ? ' on' : ''}" data-item="${_esc(item)}">
                    <label class="mp-check"><input type="checkbox" ${e ? 'checked' : ''}>
                        <span class="mp-name" title="${_esc(HELP[item.toUpperCase()] || item)}">${_esc(label)}</span></label>
                    <span class="mp-unit">${_esc(unit === 'count' ? '#' : unit)}${approx}</span>
                    ${pair}
                    ${hs ? '' : `<div class="segmented small mp-src" role="radiogroup" aria-label="Source of ${_esc(label)}">
                        <button role="radio" data-src="app" aria-checked="${src === 'app'}" ${e ? '' : 'disabled'} title="${_esc(SRC_HELP.app)}">App</button>
                        <button role="radio" data-src="scope" aria-checked="${src === 'scope'}" ${e ? '' : 'disabled'} title="${_esc(SRC_HELP.scope)}">Scope</button>
                    </div>`}
                </li>`);
            }
            parts.push('</ul>');
        }
        parts.push(`<div class="mp-foot">
            ${hs ? '<span class="mp-cost">Computed by the app on the A–B window</span>' : '<span class="mp-cost" id="meas-cost"></span>'}
            <button class="btn" data-act="reset">Reset to default</button>
        </div>`);
        pop.innerHTML = parts.join('');
        costEl = pop.querySelector('#meas-cost');
        renderCost();
        pop.scrollTop = scroll;
    };

    const renderCost = (c = scopeCost()) => {
        if (!costEl) return;
        costEl.textContent = costText(c);
        costEl.classList.toggle('warn', c.warn);
        costEl.title = 'Union of the Scope view and the Power analysis view: a spec chosen in both is read once.';
    };
    on('paramcost', renderCost);

    pop.addEventListener('click', (ev) => {
        const t = ev.target.closest('button');
        if (!t) return;
        if (t.dataset.def) {
            api.editConfig((c) => { c.defaultSource = t.dataset.def; });
            render();
        } else if (t.dataset.src) {
            const li = t.closest('.mp-row');
            const key = li.dataset.item.toUpperCase();
            api.editConfig((c) => {
                const e = c.sel[key];
                if (e) e.src = t.dataset.src;      // an explicit choice stays when the default changes later
            });
            render();
        } else if (t.dataset.act === 'reset') {
            api.resetConfig();
            render();
        }
    });
    pop.addEventListener('change', (ev) => {
        const li = ev.target.closest('.mp-row');
        if (!li) return;
        const key = li.dataset.item.toUpperCase();
        if (ev.target.matches('input[type=checkbox]')) {
            api.editConfig((c) => {
                if (ev.target.checked) c.sel[key] = c.sel[key] || { src: null, a: 1, b: 2 };
                else delete c.sel[key];
            });
            render();
        } else if (ev.target.matches('select[data-k]')) {
            api.editConfig((c) => {
                const e = c.sel[key];
                if (!e) return;
                e[ev.target.dataset.k] = Number(ev.target.value);
                if (e.a === e.b) {                                      // never the same source twice
                    const other = ev.target.dataset.k === 'a' ? 'b' : 'a';
                    e[other] = [1, 2, 3, 4].find((n) => n !== e[ev.target.dataset.k]);
                }
            });
            render();
        }
    });

    button.addEventListener('click', () => {
        if (pop.classList.contains('open')) { closePopover(pop); return; }
        render();
        openPopover(pop, button);
    });
}
