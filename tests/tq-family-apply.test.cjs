/* TQ-FAMILY (user 2026-12-04): seApplyBaseEditsToProfiles must carry the
   turboquant master switch whenever any family member is in the edit set.
   Without it, a profile that stores turboquant_kv_enabled=false from an
   older base state receives scheme/bits overrides that are dead at request
   time - the user sees "apply did nothing". The pushKeys block is sliced
   verbatim from the shipped source (repo source only, no external input)
   and driven directly with Set inputs. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { STATIC_DIR } = require('./static-src.cjs');

const src = fs.readFileSync(
    path.join(STATIC_DIR, 'uplift_mmeditor.js'), 'utf8');
const start = src.indexOf('const pushKeys = new Set(edits);');
const end = src.indexOf('let n = 0;', start);
assert.ok(start > 0 && end > start, 'pushKeys slice found');
const block = src.slice(start, end);
// the block declares pushKeys from the edits parameter; wrap and return it
const buildPushKeys = new Function('edits', block + '\nreturn pushKeys;');

test('TQ-FAMILY: turboquant edits carry the master switch', () => {
    const pk = buildPushKeys(
        new Set(['turboquant_kv_scheme', 'turboquant_kv_bits']));
    assert.ok(pk.has('turboquant_kv_enabled'),
        'master must be carried so scheme/bits are not dead overrides');
    assert.ok(pk.has('turboquant_kv_scheme'));
    assert.ok(pk.has('turboquant_kv_bits'));
});

test('TQ-FAMILY: a single turboquant key still carries the master', () => {
    const pk = buildPushKeys(new Set(['turboquant_kv_bits']));
    assert.ok(pk.has('turboquant_kv_enabled'));
});

test('TQ-FAMILY: non-turboquant edits do NOT carry the master', () => {
    const pk = buildPushKeys(new Set(['max_tokens', 'temperature']));
    assert.ok(!pk.has('turboquant_kv_enabled'),
        'unrelated edits must not inject the turboquant master');
    assert.ok(pk.has('max_tokens'));
    assert.ok(pk.has('temperature'));
});