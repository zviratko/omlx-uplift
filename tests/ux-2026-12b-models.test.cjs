/* UX 2026-12b (model list + editor): source-shape pins for the quiet row
delete buttons, EDIT as the only primary row action, and the folded profile
and template management in the model editor. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const rd = f => fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', f), 'utf8');
const CSS = rd('uplift.css'), MT = rd('uplift_mmtable.js'), PF = rd('uplift_mmeditor_profiles.js');

test('row delete buttons are quiet until hovered or focused', () => {
    assert.match(CSS, /\.admin-table \.act\.danger \{ color: var\(--dim\); border-color: var\(--edge\); \}/);
    assert.match(CSS, /\.admin-table \.act\.danger:hover, \.admin-table \.act\.danger:focus-visible \{\s*background: var\(--red\);/);
});

test('EDIT is the only primary row action; HIDE/SHOW stay plain', () => {
    assert.match(MT, /if \(kind === 'edit'\) b\.classList\.add\('edit'\);/);
    // the class rides an explicit kind, never the translated label
    assert.equal((MT.match(/true, 'edit'\)/g) || []).length, 1);
    assert.doesNotMatch(MT, /label === '|label\.indexOf\(/);
});

test('profile and template management folds behind one remembered line', () => {
    assert.match(PF, /fold\.type = 'button'; fold\.className = 'se-profs-toggle';/);
    assert.match(PF, /const OPEN_KEY = 'uplift\.se\.manage_open';/);
    assert.match(PF, /host\.classList\.toggle\('collapsed', !open\);/);
    assert.match(PF, /fold\.setAttribute\('aria-expanded', String\(open\)\);/);
    // the count line repaints once the template list has loaded
    assert.match(PF, /MM_DATA\.templates = tpls;\s*paintFold\(\);/);
    assert.match(CSS, /\.se-profs\.collapsed > :not\(\.se-profs-toggle\) \{ display: none; \}/);
});

test('management row texts go through the catalog', () => {
    assert.match(PF, /: C\.tf\('modal\.model_settings\.profiles\.delete', 'Delete'\);/);
    assert.match(PF, /saveAs\.placeholder = C\.tf\('uplift\.se\.save_current_as', 'save current as…'\);/);
});
