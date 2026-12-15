/* Shared Throughput/Memory charts are not rebuilt or drawn while their card
   is parked (compact board, tray). Shape pins on uplift_charts.js and the
   pop-out's null-column guard. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { STATIC_DIR } = require('./static-src.cjs');

const charts = fs.readFileSync(path.join(STATIC_DIR, 'uplift_charts.js'), 'utf8');
const pop = fs.readFileSync(path.join(STATIC_DIR, 'uplift_popout.js'), 'utf8');

test('redrawCharts skips parked shared charts', () => {
    const fn = charts.slice(charts.indexOf('function redrawCharts() {'), charts.indexOf('\nfunction rerenderChartsTheme('));
    assert.match(fn, /const tpsOn = !sharedParked\('chart-tps'\), memOn = !sharedParked\('chart-mem'\);/);
    assert.match(fn, /if \(!tpsOn && !memOn\) return;/);
    assert.match(fn, /const tpsD = tpsOn \? tpsWindowed\(\) : null, memD = memOn \? memWindowed\(\) : null;/);
    assert.match(charts, /function sharedParked\(id\) \{[\s\S]*?classList\.contains\('card-parked'\)/);
});

test('pop-out ignores a null column set', () => {
    assert.match(pop, /popout\.id === 'chart-tps' && tpsD\)/);
    assert.match(pop, /popout\.id === 'chart-mem' && memD\)/);
});
