'use strict';
/* A hint that tells the user to press a button must use the label the button
   shows in the same language. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const DIR = path.join(__dirname, '..', 'omlx_uplift', 'locales');
const PAIRS = [
    ['uplift.se.apply_on_restart', 'uplift.envcat.e_model'],
    ['uplift.se.save_then_restart_title', 'uplift.envcat.e_model'],
    ['uplift.se.save_then_restart_title', 'uplift.btn.save'],
    ['uplift.toast.restart_no_supervisor', 'uplift.btn.force_restart'],
    ['uplift.gs.save_restart_title', 'uplift.envcat.e_server'],
];
for (const f of fs.readdirSync(DIR).filter(x => x.endsWith('.json'))) {
    test(`${f}: hints name buttons by their own label`, () => {
        const d = JSON.parse(fs.readFileSync(path.join(DIR, f), 'utf8'));
        for (const [hint, label] of PAIRS)
            assert.ok(d[hint].includes(d[label]), `${hint} must contain "${d[label]}": ${d[hint]}`);
    });
}
