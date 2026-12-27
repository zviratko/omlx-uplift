'use strict';
/* The server stores patch details as English sentences and uplift_patches.js
   matches them to localize them. A reworded sentence in Python would silently
   fall back to English, so each one is pinned on both sides here. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', 'omlx_uplift');
const src = fs.readFileSync(path.join(ROOT, 'static', 'uplift_patches.js'), 'utf8');
const en = JSON.parse(fs.readFileSync(path.join(ROOT, 'locales', 'en.json'), 'utf8'));

function load() {
    const a = src.indexOf('const PT_DETAILS = [');
    const b = src.indexOf('/* chip/lamp label for a server patch state;', a);
    assert.ok(a > 0 && b > a, 'PT_DETAILS block found');
    const seen = [];
    const C = { tf: (key, fb, vars) => {
        seen.push(key);
        assert.equal(en[key], fb, `${key}: fallback equals en.json`);
        return fb.replace(/\{(\w+)\}/g, (m, k) => (vars && k in vars ? vars[k] : m));
    } };
    const fn = new Function('C', 'ptMsg', src.slice(a, b) + '\nreturn { ptDetail, PT_DETAILS };')(
        C, (k, fb) => C.tf(k, fb));
    return { ...fn, seen };
}

/* [python file, literal that must exist there, full sentence, key suffix, values shown] */
const CASES = [
    ['patch_ops.py', 'enabled — applies on ', 'enabled — applies on the next server restart', 'enabled_restart', []],
    ['patch_ops.py', 'enabled — applies on ', 'enabled — applies on the next omlx-dev build', 'enabled_build', []],
    ['patch_ops.py', 'disabled — nothing to restore (never applied)', 'disabled — nothing to restore (never applied)', 'never_applied', []],
    ['patch_ops.py', 'disabled — restores on ', 'disabled — restores on the next server restart', 'disabled_next', []],
    ['patch_ops.py', 'disabled — restores on ', 'disabled — restores on the next omlx-dev build', 'disabled_build', []],
    ['patchsync.py', 'disabled — files restored', 'disabled — files restored', 'disabled_restored', []],
    ['curated.py', 'retired from the patch catalog - disabled; deleted by the ',
        'retired from the patch catalog - disabled; deleted by the first catalog sync 14 days after retirement unless you enable it', 'retired', ['14']],
    ['patch_check.py', 'applied to the omlx-dev build sources', 'applied to the omlx-dev build sources', 'build', []],
    ['patch_check.py', 'did not fit ', 'applied to the omlx-dev build sources as v2 (v3 did not fit the current sources)', 'build_as', ['v2', 'v3']],
    ['patch_check.py', '(the current sources already carry the ',
        'applied to the omlx-dev build sources (the current sources already carry the content — no separate commit)', 'carried', []],
    ['patchsource.py', 'applied to the running server (a restart ', 'applied to the running server (a restart re-mounts it)', 'running', []],
    ['patchsource.py', 'dev scope — applied to the omlx-dev build ', 'dev scope — applied to the omlx-dev build sources, not to the running server', 'dev_scope', []],
    ['patchsync.py', 'vanilla bytes restored here — the ',
        'vanilla bytes restored here — the omlx-dev branch carries it at the next build', 'vanilla_restored', []],
    ['curated.py', 'installed from catalog ', 'installed from catalog (optional tier) — not enabled', 'optional', []],
    ['patch_add.py', 'validated, not enabled', 'validated, not enabled', 'not_enabled', []],
    ['patch_add.py', 'validated, safeguards need approval', 'validated, safeguards need approval', 'need_approval', []],
    ['patchsource.py', 'the next server restart', 'v4 validated, awaiting the next server restart', 'await_restart', ['v4']],
    ['patchsource.py', 'the next omlx-dev build', 'v4 validated, awaiting the next omlx-dev build', 'await_build', ['v4']],
    ['patchsync.py', 'auto-apply held — safeguards ', 'auto-apply held — safeguards need approval: kernel, abi', 'held', ['kernel, abi']],
    ['patch_add.py', 'fetched and validated', 'candidate v5 fetched and validated', 'candidate', ['v5']],
    ['patch_add.py', 'not yet validated', 'not yet validated', 'not_validated', []],
];

for (const [file, literal, sentence, suffix, values] of CASES) {
    test(`patch detail ${suffix} is matched and still written by ${file}`, () => {
        assert.ok(fs.readFileSync(path.join(ROOT, file), 'utf8').includes(literal),
            `${file} still writes "${literal}"`);
        const m = load();
        const out = m.ptDetail(sentence);
        assert.deepEqual(m.seen, ['uplift.patches.detail.' + suffix]);
        for (const v of values) assert.ok(out.includes(v), `${v} shown`);
        assert.doesNotMatch(out, /\{\w+\}/);
    });
}

test('the older stored "restores on next restart" is matched and an unknown detail is shown as sent', () => {
    const m = load();
    m.ptDetail('disabled — restores on next restart');
    assert.deepEqual(m.seen, ['uplift.patches.detail.disabled_next']);
    const err = "apply failed: context mismatch — collides with 'aaa-say'";
    assert.equal(load().ptDetail(err), err);
    assert.equal(load().ptDetail(null), '');
});
