/* SYNC-1 run 50 mirror (upstream 522446bf #6037 + 8603909e #6039): the
   throughput run now emits a `features` SSE event with the acceleration
   flags that really apply, the drafter it attached, and the drafter
   features that are on in settings but did not attach. Classic shows them
   in a box above the results with an amber 'no drafter attached' line.
   The uplift Throughput lane mirrors that box via classic's catalog keys.
   TP.onEvent / renderFeatures are driven with a fake DOM: gid() returns
   one recording element, el() builds plain objects. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

const tpFactory = require(path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_bench_tp.js'));

function makeBox() {
    return {
        hidden: true, kids: [],
        replaceChildren(...k) { this.kids = k; },
    };
}

function makeCore(t, box) {
    const noop = () => {};
    return {
        W: () => ({}), dom: {}, errText: String, api: () => '',
        t: t, ta: (k, en) => ({ k: k, en: en, s: t(k, en) }),
        benchGpuWatts: noop, gpuNoteText: () => '',
        el: (tag, cls, text) => ({ tag: tag, cls: cls, text: text }),
        busyLabel: () => '', labeled: noop, check: noop, checkI18n: noop,
        gid: (id) => (id === 'bench-tp-features' ? box : null),
        streamInterrupted: noop, statusLine: noop, setBar: noop,
        advancedSection: noop, checkedVals: () => [], fmtNum: String,
        fmtMemory: String, buildThroughputText: () => '', simpleTable: noop,
        loadHistory: async () => {}, resultsHead: () => [], tpTip: () => '',
        tpDlCols: () => [], buildTpTables: () => ({}), tpHistoryBody: () => [],
        tpHistoryDl: () => {}, stopStream: noop,
    };
}

const asKey = (k, fb) => k;
const asFb = (k, fb) => fb;

function drive(ev, t) {
    const box = makeBox();
    const TP = tpFactory(makeCore(t, box)).TP;
    const calls = [];
    const self = {
        state: {},
        renderStatus: (msg, isErr) => calls.push(['status', msg, !!isErr]),
        finish: (err) => calls.push(['finish', err]),
        renderFeatures: TP.renderFeatures,
    };
    TP.onEvent.call(self, ev);
    return { box, calls };
}

test('s50: features event shows the flags line with the drafter name', () => {
    const { box, calls } = drive({ type: 'features',
        features: [{ key: 'dflash', label: 'DFlash' }], drafter: 'Qwen4-DFlash',
        unattached: [] }, asFb);
    assert.strictEqual(box.hidden, false);
    assert.strictEqual(box.kids.length, 1);
    assert.strictEqual(box.kids[0].text, 'Acceleration flags: DFlash (Qwen4-DFlash)');
    assert.deepStrictEqual(calls, [], 'features is not terminal and leaves the status alone');
});

test('s50: unattached drafters render classic\'s amber line through its catalog key', () => {
    const { box } = drive({ type: 'features', features: [], drafter: null,
        unattached: ['DFlash', 'VLM MTP'] }, asFb);
    assert.strictEqual(box.kids.length, 1);
    assert.match(box.kids[0].cls, /warn-text/);
    assert.strictEqual(box.kids[0].text,
        'DFlash, VLM MTP is on in settings, but no drafter attached. This run measures without it.');
    const k = drive({ type: 'features', features: [{ key: 'x', label: 'X' }],
        unattached: ['DFlash'] }, asKey).box;
    assert.strictEqual(k.kids[0].text, 'bench.upload.flags_label: X');
    assert.strictEqual(k.kids[1].text, 'bench.results.drafter_not_attached');
});

test('s50: an empty features event (or a run reset) hides the box', () => {
    const { box } = drive({ type: 'features', features: [], unattached: [] }, asFb);
    assert.strictEqual(box.hidden, true);
    assert.deepStrictEqual(box.kids, []);
    const box2 = makeBox();
    const TP = tpFactory(makeCore(asFb, box2)).TP;
    TP.renderFeatures({ features: [{ key: 'a', label: 'A' }] });
    assert.strictEqual(box2.hidden, false);
    TP.renderFeatures(null);
    assert.strictEqual(box2.hidden, true);
});
