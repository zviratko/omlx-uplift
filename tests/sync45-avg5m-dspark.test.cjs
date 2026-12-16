/* SYNC-1 run 45 (upstream 2026-12-02 range d4c43773..b4323bc9):
 *
 * 1) 25987f7e #5494 - classic's Active Models footer gained a client-side
 *    5-minute mean of the summed in-flight rates. Uplift mirrors it in the
 *    Requests tile label (uplift.js recordThroughputSample). The averaging
 *    rule is BEHAVIOUR, so it is tested by slicing the function VERBATIM
 *    out of the checked-in source and running it against a stubbed clock
 *    and C.tf (card-idle.test.cjs pattern).
 *
 * 2) a94e4533 #5712 - the oq quantizer shows 'Bundled DSpark drafter'
 *    instead of the preserve-MTP row for Inkling 2 checkpoints carrying a
 *    bundled drafter. The uplift port gates rowMtp with the note as its
 *    reason (qzGate dim+reason idiom). The form has no vm harness, so this
 *    half is pinned by source shape.
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { STATIC_DIR } = require('./static-src.cjs');

const UPLIFT_SRC = fs.readFileSync(path.join(STATIC_DIR, 'uplift.js'), 'utf8');
const MODELSOPS_SRC = fs.readFileSync(
    path.join(STATIC_DIR, 'uplift_modelsops.js'), 'utf8');
const INDEX_SRC = fs.readFileSync(path.join(STATIC_DIR, 'index.html'), 'utf8');

function slice(src, name) {
    const at = src.indexOf('function ' + name + '(');
    assert.ok(at >= 0, 'function not found: ' + name);
    let depth = 0;
    for (let i = src.indexOf('{', at); i < src.length; i++) {
        if (src[i] === '{') depth++;
        else if (src[i] === '}' && --depth === 0) return src.slice(at, i + 1);
    }
    throw new Error('unterminated function ' + name);
}

function avg5Harness() {
    // The two module consts the function closes over, taken from the file
    // itself so a retune (window size) lands in the test too.
    const consts = UPLIFT_SRC.match(
        /const AVG5_WINDOW_MS = [^\n]+\nconst avg5Samples = \[\];/);
    assert.ok(consts, 'AVG5_WINDOW_MS / avg5Samples consts not found');
    let now = 1_000_000;
    const body = `
        ${consts[0]}
        const C = { tf: (k, fb) => fb };
        ${slice(UPLIFT_SRC, 'recordThroughputSample')}
        ${slice(UPLIFT_SRC, 'avg5Label')}
        return { recordThroughputSample, avg5Samples };
    `;
    const api = vm.runInNewContext('(() => {' + body + '})()',
        { Date: { now: () => now }, Object, Array });
    return {
        ...api,
        advance: (ms) => { now += ms; },
    };
}

test('idle dashboard paints the 5m readout as dashes and keeps no samples', () => {
    const h = avg5Harness();
    assert.equal(h.recordThroughputSample({ models: [] }),
        'Avg 5m: — · —');
    assert.equal(h.recordThroughputSample({}), 'Avg 5m: — · —');
    assert.deepEqual(h.avg5Samples, [],
        'zero-traffic snapshots must not enter the window');
});

test('the readout averages only traffic snapshots, per side, classic format', () => {
    const h = avg5Harness();
    const snap = (genTps, prefillSpeed) => ({
        models: [{
            generating: genTps === null ? [] : [{ rid: 'a', tps: genTps }],
            prefilling: prefillSpeed === null ? [] : [{ rid: 'b', speed: prefillSpeed }],
        }],
    });
    h.recordThroughputSample(snap(10, 100));
    // Second sample generates only: the prefill mean stays over the
    // samples that HAD prefill traffic (classic avg(key) rule).
    let txt = h.recordThroughputSample(snap(20, null));
    assert.equal(txt, 'Avg 5m: 15.0 tok/s gen · 100 tok/s prefill');
    // Generation stops entirely: no new sample, the gen mean still reads
    // the last window content until it ages out.
    txt = h.recordThroughputSample(snap(null, null));
    assert.equal(txt, 'Avg 5m: 15.0 tok/s gen · 100 tok/s prefill');
});

test('samples older than the 5-minute window are pruned', () => {
    const h = avg5Harness();
    h.recordThroughputSample({
        models: [{ generating: [{ rid: 'a', tps: 40 }], prefilling: [] }] });
    h.advance(5 * 60 * 1000 + 1);
    assert.equal(h.recordThroughputSample({ models: [] }), 'Avg 5m: — · —',
        'the aged sample must drop out of the window');
    assert.equal(h.avg5Samples.length, 0);
});

test('the readout is painted per snapshot in render (snapshot = fallback path)', () => {
    // SHORT-REQ-1: render() hands the snapshot to paintRates(), which paints
    // the live columns while the stream is open and this snapshot text
    // otherwise (the window keeps filling either way).
    assert.match(UPLIFT_SRC, /\n    paintRates\(s\);\n/);
    assert.match(slice(UPLIFT_SRC, 'paintRates'),
        /const snapTxt = recordThroughputSample\(s\);[\s\S]*\$\('v-avg5m'\)\.textContent = snapTxt;/);
    assert.match(INDEX_SRC, /<span id="v-avg5m"><\/span>/,
        'the Requests tile label must carry the span');
});

test('classic keys drive the readout labels (zero uplift locale churn)', () => {
    for (const key of ['status.active_models.avg_window',
        'status.active_models.avg_gen', 'status.active_models.avg_prefill'])
        assert.match(UPLIFT_SRC, new RegExp("C\\.tf\\('" + key + "'"),
            key + ' must resolve through the merged classic catalog');
});

/* ---- a94e4533: bundled DSpark drafter in the oq quantizer form ---- */

test('the oq form reads has_bundled_dspark off the model DTO', () => {
    assert.match(MODELSOPS_SRC,
        /const hasDspark = !!\(m && m\.has_bundled_dspark\);/);
});

test('a bundled drafter gates the preserve-MTP row with classic\'s note', () => {
    assert.match(MODELSOPS_SRC, /qzGate\(rowMtp, hasMtp && !hasDspark,/,
        'the MTP row must close when the checkpoint carries a bundled drafter');
    assert.match(MODELSOPS_SRC,
        /C\.tf\('models\.oq\.bundled_dspark', 'Bundled DSpark drafter'\)/);
    assert.match(MODELSOPS_SRC,
        /C\.tf\('models\.oq\.bundled_dspark_help',\s*'Automatically preserved during quantization\.'\)/);
    assert.match(MODELSOPS_SRC, /if \(!hasMtp \|\| hasDspark\) cbMtp\.checked = false;/,
        'a closed gate must un-check the switch (qzGate doctrine)');
});

test('preserve_mtp stays gated by has_mtp_heads in both payloads', () => {
    // The drafter rides the output automatically; the flag must NOT start
    // travelling on has_bundled_dspark.
    assert.match(MODELSOPS_SRC,
        /preserve_mtp: \(m\.has_mtp_heads && cbMtp\.checked\) \? 'true' : 'false'/,
        'estimate param shape unchanged');
    assert.match(MODELSOPS_SRC,
        /preserve_mtp: m\.has_mtp_heads \? cbMtp\.checked : false/,
        'start payload shape unchanged');
});
