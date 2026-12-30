/* P1A-7 parity drift test: classic GlobalSettingsRequest schema keys vs the
   Uplift dashboard's save payload (GS_MAP + integration keys).
   Fails when upstream adds/renames a settings key that Uplift does not carry.
   node --test tests/globalspec.test.cjs

   SYNC-1 (2026-10-06) gate repair. REPO-1 made this suite skip SILENTLY:
   HAS_CLASSIC demanded OMLX_SRC (never set) AND scripts/uplift-mock.py —
   the dev-gateway mock, never ported and dead since (the package owns the
   gateway now; only this test referenced GS_FLAT_MAP). Nightly reported a
   comfortable `skip:3` while real drift accumulated: integrations_dsh_model
   (#3950), gpu_keep_warm_interval, the 'decision' model type (#4315).
   Repointed: any classic checkout satisfies the gate — OMLX_SRC override,
   else the plain upstream mirror ~/git/omlx-upstream, else the old monorepo
   ../../.. — and the bare integration keys come from classic's own
   saveIntegrationSettings() body in dashboard.js, not the mock. The
   GS_FLAT_MAP shadow test died with the gateway mock it guarded. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

const { allStaticJs } = require('./static-src.cjs');
/* #4359 (0b07e88, 2026-10-09) split the web UI out of omlx/admin into
   apps/omlx-web. The settings schema stayed in omlx/admin/routes.py; the
   JS/templates moved. Resolve anchors against BOTH layouts so the gate
   never goes blind on a moving target (a silently-skipping guard is the
   REPO-1 failure mode this file exists to avoid). */
const DASH_REL = ['omlx', 'admin', 'static', 'js', 'dashboard.js'];
const DASH_REL_NEW = ['apps', 'omlx-web', 'omlx_web', 'static', 'js', 'dashboard.js'];
const MODAL_REL = ['omlx', 'admin', 'templates', 'dashboard', '_modal_model_settings.html'];
const MODAL_REL_NEW = ['apps', 'omlx-web', 'omlx_web', 'templates', 'dashboard', '_modal_model_settings.html'];
function anyRel(root, rels) {
    for (const rel of rels) if (fs.existsSync(path.join(root, ...rel))) return path.join(root, ...rel);
    return null;
}
function classicRoot() {
    const cands = [process.env.OMLX_SRC,
        path.join(os.homedir(), 'git', 'omlx-upstream'),
        path.join(__dirname, '..', '..', '..')];
    for (const c of cands) {
        if (c && fs.existsSync(path.join(c, 'omlx', 'admin', 'routes.py'))
             && anyRel(c, [DASH_REL, DASH_REL_NEW]))
            return c;
    }
    return null;
}
const ROOT = classicRoot();
const HAS_CLASSIC = ROOT !== null;
const routes = HAS_CLASSIC ? fs.readFileSync(path.join(ROOT, 'omlx/admin/routes.py'), 'utf8') : '';
const dashJs = HAS_CLASSIC ? fs.readFileSync(anyRel(ROOT, [DASH_REL, DASH_REL_NEW]), 'utf8') : '';
// PH2-1 stage 0: read the whole static JS surface, not uplift.js by name —
// the split into per-section files must not blind this drift test.
const uplift = allStaticJs();
const modelspec = fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', 'modelspec.js'), 'utf8');

/* ---- schema keys from a pydantic request class ---- */
function schemaKeys(cls) {
    const m = routes.match(new RegExp('^class ' + cls + '\\(BaseModel\\):([\\s\\S]*?)\\n(?=class |def |@)', 'm'));
    assert.ok(m, cls + ' class found in routes.py');
    const keys = [];
    for (const line of m[1].split('\n')) {
        const f = line.match(/^\s{4}([a-z_0-9]+)\s*:\s*\S/);
        if (f) keys.push(f[1]);
    }
    return keys;
}

/* ---- classic bare integration keys, from its own save payload ---- */
/* saveIntegrationSettings() posts integrations_* prefixed keys plus the
   markitdown and web_search families BARE (real oMLX drops unknown fields
   with a silent success:true). Derive BOTH lists from that own body so a
   new upstream integration row cannot hide: every 'integrations_X' arg is
   prefixed, every other flat key is bare. */
function classicIntegrationKeys() {
    const m = dashJs.match(/async saveIntegrationSettings\(\)[\s\S]*?body: JSON\.stringify\(\{([\s\S]*?)\}\)/);
    assert.ok(m, 'saveIntegrationSettings() body found in classic dashboard.js');
    const prefixed = [], bare = [];
    for (const k of [...m[1].matchAll(/([a-z_0-9]+)\s*:/g)].map(x => x[1])) {
        (k.startsWith('integrations_') ? prefixed : bare).push(k);
    }
    return { prefixed: prefixed.map(k => k.slice('integrations_'.length)), bare };
}

/* ---- uplift save payload keys ---- */
/* TST-1: GS_MAP / GS_PAYLOAD_SKIP / INTEG_PREFIXED ship in the UMD module
   uplift_gspec.js — require() the contract instead of brace-walking and
   eval()ing source text. */
const GSPEC = require(path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gspec.js'));

test('GS_MAP + integration keys cover the full GlobalSettingsRequest schema', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const gsMap = GSPEC.GS_MAP;
    const skip = GSPEC.GS_PAYLOAD_SKIP;
    const integ = classicIntegrationKeys();
    // cross-check: Uplift's prefixed set must match classic's exactly —
    // an upstream integration row added to the save body lands here too.
    assert.deepStrictEqual([...GSPEC.INTEG_PREFIXED].sort(), [...integ.prefixed].sort(),
        'INTEG_PREFIXED diverged from classic saveIntegrationSettings() prefixed keys');
    const carried = new Set([...Object.keys(gsMap),
        ...integ.prefixed.map(k => 'integrations_' + k), ...integ.bare]);
    const missing = schemaKeys('GlobalSettingsRequest').filter(k => !carried.has(k) && !skip.has(k));
    // Deliberate exclusions, mirroring classic saveGlobalSettings():
    // model_dir is deprecated (model_dirs supersedes it) and
    // gdn_ssd_split_enabled is legacy — upstream 400s when it arrives
    // together with gdn_snapshot_storage, which is always sent.
    // restart_desktop (SYNC-1, upstream f27ba3d) is a REQUEST-SCOPED
    // action flag: never persisted, never round-tripped — classic's
    // saveClaudeCodeSettings() omits it and the server only reads it on
    // the claude_code_desktop_enabled edge / the dedicated
    // /admin/api/claude-desktop/* endpoints (default False = never
    // restart the app unattended).
    // decode_fairness (SYNC-1 run 22, upstream 09ad2e9 #5164) is the OLD
    // on/off form of concurrent_priority: the server derives it from
    // concurrent_priority and classic dropped it from its save payload —
    // uplift mirrors classic and sends the modern key only.
    const LEGACY = new Set(['model_dir', 'gdn_ssd_split_enabled', 'restart_desktop',
                            'decode_fairness']);
    assert.deepStrictEqual(missing.filter(k => !LEGACY.has(k)), [],
        `schema keys missing from Uplift save payload: ${missing.join(', ')}`);
});

test('payload skip list stays minimal', () => {
    const skip = GSPEC.GS_PAYLOAD_SKIP;
    // ui_dashboard_layout: classic's saved block layout — Uplift must not
    // round-trip it (omitting = "keep" server-side). Everything else in
    // the GlobalSettingsRequest schema must stay MAPPED and reachable.
    // hf_token (SYNC-1 run 50, upstream #5974): a secret the GET never
    // returns; an empty value in a full save would clear the stored token.
    assert.deepStrictEqual([...skip].sort(),
        ['api_key', 'base_path', 'hf_token', 'ui_custom_theme', 'ui_dashboard_layout']);
});

// P1A-8: model-settings editor parity. Every ModelSettingsRequest field must
// be reachable in the Uplift editor (modelspec.js / uplift.js) unless it is a
// deliberate exclusion with its classic counterpart recorded here.
test('ModelSettingsRequest fields stay reachable in the Uplift editor', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const fields = schemaKeys('ModelSettingsRequest');
    const ms = uplift + modelspec;
    // is_pinned is toggled from the model row (is_pinned via PUT settings,
    // classic parity), not the editor modal. Upstream split the legacy
    // mtp_num_draft_tokens into mtp_adaptive_max_depth + mtp_fixed_depth
    // (jundot merge 2026-09); both carry editor widgets now.
    const allow = new Set(['is_pinned']);
    const missing = fields.filter(f => !allow.has(f) && !ms.includes(f));
    assert.deepStrictEqual(missing, [],
        `model-settings fields missing from Uplift editor: ${missing.join(', ')}`);
});

// SYNC-1: the classic model_type_override enum must stay mirrored in
// modelspec MODEL_TYPE_OPTIONS (upstream adds a value per new model family;
// #4315 'decision' was the one that taught this test to exist).
test('MODEL_TYPE_OPTIONS mirrors the classic model-type <option> list', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const tpl = fs.readFileSync(anyRel(ROOT, [MODAL_REL, MODAL_REL_NEW]), 'utf8');
    const classic = [...tpl.matchAll(/<option value="([a-z_]+)">\{\{ t\('modal\.model_settings\.model_type/g)]
        .map(x => x[1]);
    assert.ok(classic.length >= 5, 'classic option list parsed');
    const S = require(path.join(__dirname, '..', 'omlx_uplift', 'static', 'modelspec.js'));
    const missing = classic.filter(v => !S.MODEL_TYPE_OPTIONS.includes(v));
    assert.deepStrictEqual(missing, [],
        `classic model types missing from MODEL_TYPE_OPTIONS: ${missing.join(', ')}`);
});

/* ---- fields OUR OWN curated patches add to GlobalSettingsRequest ---- */
/* The schema gate above parses the VANILLA checkout, so it cannot see a field a
   vendored patch introduces. That hole is how the macOS speech engine shipped a
   whole Settings > Integrations card (omlx-tts-macos-say, PR #5076) that no gate
   ever asked Uplift to carry. git puts the enclosing class in the @@ header, so
   added `    key: type = None` lines under `class GlobalSettingsRequest` are the
   patch's accepted request fields. The seed that taught this guard is gone
   (#5076 merged upstream as 2bb2332d, the patch retired in SYNC-1 run 35), so
   the anti-vacuity control reads a FIXTURE diff instead of the live catalog:
   the parser can never go blind just because no catalog patch adds a GS field
   at the moment. */
function patchAddedGSFields(dir) {
    const found = new Map();
    if (!fs.existsSync(dir)) return found;
    for (const name of fs.readdirSync(dir).filter(n => n.endsWith('.diff'))) {
        let inCls = false;
        for (const line of fs.readFileSync(path.join(dir, name), 'utf8').split('\n')) {
            if (/^\+\+\+ b\//.test(line)) { inCls = false; continue; }
            const h = line.match(/^@@[^\n]*@@\s*(.*)$/);
            if (h) { inCls = /^\s*class GlobalSettingsRequest\b/.test(h[1]); continue; }
            if (!inCls || line[0] !== '+' || line[1] === '+') continue;
            const f = line.match(/^\+\s{4}([a-z_0-9]+)\s*:/);
            if (f) found.set(f[1], name);
        }
    }
    return found;
}

test('curated patches cannot add a global-settings field Uplift does not carry', () => {
    // Anti-vacuity: the parser must still find the fields of a known-shaped
    // fixture. If this fails, FIX THE PARSER — a blind guard is what let the
    // card ship once already.
    const probe = patchAddedGSFields(path.join(__dirname, 'fixtures', 'gs-patch'));
    assert.ok(probe.has('fixture_added_flag') && probe.has('fixture_added_text'),
        'patch parser went blind: fixture fields not found in tests/fixtures/gs-patch');
    const added = patchAddedGSFields(
        path.join(__dirname, '..', 'curated_patches', 'default'));
    const gsys = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    for (const [key, from] of added) {
        assert.ok(Object.prototype.hasOwnProperty.call(GSPEC.GS_MAP, key),
            `${key} (added by ${from}) is missing from GS_MAP`);
        assert.ok(!GSPEC.INTEG_PREFIXED.has(key),
            `${key} saves bare in the patch's handler; INTEG_PREFIXED would send integrations_${key}`);
        assert.ok(new RegExp("flat:\\s*'" + key + "'").test(gsys),
            `${key} is mapped but has no row — not reachable in the editor`);
    }
});

/* ---- SYNC-1 run 35: native macOS Speech card + Splash concurrent limit ---- */
/* #5076 merged upstream (2bb2332d) as ONE toggle with no availability flag and
   no language settings; #5582 (f062a272) added the Splash concurrent-request
   limit. Pin the mirror on both sides: classic's keys exist, uplift's
   GS_LABELS.say literals equal classic's EN values (the copy-drift class that
   sync-label-drift.py sweeps), and the classic keys the helper row reads are
   real. */
test('run 35: say card literals and splash max_concurrent keys match classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    assert.ok(catPath, 'classic i18n en.json located');
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    const K = 'settings.integrations.macos_say.';
    for (const k of ['section_label', 'enabled', 'enabled_hint'])
        assert.ok(typeof cat[K + k] === 'string' && cat[K + k].length, K + k + ' missing');
    const S = 'settings.integrations.splash.';
    for (const k of ['max_concurrent', 'max_concurrent_hint', 'auto'])
        assert.ok(typeof cat[S + k] === 'string' && cat[S + k].length, S + k + ' missing');
    // The PR draft's language keys never reached the merged catalog.
    for (const k of ['autodetect', 'language'])
        assert.ok(!(K + k in cat), `classic catalog carries ${K}${k} again - the say mirror needs a look`);
    // uplift's GS_LABELS.say literals are byte-equal to classic's EN values.
    const gsys = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    const m = gsys.match(/say: \{ enabled: '([^']*)',\s*enabled_hint: '([^']*)' \}/);
    assert.ok(m, 'GS_LABELS.say block shape (enabled + enabled_hint only)');
    assert.strictEqual(m[1], cat[K + 'enabled'], 'say.enabled drifted from classic');
    assert.strictEqual(m[2], cat[K + 'enabled_hint'], 'say.enabled_hint drifted from classic');
});

/* ---- SYNC-1 run 54: splash sparse KV memory (upstream b38cc186 #6100) ---- */
/* Classic's integrations panel gained a sparse_kv_memory row pair. The helper
   row reads the keys through the mounted catalog, so pin that classic's keys
   exist and that uplift's EN fallback literals are byte-equal to classic's EN
   values (the copy-drift class sync-label-drift.py sweeps). */
test('run 54: splash sparse_kv literals match classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    assert.ok(catPath, 'classic i18n en.json located');
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    const S = 'settings.integrations.splash.';
    for (const k of ['sparse_kv_memory', 'sparse_kv_memory_hint'])
        assert.ok(typeof cat[S + k] === 'string' && cat[S + k].length, S + k + ' missing');
    const helper = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_helper.js'), 'utf8');
    const m = helper.match(
        /C\.tf\('settings\.integrations\.splash\.sparse_kv_memory', '([^']*)'\)/);
    assert.ok(m, "helper row reads C.tf('settings.integrations.splash.sparse_kv_memory')");
    assert.strictEqual(m[1], cat[S + 'sparse_kv_memory'],
        'sparse_kv_memory fallback drifted from classic');
    const h = helper.match(
        /C\.tf\('settings\.integrations\.splash\.sparse_kv_memory_hint', '((?:[^'\\]|\\.)*)'\)/);
    assert.ok(h, "helper row reads C.tf('settings.integrations.splash.sparse_kv_memory_hint')");
    // JS single-quote unescape: \' and \\ only (the literal has no other escapes)
    assert.strictEqual(h[1].replace(/\\(['\\])/g, '$1'), cat[S + 'sparse_kv_memory_hint'],
        'sparse_kv_memory_hint fallback drifted from classic');
});

/* ---- SYNC-1 run 55: single_model_mode + splash strict thinking (upstream
   2684c252 #6253, cedeedcf #6183) ----
   single_model_mode is a GS model-section bool: the save payload reaches it
   through GS_MAP (the coverage test above goes red without it); its
   GS_LABELS literals cannot ride classic's keys (built at script load), so
   pin them byte-equal to classic's EN values. splash_strict_thinking is an
   integrations-panel bool riding classic's keys through the mounted catalog
   - same two pins as the run 54 pair. */
test('run 55: single_model_mode GS_LABELS literals match classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    assert.ok(catPath, 'classic i18n en.json located');
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    for (const k of ['settings.resource.single_model_mode',
                     'settings.resource.single_model_mode_description',
                     'settings.integrations.splash.strict_thinking',
                     'settings.integrations.splash.strict_thinking_hint'])
        assert.ok(typeof cat[k] === 'string' && cat[k].length, k + ' missing');
    const gsys = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    const lab = gsys.match(/single_model: '([^']*)'/);
    assert.ok(lab, 'GS_LABELS carries model.single_model');
    assert.strictEqual(lab[1], cat['settings.resource.single_model_mode'],
        'single_model label drifted from classic');
    const dsc = gsys.match(/single_model_desc: '([^']*)'/);
    assert.ok(dsc, 'GS_LABELS carries model.single_model_desc');
    assert.strictEqual(dsc[1], cat['settings.resource.single_model_mode_description'],
        'single_model_desc drifted from classic');
});
test('run 55: splash strict_thinking fallbacks match classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    const S = 'settings.integrations.splash.';
    const helper = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_helper.js'), 'utf8');
    const m = helper.match(
        /C\.tf\('settings\.integrations\.splash\.strict_thinking', '([^']*)'\)/);
    assert.ok(m, "helper row reads C.tf('settings.integrations.splash.strict_thinking')");
    assert.strictEqual(m[1], cat[S + 'strict_thinking'],
        'strict_thinking fallback drifted from classic');
    const h = helper.match(
        /C\.tf\('settings\.integrations\.splash\.strict_thinking_hint', '((?:[^'\\]|\\.)*)'\)/);
    assert.ok(h, "helper row reads C.tf('settings.integrations.splash.strict_thinking_hint')");
    assert.strictEqual(h[1].replace(/\\(['\\])/g, '$1'), cat[S + 'strict_thinking_hint'],
        'strict_thinking_hint fallback drifted from classic');
});

/* ---- SYNC-1 run 76: splash exact cached states (upstream 9084e6d2 #6911)
   Classic's Splash card gained the switch after strict thinking; the helper
   row rides classic's keys through the mounted catalog, same pin shape as
   the run 55 pair. */
test('run 76: splash exact_cached_states fallbacks match classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    const S = 'settings.integrations.splash.';
    const helper = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_helper.js'), 'utf8');
    const m = helper.match(
        /C\.tf\('settings\.integrations\.splash\.exact_cached_states', '([^']*)'\)/);
    assert.ok(m, "helper row reads C.tf('settings.integrations.splash.exact_cached_states')");
    assert.strictEqual(m[1], cat[S + 'exact_cached_states'],
        'exact_cached_states fallback drifted from classic');
    const h = helper.match(
        /C\.tf\('settings\.integrations\.splash\.exact_cached_states_hint', '((?:[^'\\]|\\.)*)'\)/);
    assert.ok(h, "helper row reads C.tf('settings.integrations.splash.exact_cached_states_hint')");
    assert.strictEqual(h[1].replace(/\\(['\\])/g, '$1'), cat[S + 'exact_cached_states_hint'],
        'exact_cached_states_hint fallback drifted from classic');
});

/* ---- SYNC-1 run 52: TLS section mirror (upstream ec8ba8e1 #5835) ---- */
/* Classic added a settings-tls card whose four fields ride the FLAT request
   keys tls_* into a nested `tls` GET section. GS_LABELS cannot read the
   mounted catalog (it is built at script load), so the EN literals must stay
   byte-equal to classic's EN values — the same copy-drift class the say pin
   above guards, and the reason uplift.gs.tls.* locale copies exist. */
test('run 52: TLS literals and GS_MAP entries match classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    assert.ok(catPath, 'classic i18n en.json located');
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    const K = 'settings.tls.';
    const KEYS = ['section_label', 'enabled', 'enabled_hint', 'port', 'port_hint',
        'cert_file', 'cert_file_hint', 'cert_file_placeholder',
        'key_file', 'key_file_hint', 'key_file_placeholder', 'san_hint'];
    for (const k of KEYS)
        assert.ok(typeof cat[K + k] === 'string' && cat[K + k].length, K + k + ' missing');
    // GS_LABELS.tls literals are byte-equal to classic's EN values.
    const gsys = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    const blk = gsys.match(/\n    tls: \{([\s\S]*?)\},\n/);
    assert.ok(blk, 'GS_LABELS.tls block present');
    const lits = {};
    for (const m of blk[1].matchAll(/(\w+): '((?:[^'\\]|\\.)*)'/g)) lits[m[1]] = m[2];
    for (const k of ['enabled', 'enabled_hint', 'port', 'port_hint', 'cert_file',
                     'cert_file_hint', 'cert_file_placeholder', 'key_file',
                     'key_file_hint', 'key_file_placeholder', 'san_hint'])
        assert.strictEqual(lits[k], cat[K + k], `GS_LABELS.tls.${k} drifted from classic EN`);
    // The four flat request keys map onto the nested tls GET section and are
    // restart fields (the HTTPS listener binds at launch).
    for (const [flat, field] of [['tls_enabled', 'enabled'], ['tls_port', 'port'],
                                 ['tls_cert_file', 'cert_file'], ['tls_key_file', 'key_file']]) {
        assert.deepStrictEqual(GSPEC.GS_MAP[flat], ['tls', field], flat + ' GS_MAP entry');
        assert.ok(!GSPEC.GS_PAYLOAD_SKIP.has(flat), flat + ' must stay reachable in the save');
        assert.ok(new RegExp("'" + flat + "'").test(
            gsys.match(/const GS_RESTART_FIELDS = new Set\(\[([\s\S]*?)\]\);/)[1]),
            flat + ' missing from GS_RESTART_FIELDS');
    }
    // classic's GET reports the section verbatim (paths, not secrets).
    assert.ok(/"tls": \{\s*"enabled"/.test(routes), 'GS GET tls section shape moved');
});

// SYNC-1 run 57 (upstream f5112419 #6301): "Save logs to disk" mirror.
// The flat request key maps onto the nested logging GET section, must ride
// the full-flat save, and is restart-required (file logging is configured
// at boot). Labels ride classic's own catalog keys - pin the fallback
// literals byte-equal to classic EN so a reword is caught by this gate.
test('run 57: save_logs_to_disk mirror matches classic shape', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    assert.deepStrictEqual(GSPEC.GS_MAP['save_logs_to_disk'], ['logging', 'save_to_disk'],
        'save_logs_to_disk GS_MAP entry');
    assert.ok(!GSPEC.GS_PAYLOAD_SKIP.has('save_logs_to_disk'),
        'save_logs_to_disk must stay reachable in the full-flat save');
    const gsys = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    assert.ok(/'save_logs_to_disk'/.test(
        gsys.match(/const GS_RESTART_FIELDS = new Set\(\[([\s\S]*?)\]\);/)[1]),
        'save_logs_to_disk missing from GS_RESTART_FIELDS');
    // The spec row reads the nested GET section and sends the flat key.
    const row = gsys.match(/C\.tf\('settings\.server\.save_logs', '([^']*)'\)[\s\S]{0,400}?k: 'tog', sec: 'logging', field: 'save_to_disk', flat: 'save_logs_to_disk'/);
    assert.ok(row, 'GS_SPEC save_logs row shape moved');
    const hintLit = gsys.match(/C\.tf\('settings\.server\.save_logs_hint', '([^']*)'\)/);
    assert.ok(hintLit, 'save_logs hint literal present');
    const i18nRels = [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ];
    let catPath = null;
    for (const rel of i18nRels)
        if (fs.existsSync(path.join(ROOT, ...rel))) { catPath = path.join(ROOT, ...rel); break; }
    assert.ok(catPath, 'classic i18n en.json located');
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    assert.strictEqual(row[1], cat['settings.server.save_logs'],
        'save_logs fallback drifted from classic EN');
    assert.strictEqual(hintLit[1], cat['settings.server.save_logs_hint'],
        'save_logs_hint fallback drifted from classic EN');
    // The Logs-tab notice rides classic's logs.not_saved key; pin the
    // uplift_usage.js literal byte-equal too.
    const usage = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_usage.js'), 'utf8');
    const noticeLit = usage.match(/const en = '([^']*)';\s*\n\s*box\.textContent = C\.tf\('logs\.not_saved', en\)/);
    assert.ok(noticeLit, 'logs notice literal + C.tf pair present');
    assert.strictEqual(noticeLit[1], cat['logs.not_saved'],
        'logs.not_saved fallback drifted from classic EN');
    // classic GET reports the section verbatim; classic request carries the
    // flat key as Optional[bool] (None = keep stored value).
    assert.ok(/"logging": \{\s*"save_to_disk"/.test(routes), 'GS GET logging section shape moved');
    assert.ok(/save_logs_to_disk: bool \| None = None/.test(routes),
        'GlobalSettingsRequest save_logs_to_disk shape moved');
});

// SYNC-1 run 90 (upstream ee62120f4 #7305): the lossless SSD-cache
// compression switch. Flat request key -> nested cache GET section, rides the
// full-flat save, and joins the cache-changed unload set (the server flags
// cache_changed on it). Labels ride classic's own catalog keys.
test('run 90: cache_compression mirror matches classic shape', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    assert.deepStrictEqual(GSPEC.GS_MAP['cache_compression'], ['cache', 'cache_compression'],
        'cache_compression GS_MAP entry');
    assert.ok(!GSPEC.GS_PAYLOAD_SKIP.has('cache_compression'),
        'cache_compression must stay reachable in the full-flat save');
    assert.ok(GSPEC.GS_MODEL_UNLOAD_FLATS.has('cache_compression'),
        'cache_compression missing from GS_MODEL_UNLOAD_FLATS');
    const gsys = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    const row = gsys.match(/C\.tf\('settings\.cache\.compression', '((?:[^'\\]|\\.)*)'\)[\s\S]{0,600}?k: 'tog', sec: 'cache', field: 'cache_compression', flat: 'cache_compression'/);
    assert.ok(row, 'GS_SPEC cache_compression row shape moved');
    const hintLit = gsys.match(/C\.tf\('settings\.cache\.compression_hint', '((?:[^'\\]|\\.)*)'\)/);
    assert.ok(hintLit, 'cache_compression hint literal present');
    // Classic template order: Cache Enabled, then compression, then Hot Cache
    // Only. Pin the relative position so a re-order is caught.
    const atComp = gsys.indexOf("flat: 'cache_compression'}");
    const atEnabled = gsys.indexOf("flat: 'cache_enabled'}");
    const atHotOnly = gsys.indexOf("flat: 'hot_cache_only'}");
    assert.ok(atEnabled < atComp && atComp < atHotOnly,
        'cache_compression row must sit between Cache Enabled and Hot Cache Only');
    const cat = JSON.parse(fs.readFileSync(
        path.join(ROOT, 'apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'), 'utf8'));
    assert.strictEqual(row[1].replace(/\\(['\\])/g, '$1'), cat['settings.cache.compression'],
        'cache_compression fallback drifted from classic EN');
    assert.strictEqual(hintLit[1].replace(/\\(['\\])/g, '$1'), cat['settings.cache.compression_hint'],
        'cache_compression_hint fallback drifted from classic EN');
    assert.ok(/"cache_compression": global_settings\.cache\.cache_compression/.test(routes),
        'GS GET cache section shape moved');
    assert.ok(/cache_compression: bool \| None = None/.test(routes),
        'GlobalSettingsRequest cache_compression shape moved');
});

/* ---- SYNC-1 run 58: oQh trellis badge on downloader rows (upstream 3196ce3f #6396) ---- */
/* Classic added model.oqh_trellis to the HF recommended/search row DTOs and
   renders models.browse.oqh_trellis_badge on those rows. Uplift re-implements
   the rows (uplift_downloader.js renderDlPage), so pin the mirror: the DTO
   flag, the classic key, the EN fallback byte-equal to classic's en.json, and
   that classic's own gate still names the same flag (a rename must move both
   sides in one commit). */
test('run 58: oqh_trellis badge mirror matches classic', { skip: !HAS_CLASSIC && 'no classic checkout (set OMLX_SRC or create ~/git/omlx-upstream)' }, () => {
    const catPath = anyRel(ROOT, [
        ['apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json'],
        ['omlx', 'admin', 'i18n', 'en.json'],
    ]);
    assert.ok(catPath, 'classic i18n en.json located');
    const cat = JSON.parse(fs.readFileSync(catPath, 'utf8'));
    const K = 'models.browse.oqh_trellis_badge';
    assert.ok(typeof cat[K] === 'string' && cat[K].length, K + ' missing in classic EN');
    const dl = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_downloader.js'), 'utf8');
    const lit = dl.match(/C\.tf\('models\.browse\.oqh_trellis_badge',\s*'([^']*)'\)/);
    assert.ok(lit, "downloader row reads C.tf('models.browse.oqh_trellis_badge')");
    assert.strictEqual(lit[1], cat[K], 'oqh_trellis_badge fallback drifted from classic EN');
    assert.match(dl, /if \(m\.oqh_trellis\)/, 'row badge gates on the DTO flag');
    const tplPath = anyRel(ROOT, [
        ['apps', 'omlx-web', 'omlx_web', 'templates', 'dashboard', '_models.html'],
        ['omlx', 'admin', 'templates', 'dashboard', '_models.html'],
    ]);
    const tpl = fs.readFileSync(tplPath, 'utf8');
    assert.ok(/x-show="model\.oqh_trellis"/.test(tpl),
        "classic no longer gates the row badge on model.oqh_trellis - re-check the mirror");
    // the flag is server-produced on BOTH row feeds uplift consumes
    const hfd = fs.readFileSync(path.join(ROOT, 'omlx/admin/hf_downloader.py'), 'utf8');
    assert.strictEqual((hfd.match(/"oqh_trellis": _is_oqh_trellis\(/g) || []).length, 2,
        'oqh_trellis left one of the two classic row builders');
});

// P1A-7 interop: Uplift-style global-settings round-trip against the REAL
// oMLX must leave settings.json untouched. Skips (exit 2) when no local
// oMLX answers, so CI without a running server stays green.
test('global-settings round-trip is a no-op on the real server', { timeout: 30000 }, (t) => {
    const { spawnSync } = require('child_process');
    // Prefer this repo's adapter: it knows the dev-only settings fallback.
    // The upstream copy is only a compatibility fallback for older checkouts.
    const script = [require('path').join(__dirname, '..', 'tests', 'ui', 'p1a7_interop.py'),
                    ROOT && require('path').join(ROOT, 'tests', 'ui', 'p1a7_interop.py'),
                    require('path').join(__dirname, '..', '..', '..', 'tests', 'ui', 'p1a7_interop.py')].find(fs.existsSync);
    assert.ok(script, 'p1a7_interop.py fixture must exist in the checkout or repo');
    const r = spawnSync('python3', [script], { encoding: 'utf8', timeout: 25000 });
    const out = (r.stdout || '') + (r.stderr || '');
    if (r.status === 2) { t.skip(out.trim()); return; }
    assert.strictEqual(r.status, 0, 'interop round-trip failed:\n' + out);
});
