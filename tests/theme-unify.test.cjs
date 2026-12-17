'use strict';
/* THEME-UNIFY + XMAS-1 (user 2026-12-16): one picker list with Auto, Day,
   Night, Enhanced on top; Night is the night-watch skin; monitor-83 and
   artelight left the package (magi / aperture replace them); the christmas
   skin is forced on 23-25 December until the user picks a theme. */
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const C = require('../omlx_uplift/static/core.js');

const STATIC = path.join(__dirname, '..', 'omlx_uplift', 'static');
const CRATES = path.join(__dirname, '..', 'omlx_uplift', 'skins-example');
const day = (m, d, y = 2026) => new Date(y, m - 1, d, 12, 0, 0);

test('seasonKey: only 23, 24 and 25 December (local date)', () => {
    assert.equal(C.seasonKey(day(12, 22)), null);
    assert.equal(C.seasonKey(day(12, 23)), '2026-xmas');
    assert.equal(C.seasonKey(day(12, 24)), '2026-xmas');
    assert.equal(C.seasonKey(day(12, 25)), '2026-xmas');
    assert.equal(C.seasonKey(day(12, 26)), null);
    assert.equal(C.seasonKey(day(1, 24, 2027)), null);
    assert.equal(C.seasonKey(new Date(2026, 11, 23, 0, 0, 1)), '2026-xmas');
    assert.equal(C.seasonKey(new Date(2026, 11, 25, 23, 59, 59)), '2026-xmas');
});

test('resolveTheme: auto follows the OS, Night is night-watch', () => {
    const now = day(6, 1);
    assert.equal(C.resolveTheme({ theme: 'auto' }, { now, dark: true }), 'night-watch');
    assert.equal(C.resolveTheme({ theme: 'auto' }, { now, dark: false }), 'aperture');
    assert.equal(C.resolveTheme({}, { now, dark: false }), 'aperture');
    assert.equal(C.resolveTheme({ theme: 'light' }, { now }), 'aperture');
    assert.equal(C.resolveTheme({ theme: 'enhanced' }, { now }), 'enhanced');
    assert.equal(C.resolveTheme({ theme: 'nerv' }, { now }), 'nerv');
    // a pinned version stays pinned
    assert.equal(C.resolveTheme({ theme: 'nerv-1762070400' }, { now }), 'nerv-1762070400');
});

test('resolveTheme: retired names follow their replacement', () => {
    const now = day(6, 1);
    assert.equal(C.resolveTheme({ theme: 'dark' }, { now }), 'night-watch');
    assert.equal(C.resolveTheme({ theme: 'monitor-83' }, { now }), 'magi');
    assert.equal(C.resolveTheme({ theme: 'artelight' }, { now }), 'aperture');
    assert.equal(C.resolveTheme({ theme: 'monitor-83-1762070400' }, { now }), 'magi');
    assert.equal(C.resolveTheme({ theme: '.bundled-artelight-3686927215' }, { now }), 'aperture');
    // the built-in Cockpit left too: it looked like Discovery One
    assert.equal(C.resolveTheme({ theme: 'cockpit' }, { now }), 'discovery-one');
    assert.ok(!C.THEMES.includes('cockpit'));
});

test('resolveTheme: christmas is forced in the window until the user picks', () => {
    const xmas = day(12, 24);
    assert.equal(C.resolveTheme({ theme: 'nerv' }, { now: xmas }), 'christmas');
    assert.equal(C.resolveTheme({ theme: 'auto' }, { now: xmas, dark: false }), 'christmas');
    // the user picked something in the window: his pick wins
    assert.equal(C.resolveTheme({ theme: 'nerv', seasonOff: '2026-xmas' }, { now: xmas }), 'nerv');
    // last year's opt-out does not cover this year
    assert.equal(C.resolveTheme({ theme: 'nerv', seasonOff: '2025-xmas' }, { now: xmas }), 'christmas');
    // the 26th: the saved theme is back without a click
    assert.equal(C.resolveTheme({ theme: 'nerv' }, { now: day(12, 26) }), 'nerv');
    assert.equal(C.seasonForced({ theme: 'nerv' }, xmas), true);
    assert.equal(C.seasonForced({ theme: 'nerv', seasonOff: '2026-xmas' }, xmas), false);
    assert.equal(C.seasonForced({ theme: 'nerv' }, day(12, 26)), false);
});

test('loadPrefs keeps a well-formed seasonOff and drops junk', () => {
    const items = {};
    const store = { getItem: k => items[k], setItem: (k, v) => { items[k] = v; } };
    C.savePrefs(store, { theme: 'nerv', seasonOff: '2026-xmas' });
    assert.equal(C.loadPrefs(store).seasonOff, '2026-xmas');
    C.savePrefs(store, { theme: 'nerv', seasonOff: 'forever' });
    assert.strictEqual(C.loadPrefs(store).seasonOff, undefined);
});

test('skinBase strips the bundled prefix and the version suffix', () => {
    assert.equal(C.skinBase('.bundled-night-watch-5181442345'), 'night-watch');
    assert.equal(C.skinBase('night-watch-1762070400'), 'night-watch');
    assert.equal(C.skinBase('night-watch'), 'night-watch');
});

test('picker: Auto, Day, Night (night-watch), Enhanced on top; no static Cockpit', () => {
    const html = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf8');
    const menu = html.slice(html.indexOf('id="dd-theme-menu"'));
    const block = menu.slice(0, menu.indexOf('</span>'));
    const picks = [...block.matchAll(/data-pick="([^"]+)"/g)].map(m => m[1]);
    assert.deepEqual(picks, ['auto', 'aperture', 'night-watch', 'enhanced']);
});

test('picker: one list - no "Skins" heading, night-watch not listed twice, no Cockpit', () => {
    const src = fs.readFileSync(path.join(STATIC, 'uplift.js'), 'utf8');
    const a = src.indexOf('function renderSkinsMenu()');
    const fn = src.slice(a, src.indexOf('\n}\n', a) + 2);
    assert.doesNotMatch(fn, /skins_heading/);
    assert.match(fn, /!C\.PICKER_SKINS\.includes\(C\.skinBase\(e\.name\)\)/);
    assert.doesNotMatch(fn, /cockpit/);
    const css = fs.readFileSync(path.join(STATIC, 'uplift.css'), 'utf8');
    assert.doesNotMatch(css, /data-theme="cockpit"/);
    for (const loc of fs.readdirSync(path.join(__dirname, '..', 'omlx_uplift', 'locales'))) {
        const txt = fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'locales', loc), 'utf8');
        assert.doesNotMatch(txt, /uplift\.theme\.(skins_heading|cockpit)"/, loc);
    }
});

test('crates: duplicates retired, christmas shipped', () => {
    const names = fs.readdirSync(CRATES);
    assert.ok(!names.includes('monitor-83.yml'));
    assert.ok(!names.includes('artelight.yml'));
    assert.ok(names.includes('christmas.yml'));
    assert.ok(names.includes('night-watch.yml'), 'Night needs its crate');
    assert.ok(names.includes('magi.yml') && names.includes('aperture.yml'), 'replacements must ship');
});

test('every picker row previews on hover, built-ins included', () => {
    const src = fs.readFileSync(path.join(STATIC, 'uplift.js'), 'utf8');
    const hooks = [...src.matchAll(/addEventListener\('(pointerover|focusin)'[\s\S]{0,160}?closest\('([^']+)'\)/g)]
        .map(m => m[2]);
    assert.deepEqual(hooks, ['a[data-pick]', 'a[data-pick]']);
});

test('preboot uses the shared resolver', () => {
    const src = fs.readFileSync(path.join(STATIC, 'uplift_preboot.js'), 'utf8');
    assert.match(src, /C\.resolveTheme\(p,/);
    assert.doesNotMatch(src, /\['light', 'dark', 'enhanced', 'cockpit'\]/);
});

/* Run the real pre-paint script against a fake document: in the window a
   cached christmas dir paints before first frame; a stale cache of another
   skin is never applied to the wrong selection. */
function preboot(prefs, cachedDir, now) {
    const items = { [C.PREFS_KEY]: JSON.stringify(prefs), [C.SKIN_DIR_KEY]: cachedDir };
    const head = [];
    const root = { dataset: {} };
    const RealDate = Date;
    class FakeDate extends RealDate { constructor(...a) { super(...(a.length ? a : [now.getTime()])); } }
    const ctx = {
        window: { UpliftCore: C }, Date: FakeDate, JSON,
        localStorage: { getItem: k => (k in items ? items[k] : null) },
        matchMedia: () => ({ matches: true }),
        document: { documentElement: root, createElement: () => ({}), head: { appendChild: n => head.push(n) } },
    };
    vm.runInNewContext(fs.readFileSync(path.join(STATIC, 'uplift_preboot.js'), 'utf8'), vm.createContext(ctx));
    return { theme: root.dataset.theme, links: head.map(n => n.href) };
}

test('preboot: christmas window paints the cached christmas dir', () => {
    const r = preboot({ theme: 'nerv' }, '.bundled-christmas-1234567890', day(12, 24));
    assert.equal(r.theme, '.bundled-christmas-1234567890');
    assert.equal(r.links.length, 1);
});

test('preboot: a cached dir of another skin is not applied', () => {
    const r = preboot({ theme: 'nerv' }, '.bundled-christmas-1234567890', day(12, 27));
    assert.equal(r.theme, undefined);
    assert.equal(r.links.length, 0);
});

test('preboot: legacy dark paints night-watch from the cache', () => {
    const r = preboot({ theme: 'dark' }, '.bundled-night-watch-5181442345', day(6, 1));
    assert.equal(r.theme, '.bundled-night-watch-5181442345');
});

test('the status light is a visible box (inline-block), not a zero-width span', () => {
    const css = fs.readFileSync(path.join(STATIC, 'uplift.css'), 'utf8');
    const rule = css.match(/^\.logo \.dot \{[^}]*\}/m);
    assert.ok(rule, '.logo .dot rule present');
    assert.match(rule[0], /display:\s*inline-block/);
    assert.match(rule[0], /width:\s*10px/);
});

test('the red status state outranks the header tint', () => {
    const css = fs.readFileSync(path.join(STATIC, 'uplift.css'), 'utf8');
    assert.match(css, /^header\.top \.logo \.dot\.bad \{ background: var\(--red\); \}/m);
});

test('no crate hangs its glow on the logo-dot icon pseudo (the icon would blink with it)', () => {
    for (const f of fs.readdirSync(CRATES)) {
        const y = fs.readFileSync(path.join(CRATES, f), 'utf8');
        if (!/logo-dot\.svg:/.test(y)) continue;
        assert.doesNotMatch(y, /\.logo \.dot(\.bad)?::after/, f);
    }
});

/* LOAD-1/LOAD-3: html[data-load] levels for skins = requests in flight */
const rows = (gen, pre) => ({ id: 'm', generating: Array(gen).fill({ tps: 5 }), prefilling: Array(pre || 0).fill({ speed: 9 }) });
test('activeRequests: generating and prefilling rows of every model count', () => {
    assert.equal(C.activeRequests([rows(2), rows(0, 1)]), 3);
    assert.equal(C.activeRequests([{ id: 'x', waiting: [{}] }]), 0, 'queued rows do not count');
    assert.equal(C.activeRequests(null), 0);
    assert.equal(C.activeRequests([null, {}]), 0);
});

test('loadAvg: one request that keeps the server busy climbs to 4, idle winds down', () => {
    const t0 = 1e12;
    let st = C.loadAvg(null, false, t0);
    assert.equal(st.level, 0);
    st = C.loadAvg(st, true, t0 + 500);
    assert.equal(st.level, 1, 'busy now is at least 1');
    const run = (busy, ms) => { for (let t = 500; t <= ms; t += 500) st = C.loadAvg(st, busy, st.t + 500); };
    run(true, 10000);
    assert.equal(st.level, 2, '~10 s busy');
    run(true, 20000);
    assert.equal(st.level, 4, '~30 s busy: flat out with one request');
    run(false, 2000);
    assert.ok(st.level >= 3, 'a short gap between requests barely moves it');
    run(false, 60000);
    assert.equal(st.level, 0, 'a minute of idle is idle');
});

test('loadAvg: half busy sits in the middle, a hidden tab gap counts as 5 s', () => {
    const t0 = 1e12;
    let st = C.loadAvg(null, false, t0);
    for (let i = 0; i < 400; i++) st = C.loadAvg(st, i % 2 === 0, st.t + 500);
    assert.ok(st.level === 2 || st.level === 3, 'level ' + st.level);
    const st2 = C.loadAvg({ avg: 0, t: t0, level: 0 }, true, t0 + 3600 * 1000);
    assert.ok(st2.avg < 0.25, 'a long gap does not jump to flat out');
});

test('the board writes data-load from the busy share, nothing long-term kept', () => {
    const src = fs.readFileSync(path.join(STATIC, 'uplift.js'), 'utf8');
    assert.match(src, /const snapTxt = recordThroughputSample\(s\);\n\s*if \(!liveFeedOpen\(\)\) loadLive = false;\n\s*updateLoadLevel\(s\);\n\s*if \(paintLiveRates\(\)\) return;/);
    assert.match(src, /loadLive = C\.liveRateNow\(g, LOAD_SPAN_MS\) > 0 \|\| C\.liveRateNow\(p, LOAD_SPAN_MS\) > 0;/);
    assert.match(src, /livefeed\.onFrame\(paintLiveRates\)/);
    assert.match(src, /de\.dataset\.load !== String\(loadState\.level\)/);
    assert.match(src, /now - loadSnap\.at < LOAD_SNAP_FRESH_MS/);
    // LOAD-3 negative pins: no stored peak, no rate-against-best maths
    assert.doesNotMatch(src, /localStorage\.setItem\([^)]*LOAD/);
    assert.doesNotMatch(src, /C\.(loadLevel|modelLoadLevel)\(/);
    assert.equal(typeof C.loadLevel, 'undefined');
    assert.equal(typeof C.modelLoadLevel, 'undefined');
});

/* THEME-CRATES (user 2026-12-16: "why are skins and themes treated
   differently? ... why should they work differently?"): Day and Enhanced
   are crates like Night. The engine keeps only 'auto' (a choice) and
   'dark' (the base paint and fallback). */
test('THEME-CRATES: Day and Enhanced ship as crates, the engine keeps only dark', () => {
    const C = require('../omlx_uplift/static/core.js');
    assert.deepEqual(C.THEMES, ['auto', 'dark']);
    assert.deepEqual(C.PICKER_SKINS, ['aperture', 'night-watch', 'enhanced']);
    const crates = fs.readdirSync(path.join(__dirname, '..', 'omlx_uplift', 'skins-example'));
    for (const n of ['aperture.yml', 'night-watch.yml', 'enhanced.yml', 'spaceflight.yml']) assert.ok(crates.includes(n), n);
    assert.ok(!crates.includes('light.yml'), 'the old Day crate is SPACEFLIGHT now');
    const css = fs.readFileSync(path.join(STATIC, 'uplift.css'), 'utf8');
    assert.doesNotMatch(css, /data-theme="(light|enhanced)"/, 'no theme block may stay in the engine');
    // a saved pick keeps working: it is the crate's base name
    const now = new Date(2026, 5, 1);
    assert.equal(C.resolveTheme({ theme: 'light' }, { now }), 'aperture');
    assert.equal(C.resolveTheme({ theme: 'enhanced' }, { now }), 'enhanced');
    assert.equal(C.resolveTheme({ theme: 'auto' }, { now, dark: false }), 'aperture');
    assert.equal(C.resolveTheme({ theme: 'spaceflight' }, { now }), 'spaceflight');
});

test('THEME-CRATES: a missing fixed-row crate paints the built-in dark', () => {
    const src = fs.readFileSync(path.join(STATIC, 'uplift.js'), 'utf8');
    assert.match(src, /C\.PICKER_SKINS\.includes\(C\.skinBase\(sel\)\) && !skinLookup\(sel\)\) sel = 'dark'/);
});
