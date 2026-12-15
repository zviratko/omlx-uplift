/* SYNC-1 run 61 (upstream 1cccd00a #6434): ANE editor + tuning mirror.
   Classic simplified the ANE surface: catalog keys for the master/causal/
   q_gate/allow-pipeline labels, a GDN lock under the causal pipeline, the
   A8 <-> ANE mutual exclusion in the UI, and automatic application of the
   tuning winner (manual Apply button gone). These are hand-built DOM and
   plain-JS mirrors no vm harness mounts, so pin the source shapes and the
   EN fallbacks byte-equal to classic's en.json (same pattern as the GS
   label pins). */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const os = require('os');
const { editorSource } = require('./static-src.cjs');

const STATIC = p => p === 'uplift_mmeditor.js' ? editorSource() : fs.readFileSync(
    path.join(__dirname, '..', 'omlx_uplift', 'static', p), 'utf8');

function classicEn() {
    const cands = [process.env.OMLX_SRC,
        path.join(os.homedir(), 'git', 'omlx-upstream')];
    for (const c of cands) {
        const f = c && path.join(c, 'apps', 'omlx-web', 'omlx_web', 'i18n', 'en.json');
        if (f && fs.existsSync(f)) return JSON.parse(fs.readFileSync(f, 'utf8'));
    }
    return null;
}

/* ---- mmeditor: rows ride classic's catalog keys ---- */

test('run61: ANE master row rides classic qwen_ane keys (k2 merged)', () => {
    const src = STATIC('uplift_mmeditor.js');
    assert.match(src,
        /label: C\.tf\('modal\.model_settings\.qwen_ane', 'ANE Acceleration'\)/,
        'master label resolves through the mounted classic catalog');
    assert.match(src,
        /C\.tf\('modal\.model_settings\.qwen_ane_hint',\s*\n\s*'Use the Apple Neural Engine to process long prompts\.'\)/);
    // the old per-backend hardcoded pair is gone (k2 shares the section now)
    assert.doesNotMatch(src, /Qwen ANE Prompt Processing|K2 ANE Prompt Processing/,
        'classic retired both literals in #6434; a reappearance is drift');
});

test('run61: causal + q_gate rows moved from hardcoded EN to classic keys', () => {
    const src = STATIC('uplift_mmeditor.js');
    assert.match(src,
        /label: C\.tf\('modal\.model_settings\.qwen_ane_pipeline',\s*\n\s*'Process two blocks together'\)/);
    assert.match(src,
        /hint: C\.tf\('modal\.model_settings\.qwen_ane_pipeline_hint',\s*\n\s*'Uses both ANEs and GDN\. CPU sharing and fused down projection are disabled\.'\)/);
    assert.match(src,
        /label: C\.tf\('modal\.model_settings\.qwen_ane_gate',\s*\n\s*'Run attention Q-gate on ANE'\)/);
    assert.match(src,
        /hint: C\.tf\('modal\.model_settings\.qwen_ane_gate_hint',\s*\n\s*'Move the attention gate calculation to the ANE\.'\)/);
    assert.doesNotMatch(src, /Causal 2-Chunk Pipeline|Offload Attention Q-Gate to ANE/,
        'run 59 hardcoded these; #6434 gave them keys, the literals must stay dead');
});

test('run61: causal lock list carries the GDN switch (disabled, not dimmed)', () => {
    const src = STATIC('uplift_mmeditor.js');
    // dual + cpu keep the dimmed treatment; gdn joins as disabled-only,
    // exactly like classic's :disabled without the opacity class
    assert.match(src,
        /for \(const row of \[seDualRow, seCpuRow\]\)[\s\S]{0,300}?'se-off', on\)[\s\S]{0,260}?if \(seGdnRow\) \{\s*\n\s*const gi = seGdnRow\.querySelector\('input'\);\s*\n\s*if \(gi\) gi\.disabled = on;/,
        'classic added :disabled to the gdn switch while causal is on');
});

test('run61: A8 <-> ANE master mutual exclusion wired both ways', () => {
    const src = STATIC('uplift_mmeditor.js');
    assert.match(src,
        /const a8Row = container\.querySelector\('\[data-key="a8_prefill_enabled"\]'\);/,
        'the a8 row lives in another section - lookup through the CONTAINER '
        + '(renderAne runs while the panel is detached; document lookups miss)');
    assert.match(src,
        /if \(mi\) mi\.disabled = (?:CORE\.)?seValues\.a8_prefill_enabled === true;/);
    assert.match(src,
        /if \(ai\) ai\.disabled = (?:CORE\.)?seValues\.qwen35_ane_prefill_enabled === true;/);
    assert.match(src, /aneMasterRow\.addEventListener\('change', seAneA8Lock\);/);
    assert.match(src, /if \(a8Row\) a8Row\.addEventListener\('change', seAneA8Lock\);/);
    assert.match(src, /^\s+seAneA8Lock\(\);$/m, 'initial paint must apply the lock');
});

/* ---- bench panel: auto-apply, classic keys, no manual Apply ---- */

test('run61: ANE panel heading off the renamed classic key', () => {
    const src = STATIC('uplift_bench_ane.js');
    assert.match(src, /t\('uplift\.bench\.ane_tune', 'ANE Tune'\)/,
        'classic repurposed qwen_ane_tune as the Advanced disclosure label');
    assert.doesNotMatch(src, /modal\.model_settings\.qwen_ane_tune'/,
        'the bare tune key must not come back (it now renders "Advanced")');
    assert.match(src,
        /t\('modal\.model_settings\.qwen_ane_allow_pipeline',\s*\n\s*'Try two blocks together'\)/);
    assert.doesNotMatch(src, /uplift\.bench\.ane_allow_causal/,
        'the uplift copy was deleted with the classic key');
});

test('run61: finished runs apply automatically, manual Apply button gone', () => {
    const src = STATIC('uplift_bench_ane.js');
    assert.match(src,
        /snap\.status === 'completed' && snap\.recommendation\s*\n\s*&& Number\(snap\.recommendation\.processing_tps\) > 0\s*\n\s*&& !this\.state\.applied && !this\.state\.applyFailed/,
        'classic trigger: completed with a measured winner');
    assert.match(src, /this\.state\.applied = true;\s*\n\s*await this\.apply\(\);/);
    assert.doesNotMatch(src, /bench-ane-apply|qwen_ane_tune_apply'/,
        'classic removed the Apply button; a reappearance is drift');
    assert.match(src, /t\('js\.ane_tune\.gain',/, 'outcome line rides classic keys');
    assert.match(src, /t\('js\.ane_tune\.gpu',/);
    // stale-poll guard (classic added !running to the same commit)
    assert.match(src,
        /if \(this\.state\.tuningId !== tid \|\| !this\.state\.running\) return;/);
    // start() arms the bookkeeping for every run
    assert.match(src, /this\.state\.applied = false;\s*\n\s*this\.state\.applyFailed = false;/);
});

/* ---- server mirror ---- */

test('run61: ane_settings_patch mirrors the new classic apply shape', () => {
    const src = fs.readFileSync(
        path.join(__dirname, '..', 'omlx_uplift', 'context_engine.py'), 'utf8');
    assert.match(src, /if not recommendation\.get\("enabled"\):\s*\n\s*return patch/,
        'a GPU-only winner sends ONLY the master off - tuned values stay stored');
    assert.match(src, /patch\["a8_prefill_enabled"\] = False/);
    assert.match(src, /patch\["qwen35_ane_prefill_dual_ane"\] = bool\(recommendation\.get\("dual_ane"\)\)/);
});

/* ---- EN fallbacks byte-equal to classic (sync-run only) ---- */

test('run61: every mirrored EN fallback equals classic en.json', { skip: !classicEn() && 'no classic checkout (set OMLX_SRC)' }, () => {
    const en = classicEn();
    const pairs = [
        ['modal.model_settings.qwen_ane', /C\.tf\('modal\.model_settings\.qwen_ane', '([^']*)'\)/],
        ['modal.model_settings.qwen_ane_hint', /C\.tf\('modal\.model_settings\.qwen_ane_hint',\s*\n\s*'([^']*)'\)/],
        ['modal.model_settings.qwen_ane_pipeline', /C\.tf\('modal\.model_settings\.qwen_ane_pipeline',\s*\n\s*'([^']*)'\)/],
        ['modal.model_settings.qwen_ane_pipeline_hint', /C\.tf\('modal\.model_settings\.qwen_ane_pipeline_hint',\s*\n\s*'([^']*)'\)/],
        ['modal.model_settings.qwen_ane_gate', /C\.tf\('modal\.model_settings\.qwen_ane_gate',\s*\n\s*'([^']*)'\)/],
        ['modal.model_settings.qwen_ane_gate_hint', /C\.tf\('modal\.model_settings\.qwen_ane_gate_hint',\s*\n\s*'([^']*)'\)/],
    ];
    const mm = STATIC('uplift_mmeditor.js');
    for (const [key, re] of pairs) {
        const m = mm.match(re);
        assert.ok(m, key + ' call site present');
        assert.strictEqual(m[1], en[key], key + ' fallback drifted from classic');
    }
    const bench = STATIC('uplift_bench_ane.js');
    let m = bench.match(/t\('modal\.model_settings\.qwen_ane_allow_pipeline',\s*\n\s*'([^']*)'\)/);
    assert.ok(m && m[1] === en['modal.model_settings.qwen_ane_allow_pipeline'],
        'allow-pipeline fallback drifted');
    m = bench.match(/t\('js\.ane_tune\.gain',\s*\n\s*'([^']*)'\)/);
    assert.ok(m && m[1] === en['js.ane_tune.gain'], 'gain fallback drifted');
    m = bench.match(/t\('js\.ane_tune\.gpu',\s*\n\s*'([^']*)'\)/);
    assert.ok(m && m[1] === en['js.ane_tune.gpu'], 'gpu fallback drifted');
});

/* ---- locale copies deleted everywhere ---- */

test('run61: uplift.bench.ane_allow_causal is gone from every locale', () => {
    const dir = path.join(__dirname, '..', 'omlx_uplift', 'locales');
    const files = fs.readdirSync(dir).filter(f => f.endsWith('.json'));
    assert.ok(files.length >= 10, 'locale sweep must see the full set, got ' + files.length);
    for (const f of files) {
        const d = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
        assert.ok(!('uplift.bench.ane_allow_causal' in d), f + ' still carries the dead key');
        assert.ok('uplift.bench.ane_tune' in d, f + ' must keep the heading key');
    }
});
