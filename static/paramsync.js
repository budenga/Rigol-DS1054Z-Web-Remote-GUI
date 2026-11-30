/**
 * paramsync.js — tells the server which measurements to make for each capture.
 *
 * Two kinds, each fed by several modules (the union is sent):
 *   scope  ":MEAS:ITEM? item,src" queries, ~0.4 s each (`params` message)
 *   app    values the server computes from the captured points (`app_params`, instant)
 * The Scope view and the Power analysis view choose independently but share the
 * scope-query cost: the server queries the union once per capture, so the estimate shown in
 * both views is the size of that union ("paramcost" event).
 */

import { sendMessage } from './app.js';
import { emit } from './bus.js';

export const SCOPE_QUERY_S = 0.41;       // measured on a DS1054Z, fw 00.04.04.SP4
export const COST_WARN_QUERIES = 20;

const _sources = new Set();
const _appSources = new Set();
let _timer = 0;

/** @param {() => string[]} fn returns the scope specs ("ITEM,SRC") this module wants queried */
export function registerParamSource(fn) {
    _sources.add(fn);
}

/** @param {() => string[]} fn returns the specs the app should compute ("ITEM,SRC") */
export function registerAppParamSource(fn) {
    _appSources.add(fn);
}

function _union(sources) {
    const items = new Set();
    for (const fn of sources) for (const s of fn()) items.add(s);
    return [...items];
}

/** Number of scope queries one capture costs now, and the estimated time. */
export function scopeCost() {
    const n = _union(_sources).length;
    return { n, seconds: n * SCOPE_QUERY_S, warn: n > COST_WARN_QUERIES };
}

export function costText(c = scopeCost()) {
    if (!c.n) return 'No scope queries: capture shows immediately';
    return `${c.n} scope ${c.n === 1 ? 'query' : 'queries'} ≈ ${c.seconds.toFixed(1)} s per capture`;
}

export function syncParams() {
    emit('paramcost', scopeCost());
    clearTimeout(_timer);
    _timer = setTimeout(sendParamsNow, 80);
}

export function sendParamsNow() {
    sendMessage({ type: 'params', items: _union(_sources) });
    sendMessage({ type: 'app_params', items: _union(_appSources) });
    emit('paramcost', scopeCost());
}
