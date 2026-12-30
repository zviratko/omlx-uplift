// Models/Manager toolbar: Prune loads its dialog on demand, Rescan mirrors
// classic's Reload. Runs the real module with stubbed DOM and network.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { STATIC_DIR } = require('./static-src.cjs');
const SRC = fs.readFileSync(path.join(STATIC_DIR, 'uplift_modelmgr.js'), 'utf8');

function harness({ models = [], confirm = true, reload = {}, loadFails = false } = {}) {
    const els = {}, log = [], toasts = [], asked = [];
    const $ = id => els[id] || (els[id] = { attrs: {},
        setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; } });
    const U = { state: { API: '' }, mmTemplates: { init() {} },
        mmTable: { render: f => log.push('render:' + f) } };
    const D = { $, errText: e => e.message, toast: (t, c) => toasts.push([t, c]),
        loadScript: async f => {
            log.push('load:' + f);
            if (loadFails) throw new Error('offline');
            U.helper = { openPruneDialog: async () => log.push('dialog') };
        },
        fetchJson: async u => { log.push('GET ' + u); return { models }; },
        postJson: async u => {
            log.push('POST ' + u);
            assert.equal(els['btn-rescan'].disabled, true);
            assert.equal(els['btn-rescan'].attrs['aria-busy'], 'true');
            if (reload instanceof Error) throw reload;
            return reload;
        } };
    const C = { t: k => k, tf: (k, en, v) => en.replace(/\{(\w+)\}/g, (_, n) => v[n]) };
    vm.runInNewContext(SRC, { document: {}, window: { Uplift: U, UpliftCore: C, UpliftDom: D,
        confirm: q => { asked.push(q); return confirm; } } });
    return { els, log, toasts, asked };
}

test('prune works on Manager without visiting Helper, and loads the dialog file once', async () => {
    const { els, log } = harness();
    await els['btn-prune'].onclick();
    await els['btn-prune'].onclick();
    assert.deepEqual(log, ['load:./uplift_helper.js', 'dialog', 'dialog']);
    assert.equal(els['btn-prune'].disabled, false);
});

test('prune says so when the dialog file cannot be loaded', async () => {
    const { els, toasts } = harness({ loadFails: true });
    await els['btn-prune'].onclick();
    assert.match(toasts[0][0], /offline/);
    assert.equal(els['btn-prune'].disabled, false);
});

test('the real helper exports the dialog and no longer binds the button itself', () => {
    const helper = fs.readFileSync(path.join(STATIC_DIR, 'uplift_helper.js'), 'utf8');
    assert.match(helper, /Uplift\.helper = \{[^}]*\bopenPruneDialog\b/);
    assert.doesNotMatch(helper, /\$\('btn-prune'\)/);
});

test('rescan with nothing loaded posts at once, repaints and restores the button', async () => {
    const { els, log, asked, toasts } = harness({ models: [{ id: 'a' }, { id: 'b' }] });
    await els['btn-rescan'].onclick();
    assert.equal(asked.length, 0);
    assert.ok(log.includes('POST /admin/api/reload') && log.includes('render:true'));
    assert.match(toasts[0][0], /2 models/);
    assert.equal(els['btn-rescan'].disabled, false);
    assert.equal(els['btn-rescan'].textContent, 'Rescan model folder');
    assert.deepEqual(els['btn-rescan'].attrs, {});
});

test('rescan names loaded and loading models; declining sends nothing', async () => {
    const { els, log, asked } = harness({ confirm: false,
        models: [{ id: 'a', loaded: true }, { id: 'b', is_loading: true }, { id: 'c' }] });
    await els['btn-rescan'].onclick();
    assert.match(asked[0], /a, b\./);
    assert.ok(!log.some(l => l.startsWith('POST')));
    assert.equal(els['btn-rescan'].disabled, false);
});

test('rescan shows server failures and unsaved settings', async () => {
    const bad = harness({ reload: new Error('no such folder') });
    await bad.els['btn-rescan'].onclick();
    assert.match(bad.toasts[0][0], /no such folder/);
    assert.equal(bad.els['btn-rescan'].disabled, false);
    const warn = harness({ reload: { settings_error: 'disk full' } });
    await warn.els['btn-rescan'].onclick();
    assert.match(warn.toasts[1][0], /disk full/);
});
