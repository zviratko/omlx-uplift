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

/* LOAD-1: html[data-load] levels for skins */
test('loadLevel: idle is 0, levels follow the share of the peak', () => {
    const now = 1e12;
    assert.equal(C.loadLevel(0, 0, null, now).level, 0);
    const peak = { gen: 100, prefill: 1000, t: now };
    assert.equal(C.loadLevel(10, 0, peak, now).level, 1);
    assert.equal(C.loadLevel(30, 0, peak, now).level, 2);
    assert.equal(C.loadLevel(60, 0, peak, now).level, 3);
    assert.equal(C.loadLevel(90, 0, peak, now).level, 4);
    // prefill counts too: the stronger of the two wins
    assert.equal(C.loadLevel(10, 900, peak, now).level, 4);
});

test('loadLevel: the peak rises with what is seen, floors guard a first tiny request', () => {
    const now = 1e12;
    const r = C.loadLevel(4, 0, null, now);
    assert.equal(r.peak.gen, C.LOAD_PEAK_FLOOR.gen);
    assert.equal(r.level, 1, '4 tok/s against the 20 tok/s floor is not flat out');
    const r2 = C.loadLevel(150, 0, { gen: 100, prefill: 300, t: now }, now);
    assert.equal(r2.peak.gen, 150);
    assert.equal(r2.level, 4);
});

test('loadLevel: the peak halves in 24 h', () => {
    const t0 = 1e12, day = 24 * 3600 * 1000;
    const r = C.loadLevel(1, 0, { gen: 200, prefill: 300, t: t0 }, t0 + day);
    assert.ok(Math.abs(r.peak.gen - 100) < 1e-9);
});

test('the board writes data-load from the live columns, snapshot as fallback', () => {
    const src = fs.readFileSync(path.join(STATIC, 'uplift.js'), 'utf8');
    assert.match(src, /setLoadLevel\(rateNow\(g, gb\), rateNow\(p, pb\)\)/);
    assert.match(src, /if \(paintLiveRates\(\)\) return;\n\s*\$\('v-avg5m'\)\.textContent = snapTxt;\n\s*updateLoadLevel\(s\);/);
    assert.match(src, /livefeed\.onFrame\(paintLiveRates\)/);
    assert.match(src, /de\.dataset\.load !== String\(level\)/);
    // LOAD-2: the per-model level rides every snapshot, live stream or not
    assert.match(src, /const snapTxt = recordThroughputSample\(s\);\n\s*updateModelLoad\(s\);\n\s*if \(paintLiveRates\(\)\) return;/);
    assert.match(src, /now - modelLoad\.at < MODEL_LOAD_FRESH_MS/);
});

/* LOAD-2: per-model peaks - a big model is not measured against a small one */
const rows = (id, ...tps) => ({ id, generating: tps.map(t => ({ tps: t })), prefilling: [] });
test('modelLoadLevel: a big model at its own best reads flat out after a fast small model', () => {
    const now = 1e12;
    // the board-wide bar was set by a 0.6B model at 320 tok/s
    const peaks = { small: { gen: 320, prefill: 1000, t: now } };
    assert.equal(C.loadLevel(79 + 54, 0, { gen: 320, prefill: 1000, t: now }, now).level, 2,
        'board-wide: two 35B requests read as light work');
    const r = C.modelLoadLevel([rows('big', 79, 54)], peaks, now);
    assert.equal(r.level, 4, 'first sight of the big model is its own best');
    assert.equal(r.peaks.big.gen, 133);
    assert.equal(r.peaks.small.gen, 320, 'an idle model keeps its peak');
    // the same model later at 60 % of its best
    const r2 = C.modelLoadLevel([rows('big', 80)], r.peaks, now + 1000);
    assert.equal(r2.level, 3, '80 of its own 133 tok/s');
});

test('modelLoadLevel: idle models give 0, junk rows are skipped, the map stays bounded', () => {
    const now = 1e12;
    assert.equal(C.modelLoadLevel([rows('a')], null, now).level, 0);
    assert.equal(C.modelLoadLevel(null, null, now).level, 0);
    assert.equal(C.modelLoadLevel([null, { generating: [{ tps: 5 }] }], {}, now).level, 0);
    const many = {};
    for (let i = 0; i < 50; i++) many['m' + i] = { gen: 100, prefill: 300, t: now - i };
    const r = C.modelLoadLevel([rows('x', 50)], many, now);
    assert.equal(Object.keys(r.peaks).length, 32);
    assert.ok(r.peaks.x && r.peaks.m0 && !r.peaks.m49, 'the newest stamps survive');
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
