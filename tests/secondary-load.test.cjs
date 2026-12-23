// VM slices use only checked-in controller code. Exercise real route resolution
// with a controllable script loader, including late completion after navigation.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { STATIC_DIR } = require('./static-src.cjs');
const read = f => fs.readFileSync(path.join(STATIC_DIR, f), 'utf8');
const js = read('uplift.js');

test('status boot omits secondary scripts, but keeps header, cache and resize actions', () => {
    const html = read('index.html');
    for (const name of ['uplift_about','uplift_usage','uplift_gsys','uplift_helper','uplift_mmchips',
        'uplift_mmtemplates','uplift_mmtable','uplift_modelmgr','modelspec','uplift_dirty',
        'uplift_widgets','uplift_reqsearch','uplift_inspector'])
        assert.ok(!html.includes(`src="./${name}.js"`), name);
    const boot = read('uplift_boot.js');
    assert.match(boot, /cache-actions/);
    assert.match(boot, /upUpdateArm\(!!\(d && d.dev\)\)/);
    assert.match(boot, /resize.*CH.renderCardTsRows/);
});

function harness() {
    const U = {}, calls = [], loaded = [], location = {hash:'#settings-resource'};
    const history = {replaceState(a,b,url) { location.hash = url.slice(url.indexOf('#')); }};
    const D = {loadScript: async file => {
        loaded.push(file);
        const name = file.replace('./uplift_', '').replace('.js', '');
        if (name === 'mmtable') assert.ok(U.mmchips && U.mmtemplates);
        if (name === 'modelmgr') assert.ok(U.mmtemplates);
        U[name] = new Proxy({}, {get: (_, fn) => () => calls.push(name + '.' + fn)});
    }};
    const source = js.slice(js.indexOf('const TABS ='), js.indexOf('function applyTab()'));
    const api = vm.runInNewContext(`${source}\n({runSecondary, currentTab, currentSub, normalizeSettingsHash})`, {
        window:{Uplift:U, UpliftGSpec: require('../omlx_uplift/static/uplift_gspec.js')},
        location, history, document:{documentElement:{dataset:{}}}, layout:{}, D,
    });
    const visit = hash => {
        location.hash = hash;
        api.normalizeSettingsHash();
        const tab = api.currentTab();
        return api.runSecondary(tab, api.currentSub(tab));
    };
    return {visit, calls, loaded, location};
}

test('classic settings deep link, usage/logs, about and model dependencies load on entry', async () => {
    const {visit, calls, loaded, location} = harness();
    await visit('#settings-resource');
    assert.equal(location.hash, '#settings/resource_management');
    assert.ok(calls.includes('gsys.pollGlobalSettings'));
    await visit('#usage'); await visit('#logs');
    assert.equal(calls.filter(c => c === 'usage.initUsageRange').length, 1);
    assert.ok(calls.includes('usage.pollLogs') && calls.includes('usage.pollUsage'));
    await visit('#status/about');
    assert.ok(calls.includes('about.render'));
    await visit('#models/manager'); await visit('#models/helper');
    assert.ok(calls.includes('modelmgr.renderTemplates') && calls.includes('helper.renderHelperModels'));
    assert.ok(loaded.includes('./modelspec.js'));
});

test('leaving a tab during script load suppresses stale renders', async () => {
    const {visit, calls} = harness();
    await Promise.all([visit('#usage'), visit('#status')]);
    assert.ok(!calls.includes('usage.pollUsage'));
});
