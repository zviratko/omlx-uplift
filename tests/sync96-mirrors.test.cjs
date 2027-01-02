/* SYNC-1 run 96 (range f3f8b3846..edc6dcfe4) source-shape pins for the two
   mirrors a DOM harness cannot reach: the Skip Vision Encoder row's new
   position and gate in the model-settings editor, and the throughput
   panel's 'Hold other requests' switch. House pattern: the editor is built
   by hand, so a shape pin is the only proof available (see
   uplift-static-ui-gate). */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const rd = f => fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift',
    'static', f), 'utf8');

test('run 96: the Skip Vision Encoder row sits above the external-engine note', () => {
    const src = rd('uplift_mmeditor_fields.js');
    const row = src.indexOf("seBind('bool', 'skip_vision_encoder'");
    const note = src.indexOf("if (extEngActive()) sect.__body.append(eeNote());   // UP-18 (3), classic MO:803");
    const grid = src.indexOf("g = grid();", note);
    assert.ok(row > -1 && note > -1 && grid > -1, 'all three anchors exist');
    assert.ok(row < note, 'the row renders before the amber note');
    assert.ok(note < grid, 'and the note before the section grid');
    // the gate is the encoder size, not the retired supported flag
    assert.match(src, /const visionEncoderBytes = \(\) => \{/);
    assert.match(src, /if \(visionEncoderBytes\(\)\) \{/);
    const body = src.slice(row, row + 600);
    assert.ok(!/skip_vision_encoder_supported/.test(body),
        'the row body reads the byte count, never the flag');
    // the old placement behind MoE Expert Offload is gone
    assert.ok(src.indexOf('skip_vision_encoder') < src.indexOf('moe_expert_offload_supported'),
        'no second copy left in the offload block');
});

test('run 96: the encoder gate follows the external engine that serves the model', () => {
    const src = rd('uplift_mmeditor_fields.js');
    assert.match(src, /eeEngines\.find\(e => e\.id === id\)/);
    assert.match(src, /eng \? eng\.vision_encoder_bytes/);
});

test('run 96: the throughput panel carries the hold switch on classic keys', () => {
    const src = rd('uplift_bench_tp.js');
    // classic's own i18n keys, so every locale translates with no locale edit
    assert.match(src, /checkI18n\('bench-tp-hold', 'bench\.config\.hold_requests',/);
    assert.match(src, /'Hold other requests', true\)/, 'checked by default');
    // dead for an external endpoint, and the payload folds it to false
    assert.match(src, /if \(hold\) hold\.disabled = extOn;/);
    assert.match(src, /hold_other_requests: !\(gid\('bench-tp-ext'\)/);
    // a reattached run restores its own switch
    assert.match(src, /holdEl\.checked = !!a\.hold_other_requests;/);
});

test('run 96: the A8 hint fallback carries the extended classic text', () => {
    const src = rd('uplift_mmeditor_fields.js');
    // upstream 0cee3a17a #7366 appended a sentence; the stale prefix copy
    // is the sweep's blind spot, so the full text is pinned here
    assert.match(src, /On some models, long prompts also use INT8 attention\./);
    assert.ok(!/ANE prefill\. Applies after the model reloads\.'/.test(src),
        'the pre-#7366 wording is gone');
});

test('run 96: agnes_moe joins the YaRN family set', () => {
    // the n-gram half is pinned in tests/oq-engram-parity.test.cjs
    assert.match(rd('modelspec.js'),
        /YARN_MODEL_TYPES = new Set\(\['qwen3_5', 'qwen3_5_moe', 'qwen4_exp',\s*'qwen4_moe', 'agnes_pro', 'agnes_moe'\]\)/);
});
