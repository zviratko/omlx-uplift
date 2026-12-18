const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

function vanishedBlock() {
    const src = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift.js'), 'utf8');
    const start = src.indexOf('    // vanished active rows');
    const end = src.indexOf('    // short requests only', start);
    assert.ok(start >= 0 && end > start, 'vanished-active block found');
    return src.slice(start, end);
}

function runVanished({ ageMs, feedState }) {
    const now = Date.now();
    const slot = { terminal: false, state: 'generating', lastSeen: now - ageMs };
    const S = {
        ifSlots: new Map([['r1', slot]]),
        reqFeedRows: new Map([['r1', { state: feedState }]]),
    };
    const landed = [];
    const ifTerminal = () => null;
    const ifLand = (sl, state) => {
        sl.terminal = true;
        sl.tstate = state;
        landed.push(state);
    };
    // The function body is the repository's own static source slice, not
    // interpolated input, so new Function is safe here.
    new Function('S', 'seen', 'now', 'ifTerminal', 'ifLand', vanishedBlock())(
        S, new Set(), now, ifTerminal, ifLand);
    return { slot, landed };
}

test('stale generating row lands DONE even when the request feed still says generating', () => {
    const { slot, landed } = runVanished({ ageMs: 16_000, feedState: 'generating' });
    assert.deepEqual(landed, ['done']);
    assert.equal(slot.terminal, true);
    assert.equal(slot.tstate, 'done');
});

test('fresh generating row stays live during the grace window', () => {
    const { slot, landed } = runVanished({ ageMs: 1_000, feedState: 'generating' });
    assert.deepEqual(landed, []);
    assert.equal(slot.terminal, false);
});
