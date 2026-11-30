/** timing.js — tiny throttle / debounce helpers shared by the plot views. */

export function throttle(fn, ms) {
    let last = 0, timer = 0, args = null;
    return (...a) => {
        args = a;
        const now = performance.now();
        if (now - last >= ms) { last = now; clearTimeout(timer); timer = 0; fn(...a); }
        else if (!timer) {
            timer = setTimeout(() => { timer = 0; last = performance.now(); fn(...args); }, ms - (now - last));
        }
    };
}

export function debounce(fn, ms) {
    let t = 0;
    return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
