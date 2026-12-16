/* SHORT-REQ-1 (user 2026-12-16): Avg 5m and html[data-load] read the 2 Hz
   event-fed livefeed columns (generation.tokens_s, prefill.tokens_s) while
   the stream is open. Measured before the change: 0.4 s and 1.0 s requests
   never reached the ~2 s stats snapshot the readout used; the live column
   counted 5600 of 5600 tokens. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const C = require('../omlx_uplift/static/core.js');

const col = pts => ({ ts: pts.map(p => p[0]), v: pts.map(p => p[1]) });

test('liveMeanNonZero: average while working, inside the window only', () => {
    const c = col([[0, 300], [500, 0], [1000, 280], [1500, 0], [400000, 100], [400500, 0]]);
    // window ending at 400500 covers only the last burst
    assert.equal(C.liveMeanNonZero(c, 300000, 400500), 100);
    // a window wide enough sees all non-zero samples, zeros do not dilute
    assert.ok(Math.abs(C.liveMeanNonZero(c, 1e6, 400500) - (300 + 280 + 100) / 3) < 1e-9);
    // nothing in the window -> 0 (the readout paints a dash)
    assert.equal(C.liveMeanNonZero(c, 300000, 1e7), 0);
    assert.equal(C.liveMeanNonZero(null, 300000, 0), 0);
});

test('liveMeanNonZero: a sub-tick burst between snapshots still counts', () => {
    // one 0.4 s request = one non-zero 500 ms window; a 2 s snapshot cadence
    // would have missed it entirely
    const c = col([[0, 0], [500, 250], [1000, 0]]);
    assert.equal(C.liveMeanNonZero(c, 300000, 5000), 250);
});

test('liveRateNow: a zero newest value is idle; else the recent peak', () => {
    assert.equal(C.liveRateNow(col([[0, 300], [500, 290], [1000, 0]]), 1500), 0,
        'change-driven frames: a trailing zero holds, the board is idle');
    assert.equal(C.liveRateNow(col([[0, 100], [500, 300], [1000, 200]]), 1500), 300,
        'a short burst is not diluted by the span');
    assert.equal(C.liveRateNow(col([[0, 900], [5000, 300]]), 1500), 300,
        'samples older than the span do not smooth in');
    assert.equal(C.liveRateNow(null, 1500), 0);
});
