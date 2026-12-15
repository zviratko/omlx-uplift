/* Model settings editor split: one core file plus part files.
   Pins the load contract so a new part cannot be added in one place only:
   - the browser loader (uplift_modelmgr.js EDITOR_PARTS) loads every part,
     in the test helper's order, and loads the core AFTER them;
   - each part registers its factory on UpliftEditorParts under the key the
     core asks for, in the browser AND through require();
   - none of the editor files loads synchronously from index.html. */
'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { STATIC_DIR, EDITOR_FILES } = require('./static-src.cjs');

const read = (f) => fs.readFileSync(path.join(STATIC_DIR, f), 'utf8');
const PARTS = EDITOR_FILES.slice(0, -1);

test('the core is the last editor file and every part is on disk', () => {
    assert.strictEqual(EDITOR_FILES[EDITOR_FILES.length - 1], 'uplift_mmeditor.js');
    for (const f of PARTS) {
        assert.match(f, /^uplift_mmeditor_[a-z]+\.js$/);
        assert.ok(fs.existsSync(path.join(STATIC_DIR, f)), f + ' exists');
    }
    const onDisk = fs.readdirSync(STATIC_DIR).filter(f => /^uplift_mmeditor_.*\.js$/.test(f)).sort();
    assert.deepStrictEqual(onDisk, PARTS.slice().sort(),
        'every uplift_mmeditor_*.js file is listed in EDITOR_FILES');
});

test('uplift_modelmgr.js loads the same parts, then the core', () => {
    const src = read('uplift_modelmgr.js');
    const m = src.match(/const EDITOR_PARTS = \[([^\]]*)\];/);
    assert.ok(m, 'EDITOR_PARTS list exists');
    const listed = [...m[1].matchAll(/'\.\/([\w.]+)'/g)].map(x => x[1]);
    assert.deepStrictEqual(listed, PARTS);
    assert.match(src, /Promise\.all\(EDITOR_PARTS\.map\(f => D\.loadScript\(f\)\)\)\s*\n\s*\.then\(\(\) => \(E\(\) \? null : D\.loadScript\('\.\/uplift_mmeditor\.js'\)\)\)/,
        'the core loads only after every part has loaded');
});

test('no editor file loads synchronously from index.html', () => {
    const html = read('index.html');
    for (const f of EDITOR_FILES) assert.ok(!html.includes(`src="./${f}`), f);
});

test('each part registers under the key the core asks for', () => {
    const core = read('uplift_mmeditor.js');
    for (const f of PARTS) {
        const key = f.match(/^uplift_mmeditor_([a-z]+)\.js$/)[1];
        assert.ok(read(f).includes(`(root.UpliftEditorParts = root.UpliftEditorParts || {}).${key} = factory;`),
            f + ' registers UpliftEditorParts.' + key);
        assert.ok(core.includes(`PARTS.${key}(CORE)`), 'core calls PARTS.' + key);
        assert.ok(core.includes(`${key}: require('./${f}')`), 'core requires ' + f + ' under node');
    }
});

test('parts never name a core binding directly (they run outside its scope)', () => {
    // A part runs in its own closure: a bare reference to a core `let` or
    // function is a ReferenceError at the moment that branch runs (e.g.
    // `[...seFormModel.x]` broke EDIT for models with reasoning-effort
    // options). Parts must go through CORE.x or declare their own binding.
    const strip = s => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
        .replace(/'(?:[^'\\\n]|\\.)*'/g, "''").replace(/`(?:[^`\\]|\\.)*`/g, '``')
        .replace(/\.\.\./g, ' ');                     // spread is not a member access
    const core = strip(read('uplift_mmeditor.js'));
    const coreNames = new Set();
    for (const m of core.matchAll(/^(?:let|const|var|function)\s+([A-Za-z_$][\w$]*)/gm)) coreNames.add(m[1]);
    assert.ok(coreNames.has('seFormModel') && coreNames.size > 20, 'core bindings found');
    const leaks = [];
    for (const f of PARTS) {
        const src = strip(read(f));
        const own = new Set();
        for (const m of src.matchAll(/\b(?:let|const|var|function)\s+([A-Za-z_$][\w$]*)/g)) own.add(m[1]);
        for (const m of src.matchAll(/function\s*[\w$]*\s*\(([^)]*)\)|\(([^()]*)\)\s*=>|([A-Za-z_$][\w$]*)\s*=>/g))
            for (const g of m.slice(1)) if (g) for (const p of g.match(/[A-Za-z_$][\w$]*/g) || []) own.add(p);
        for (const n of coreNames) {
            if (own.has(n)) continue;
            const re = new RegExp('(?<![.\\w$])' + n.replace(/\$/g, '\\$') + '\\b(?!\\s*:)');
            if (re.test(src)) leaks.push(f + ': ' + n);
        }
    }
    assert.deepStrictEqual(leaks, [], 'bare core names in part files');
});
