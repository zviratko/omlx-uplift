/* Runtime divergence sync (owner 2026-12-21): the editor shows ONE banner,
   only for profiles whose ENGINE (runtime-signature) settings differ from
   the base, and its single button resets ONLY those runtime-divergent keys
   on the profiles. Request settings (sampling, thinking, kwargs) never get
   a banner and the sync never touches them. Behavioural proof on the real
   sliced functions (the editor part is a browser IIFE; new Function runs
   only the repository's own checked-in source). */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { editorSource } = require('./static-src.cjs');
const S = require('../omlx_uplift/static/modelspec.js');

const src = editorSource();
function region(a, b, label) {
    const i = src.indexOf(a), j = src.indexOf(b, i);
    assert.ok(i > 0 && j > i, 'slice region must exist: ' + label);
    return src.slice(i, j);
}
const CODE = [
    region('// dirty state keys -> the payload keys they own', 'function seModelIsLoaded', 'key maps'),
    region('function seInitSnap', 'function seBind', 'tab accessors'),
    region('function seRestoreTab', 'function seNextAutoName', 'tab restore'),
    region('async function seSyncBaseToProfiles', '\nreturn {\n    seBasePayload', 'sync + shared write'),
].join('\n');

function harness({ profiles, tabs = [], putFail = null } = {}) {
    const log = { put: [], post: [], cleared: [] };
    const MM_DATA = { profiles: JSON.parse(JSON.stringify(profiles)), divergence: [] };
    const D = {
        putJson: async (p, b) => { log.put.push([p, JSON.parse(JSON.stringify(b))]);
            if (putFail) throw Object.assign(new Error('server ' + putFail), { status: putFail });
            return {}; },
        postJson: async (p, b) => { log.post.push([p, JSON.parse(JSON.stringify(b))]); return {}; },
    };
    const window = { UpliftModelSpec: { adaptToServerSettings: ov => ov } };
    const st = { seTabs: tabs, seActiveTab: 'base', seBaseVals: {}, seValues: {},
                 seModel: 'M1', seFormModel: { id: 'M1' } };
    for (const n of Object.keys(st)) {
        if (n in globalThis) delete globalThis[n];
        Object.defineProperty(globalThis, n, { configurable: true,
            get: () => st[n], set: v => { st[n] = v; } });
    }
    const api = new Function('D', 'API', 'window', 'MM_DATA', 'CHIPS', 'MM_GLUE',
        'document', 'seNormalizeKwargs', 'renderEditorFields', 'seModelEntry', 'CORE',
        CODE + '\nreturn { seSyncBaseToProfiles };')(
        D, '', window, MM_DATA,
        { clearProfileCache: m => log.cleared.push(m) },
        { toast: () => {}, modelSettingsFields: async () => null },
        { getElementById: () => null, querySelector: () => null },
        () => {}, () => {}, () => ({}), st);
    return { api, log, MM_DATA, st };
}

test('request-only differences are no runtime divergence (no banner)', () => {
    const base = { temperature: 1.0, top_p: 0.95, mtp_enabled: true };
    const prof = { temperature: 0.3, top_p: 0.8, top_k: 20, mtp_enabled: true,
                   chat_template_kwargs: '{"enable_thinking": false}' };
    assert.deepEqual(S.runtimeDiff(base, prof, null), []);
});

test('an engine setting difference is a runtime divergence', () => {
    const diff = S.runtimeDiff({ mtp_enabled: true, temperature: 1 },
                               { mtp_enabled: false, temperature: 0.3 }, null);
    assert.deepEqual(diff.map(r => r.key), ['mtp_enabled']);
});

test('sync resets ONLY the runtime-divergent keys; request overrides survive', async () => {
    const profiles = [{ name: 'p', display_name: 'p', api_name: 'p', settings: {
        mtp_enabled: false, temperature: 0.3, top_p: 0.8,
        chat_template_kwargs: '{"enable_thinking": false}' } }];
    const h = harness({ profiles });
    const n = await h.api.seSyncBaseToProfiles(
        [{ name: 'p', display_name: 'p', diff: [{ key: 'mtp_enabled' }] }]);
    assert.equal(n, 1);
    assert.equal(h.log.put[0][0], '/admin/api/models/M1/profiles/p');
    assert.deepEqual(h.log.put[0][1].settings, { temperature: 0.3, top_p: 0.8,
        chat_template_kwargs: '{"enable_thinking": false}' },
        'mtp_enabled inherits from the base again; nothing else changed');
    assert.deepEqual(h.log.cleared, ['M1'], 'alias chips cache invalidated');
});

test('sync drops a legacy twin together with its key', async () => {
    const profiles = [{ name: 'p', display_name: 'p', settings: {
        mtp_adaptive_max_depth: '4', mtp_num_draft_tokens: 4, temperature: 0.5 } }];
    const h = harness({ profiles });
    await h.api.seSyncBaseToProfiles(
        [{ name: 'p', display_name: 'p', diff: [{ key: 'mtp_adaptive_max_depth' }] }]);
    assert.deepEqual(h.log.put[0][1].settings, { temperature: 0.5 });
});

test('an open profile tab re-bases on the written record (no stale re-save)', async () => {
    const profiles = [{ name: 'fast', display_name: 'fast', settings: { mtp_enabled: false, temperature: 0.9 } }];
    const tab = { id: 'p1', profileId: 'fast', overrides: { mtp_enabled: false, temperature: 0.9 },
        _ovSnap: {}, workVals: {}, origVals: {}, dirty: new Set(['top_k']) };
    const h = harness({ profiles, tabs: [{ id: 'base', dirty: new Set(), origVals: {} }, tab] });
    await h.api.seSyncBaseToProfiles(
        [{ name: 'fast', display_name: 'fast', diff: [{ key: 'mtp_enabled' }] }]);
    assert.equal(tab.dirty.size, 0);
    assert.deepEqual(tab.overrides, { temperature: 0.9 });
    assert.deepEqual(JSON.parse(JSON.stringify(h.MM_DATA.profiles[0].settings)), { temperature: 0.9 });
});

test('missing base model: the classic PUT 404 falls back to the uplift upsert', async () => {
    const profiles = [{ name: 'p', display_name: 'p', settings: { mtp_enabled: false } }];
    const h = harness({ profiles, putFail: 404 });
    const n = await h.api.seSyncBaseToProfiles(
        [{ name: 'p', display_name: 'p', diff: [{ key: 'mtp_enabled' }] }]);
    assert.equal(n, 1);
    assert.equal(h.log.post.length, 1);
    assert.equal(h.log.post[0][0], '/uplift/api/models/M1/profiles');
    assert.deepEqual(h.log.post[0][1].settings, {});
});

test('a NON-404 PUT failure propagates - no silent success', async () => {
    const profiles = [{ name: 'p', display_name: 'p', settings: { mtp_enabled: false } }];
    const h = harness({ profiles, putFail: 500 });
    await assert.rejects(() => h.api.seSyncBaseToProfiles(
        [{ name: 'p', display_name: 'p', diff: [{ key: 'mtp_enabled' }] }]));
});

test('editor: one runtime banner, no apply-edits line, no expander', () => {
    const dv = fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static',
        'uplift_mmeditor_divergence.js'), 'utf8');
    assert.doesNotMatch(dv, /renderApplyEditsLine|seDivergenceEditApplyBtn|seApplyBaseEditsToProfiles|se-div-detail|editsync/);
    assert.match(dv, /const diff = S\.runtimeDiff\(baseP, seProfilePayload\(p\), CORE\.seFormModel\);/);
    assert.match(dv, /if \(!diverging\.length\) \{ if \(host\) host\.remove\(\); return; \}/);
});
