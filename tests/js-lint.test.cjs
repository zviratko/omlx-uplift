/* Correctness lint of the dashboard scripts as part of the node suite
(owner 2026-12-15: "always - as part of the tests when we finish a chunk of
work"). scripts/js-lint.sh runs pinned ESLint with correctness rules only:
names not defined anywhere in reach, duplicate keys, redeclares. These
break a branch at runtime (ReferenceError) while node --check and the
source-shape tests stay green - see tests/scan-undefined-names.test.cjs for
the four bugs the first run found. No npm (or offline first install):
the test skips with the reason instead of failing. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const SCRIPT = path.join(__dirname, '..', 'scripts', 'js-lint.sh');

test('dashboard scripts pass the correctness lint', (t) => {
    const r = spawnSync('sh', [SCRIPT], { encoding: 'utf8', timeout: 180000 });
    if (r.status === 2) { t.skip((r.stderr || '').trim() || 'js-lint tool unavailable'); return; }
    assert.strictEqual(r.status, 0,
        'eslint findings (run scripts/js-lint.sh):\n' + (r.stdout || '') + (r.stderr || ''));
});
