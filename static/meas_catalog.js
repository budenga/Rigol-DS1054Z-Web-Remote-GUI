/**
 * meas_catalog.js — the 37 measurements of the Scope view: groups, labels, units, formatting.
 *
 * The item names and the two-source subset come from analysis/params.js (the Power analysis
 * picker lists the same SCOPE_ITEMS); this adds what the Scope view needs on top of them.
 * The app-side engine (rigol/measure.py) implements every one of them.
 *
 * Values are the SI quantity as the scope reports it, except that the ratio items
 * (OVERshoot, PREShoot, PDUTy, NDUTy) are fractions (0.25 = 25 %) and are shown as percent.
 */

import { SCOPE_ITEMS, TWO_SOURCE_ITEMS } from './analysis/params.js';
import { formatSI } from './controls.js';

/** [item, label, unit, appIsApproximate?]. Order = order in the picker. */
export const GROUPS = [
    ['Voltage', [
        ['VMAX', 'Vmax', 'V'], ['VMIN', 'Vmin', 'V'], ['VPP', 'Vpp', 'V'],
        ['VTOP', 'Vtop', 'V', true], ['VBASe', 'Vbase', 'V', true], ['VAMP', 'Vamp', 'V', true],
        ['VAVG', 'Vavg', 'V'], ['VRMS', 'Vrms', 'V'],
        ['OVERshoot', 'Overshoot', '%', true], ['PREShoot', 'Preshoot', '%', true],
        ['VUPPer', 'Vupper', 'V', true], ['VMID', 'Vmid', 'V', true], ['VLOWer', 'Vlower', 'V', true],
        ['VARIance', 'Variance', 'V²'], ['PVRMS', 'Per.Vrms', 'V'],
    ]],
    ['Time', [
        ['PERiod', 'Period', 's'], ['FREQuency', 'Freq', 'Hz'],
        ['RTIMe', 'Rise time', 's', true], ['FTIMe', 'Fall time', 's', true],
        ['PWIDth', '+Width', 's'], ['NWIDth', '−Width', 's'],
        ['PDUTy', '+Duty', '%'], ['NDUTy', '−Duty', '%'],
        ['TVMAX', 'Tvmax', 's'], ['TVMIN', 'Tvmin', 's'],
    ]],
    ['Count', [
        ['PPULses', '+Pulses', 'count'], ['NPULses', '−Pulses', 'count'],
        ['PEDGes', '+Edges', 'count'], ['NEDGes', '−Edges', 'count'],
    ]],
    ['Delay & phase', [
        ['RDELay', 'Rise delay', 's'], ['FDELay', 'Fall delay', 's'],
        ['RPHase', 'Rise phase', '°'], ['FPHase', 'Fall phase', '°'],
    ]],
    ['Other', [
        ['PSLEWrate', '+Rate', 'V/s', true], ['NSLEWrate', '−Rate', 'V/s', true],
        ['MARea', 'Area', 'V·s'], ['MPARea', 'Per.Area', 'V·s'],
    ]],
];

export const CATALOG = new Map();
for (const [group, items] of GROUPS) {
    for (const [item, label, unit, approx] of items) {
        CATALOG.set(item.toUpperCase(), {
            item, label, unit, group, approx: !!approx,
            two: TWO_SOURCE_ITEMS.some((t) => t.toUpperCase() === item.toUpperCase()),
        });
    }
}
// the picker must offer exactly what the Power analysis picker knows
for (const it of SCOPE_ITEMS) {
    if (!CATALOG.has(it.toUpperCase())) console.warn('[meas] item missing from the Scope catalogue:', it);
}

export const ALL_ITEMS = [...CATALOG.values()];
export const itemInfo = (item) => CATALOG.get(String(item).toUpperCase()) || null;

/** The spec the server wants: "VPP,CHAN1" or "RDELay,CHAN1,CHAN2". */
export function specKey(item, a, b = null) {
    return b ? `${item},CHAN${a},CHAN${b}` : `${item},CHAN${a}`;
}

/**
 * Squared units (V², A²) take no SI prefix: "milli" of a square is 10^-6, not 10^-3, so 2.5e-3 V²
 * must not read "2.50 mV²". Three significant digits, or an exponent outside 0.01 .. 1000.
 */
export function formatSquared(v, unit) {
    if (v === 0) return `0 ${unit}`;
    const a = Math.abs(v);
    const text = a >= 0.01 && a < 1000 ? v.toPrecision(3) : v.toExponential(2).replace('e+', 'e');
    return `${text} ${unit}`;
}

/** The unit of an item on a current channel: volts become amps (V, V², V/s, V·s -> A, A², A/s, A·s). */
export function unitFor(unit, current = false) {
    return current ? unit.replace(/^V/, 'A') : unit;
}

/**
 * Text of one value in the table and in the saved PNG. null = undefined on this signal.
 * @param {boolean} [current] the channel carries a current: voltage-type items are shown in amps
 */
export function formatMeasurement(item, v, current = false) {
    const info = itemInfo(item);
    if (v === undefined) return '—';
    if (v === null || Number.isNaN(v)) return '—';
    const unit = unitFor(info ? info.unit : '', current);
    if (unit === 'count') return String(Math.round(v));
    if (unit === '%') return `${(v * 100).toFixed(Math.abs(v) < 0.1 ? 2 : 1)} %`;
    if (unit === '°') return `${v.toFixed(Math.abs(v) < 100 ? 1 : 0)} °`;
    if (unit.includes('²')) return formatSquared(v, unit);
    return formatSI(v, unit);
}
