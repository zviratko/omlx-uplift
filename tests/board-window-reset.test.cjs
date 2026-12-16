/* WIN-RESET-1 (user 2026-12-16): a click on the board window sets every
   card to it (per-card windows and zooms cleared); cards can then pick
   their own again. Behaviour test on the real function. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const SRC = fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_charts.js'), 'utf8');

function slice(name) {
    const at = SRC.indexOf('function ' + name + '(');
    assert.ok(at >= 0, name);
    let depth = 0;
    for (let i = SRC.indexOf('{', at); i < SRC.length; i++) {
        if (SRC[i] === '{') depth++;
        else if (SRC[i] === '}' && --depth === 0) return SRC.slice(at, i + 1);
    }
    throw new Error('unterminated ' + name);
}

function harness(layout, zoom) {
    const calls = { fetch: [], draw: [], saved: 0, history: 0 };
    const ctx = {
        layout, cardZoom: zoom, historyDirty: false,
        metricCharts: new Map([['met-a', {}], ['met-b', {}]]),
        C: { saveLayout() { calls.saved++; } }, localStorage: {},
        renderCardTsRows() {}, redrawCharts() {}, drawAllMetricCharts() {},
        loadChartHistory() { calls.history++; },
        metricFetch(id) { calls.fetch.push(id); }, drawMetricChart(id) { calls.draw.push(id); },
    };
    vm.runInNewContext(slice('setGlobalWindow') + '\nthis.setGlobalWindow = setGlobalWindow;', vm.createContext(ctx));
    return { ctx, calls };
}

test('a board window click clears every per-card window and zoom', () => {
    const layout = { chartWindowSec: 300, metricWin: { 'met-a': 3600, 'chart-tps': 60 } };
    const h = harness(layout, { 'met-b': { from: 1, to: 2 } });
    h.ctx.setGlobalWindow(900);
    assert.equal(layout.chartWindowSec, 900);
    assert.deepEqual(layout.metricWin, {});
    assert.deepEqual(Object.keys(h.ctx.cardZoom), []);
    assert.deepEqual(h.calls.fetch.sort(), ['met-a', 'met-b'], 'every metric card refetches');
    assert.equal(h.calls.saved, 1);
});

test('clicking the already active window still resets the cards', () => {
    const layout = { chartWindowSec: 300, metricWin: { 'met-a': 3600 } };
    const h = harness(layout, {});
    h.ctx.setGlobalWindow(300);
    assert.deepEqual(layout.metricWin, {});
    assert.equal(h.calls.saved, 1, 'the cleared overrides are saved');
    assert.deepEqual(h.calls.fetch.sort(), ['met-a', 'met-b']);
});

test('the board hint says what a click does', () => {
    const en = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'locales', 'en.json'), 'utf8'));
    assert.match(en['uplift.board.window_hint'], /every card/);
});
