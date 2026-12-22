/* Editor part: UP-20 snapshot apply modal and Load Generation Defaults.
   Part of the model settings editor: uplift_mmeditor.js calls this factory
   once with a bridge (CORE) to its helpers and live state. Code moved from
   uplift_mmeditor.js without behaviour change. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory;
    else (root.UpliftEditorParts = root.UpliftEditorParts || {}).apply = factory;
})(typeof window !== 'undefined' ? window : (typeof self !== 'undefined' ? self : this), function (CORE) {
'use strict';

const C = CORE.C;
const D = CORE.D;
const API = CORE.API;
const MM_GLUE = CORE.MM_GLUE;
const openEditor = (...a) => CORE.openEditor(...a);
const renderEditorFields = (...a) => CORE.renderEditorFields(...a);
const seCaptureTab = (...a) => CORE.seCaptureTab(...a);
const seRenderTabs = (...a) => CORE.seRenderTabs(...a);
const seUpdateSaveBtn = (...a) => CORE.seUpdateSaveBtn(...a);

/* UP-20 (1,2): snapshot-apply modal state - one at a time; the machine is
   pure (SETTINGS_APPLY), the modal keeps the state object + node refs here.
   seApplyBusy = the editor-head action buttons (greyed during 'loading'). */
let seApplyOverlay = null;
let seApplyBusy = [];

/* ---- UP-20 (1,2,3): snapshot actions + Load Generation Defaults --------
   Classic's three title-bar buttons (_modal_model_settings.html:24-30) and
   the Load Defaults header button (:429). The phase machine is extracted
   PURE (classic: dashboard.js:3416-3547 settingsApply + _modal_settings_
   apply.html), so tests/u20-snapshot-actions.test.cjs drives every phase
   over server-shaped fixtures without a DOM; the modal below is only its
   render shell. Verified classic routes (omlx/admin/routes.py):
     POST /admin/api/models/{id}/settings/reset     (:4122, no body)
     POST /admin/api/models/{id}/settings/recipe    (:4132, {recipe})
     GET  /admin/api/models/{id}/settings/optimal   (:4147, candidates)
     POST /admin/api/models/{id}/settings/optimal   (:4205, {benchmark_id})
     GET  /admin/api/models/{id}/generation_config  (:4337)                */
const SETTINGS_APPLY = {
    /* Pure machine — every method takes (and returns) the state object;
       the DOM shell and the tests drive the SAME transitions. */
    open(mode) {
        // classic openSettingsApply (dashboard.js:3416): recipe starts at
        // the paste box, reset at the confirmation, optimal fetches at once
        return { mode, phase: mode === 'recipe' ? 'input'
                       : (mode === 'reset' ? 'confirm' : 'loading'),
                 recipeText: '', result: null, candidates: null, error: '' };
    },
    canClose(st) { return st.phase !== 'loading'; },
    beginLoading(st) { st.phase = 'loading'; st.error = ''; return st; },
    recipeBody(st) { return { recipe: (st.recipeText || '').trim() }; },
    onCandidates(st, data) {
        st.result = data;
        if (!data || !data.found) { st.phase = 'none'; return st; }
        st.candidates = data;
        st.phase = 'choose';
        return st;
    },
    onApplied(st, data) { st.result = data; st.phase = 'done'; return st; },
    onError(st, msg) { st.error = msg || C.tf('js.error.settings_apply_failed',
        'Failed to apply settings'); st.phase = 'error'; return st; },
    canBack(st) {
        // classic error phase: BACK only when there is somewhere to go
        return st.mode === 'recipe' || (st.mode === 'optimal' && !!st.candidates);
    },
    back(st) { st.phase = st.mode === 'recipe' ? 'input' : 'choose'; return st; },
    title(st) {
        return st.mode === 'reset'
            ? C.tf('modal.model_settings.actions.reset', 'Reset defaults')
            : st.mode === 'recipe'
                ? C.tf('modal.model_settings.actions.apply_title_recipe',
                       'Apply custom recipe')
                : C.tf('modal.model_settings.actions.apply_title_optimal',
                       'Optimal settings from omlx.ai');
    },
    loadingText(st) {
        if (st.mode === 'reset')
            return C.tf('modal.model_settings.actions.loading_reset',
                        'Resetting settings...');
        if (st.mode === 'recipe')
            return C.tf('modal.model_settings.actions.loading_recipe',
                        'Applying the recipe...');
        return st.candidates
            ? C.tf('modal.model_settings.actions.loading_apply',
                   'Applying the benchmark settings...')
            : C.tf('modal.model_settings.actions.loading_optimal',
                   'Fetching the best benchmark results from omlx.ai...');
    },
    doneText(st) {
        if (st.mode === 'reset')
            return C.tf('modal.model_settings.actions.done_reset',
                'All settings were reset to their defaults.');
        if (st.result && st.result.changed === false)
            return C.tf('modal.model_settings.actions.no_change',
                'Settings already matched; nothing changed.');
        return st.mode === 'recipe'
            ? C.tf('modal.model_settings.actions.done_recipe',
                   'The settings below were applied from the recipe!')
            : C.tf('modal.model_settings.actions.done_optimal',
                   'The settings below were applied from the selected benchmark!');
    },
    groups(st) {
        const c = st.candidates;
        if (!c) return [];
        return [
            { key: 'pp', label: C.tf('modal.model_settings.actions.group_pp',
                                      'Best prompt processing (PP)'),
              items: c.by_pp || [] },
            { key: 'tg', label: C.tf('modal.model_settings.actions.group_tg',
                                      'Best token generation (TG)'),
              items: c.by_tg || [] },
        ].filter(g => g.items.length);
    },
    appliedJson(st) {
        const r = st.result;
        return r && r.applied ? JSON.stringify(r.applied, null, 2) : '';
    },
    stats(item) {
        // classic settingsApplyStats (dashboard.js:3536): PP/TG tok/s,
        // memory GB, quantization, oMLX version, date
        if (!item || item.pp_tps == null) return '';
        const parts = ['PP ' + Number(item.pp_tps).toFixed(1) + ' tok/s'];
        if (item.tg_tps != null) parts.push('TG ' + Number(item.tg_tps).toFixed(1) + ' tok/s');
        if (item.memory_gb != null) parts.push(item.memory_gb + ' GB');
        if (item.quantization) parts.push(item.quantization);
        if (item.omlx_version) parts.push('oMLX ' + item.omlx_version);
        if (item.created_at) parts.push(String(item.created_at).slice(0, 10));
        return parts.join(' \u00b7 ');
    },
};

/* classic loadGenerationDefaults (dashboard.js:3571-3646): five keys are
   SET from the model's own /generation_config answer (a missing one falls
   back to null), every other key in the list below is HARD-CLEARED to the
   literal classic default. The list is copied key-for-key and order-for-
   order; completeness is pinned against this classic fixture by
   tests/u20-snapshot-actions.test.cjs. */
const SE_GEN_SET_KEYS = ['max_context_window', 'temperature', 'top_p',
    'top_k', 'repetition_penalty'];
const SE_GEN_CLEAR = [
    ['max_tokens', null], ['min_p', null], ['presence_penalty', null],
    ['force_sampling', false], ['reasoning_parser', null],
    ['guided_grammar_enabled', false], ['guided_grammar', ''],
    // assistant-prefill build patch: classic clears it right after the grammar
    ['assistant_prefill', ''],
    ['ttl_seconds', null], ['enableIndexCache', false], ['index_cache_freq', 0],
    ['enable_thinking', false], ['enableThinkingBudget', false],
    ['thinking_budget_tokens', 0],
    // SYNC-1 (upstream d59d797): classic's clear-generation also drops the
    // power cap (dashboard.js:3674-3675), between the thinking pair and the
    // tool-result pair; the fp16 recast is NOT in that list — classic leaves
    // it alone.
    ['enableGpuPowerLimit', false], ['gpu_power_limit_w', null],
    ['enableToolResultLimit', false],
    ['max_tool_result_tokens', 0], ['ctKwargEntries', []],
    ['turboquant_kv_enabled', false], ['turboquant_kv_scheme', 'turboquant'],
    ['turboquant_kv_bits', 4],
    ['qwen35_ane_prefill_enabled', false],
    ['qwen35_ane_prefill_sequence_length', 2048],
    ['qwen35_ane_prefill_tail_padding_min_tokens', 0],
    ['qwen35_ane_prefill_fraction', 0.53],      // model row may override
    // SYNC-1 run 59 (upstream 8599069c #6414): classic's clear list gained
    // fused_down plus the causal trio (dashboard.js:3872-3876 at the tip).
    ['qwen35_ane_prefill_fused_down', false],
    ['qwen35_ane_prefill_causal_pipeline', false],
    ['qwen35_ane_prefill_attn_mlp_fraction', null],
    ['qwen35_ane_prefill_attn_q_gate', false],
    ['qwen35_ane_prefill_max_layers', 64],
    ['qwen35_ane_prefill_dual_ane', true],
    ['qwen35_ane_prefill_gdn', true],
    ['qwen35_ane_prefill_gdn_fraction', 0.5],
    ['qwen35_ane_prefill_gdn_max_layers', 48],
    ['qwen35_ane_prefill_cpu_enabled', false],
    ['qwen35_ane_prefill_cpu_fraction', 0.135],
    ['qwen35_ane_prefill_cpu_down_fraction', 0],
    ['qwen35_ane_prefill_cpu_gdn_fraction', 0],
    ['qwen35_ane_prefill_cpu_threads', 8],
    ['qwen35_ane_prefill_cpu_shared_resource', true],
    ['specprefill_enabled', false], ['specprefill_draft_model', null],
    ['specprefill_keep_pct', 0.2], ['specprefill_threshold', null],
    ['dflash_enabled', false], ['dflash_draft_model', null],
    // SYNC-1 run 55 (upstream f7d853bf #6260): classic's Load-Generation-
    // Defaults handler now arms the draft quantization (unset means ON
    // server-side too) and pins the pair it no longer edits to 4/64.
    ['dflash_draft_quant_enabled', true],
    ['dflash_draft_quant_weight_bits', 4],
    ['dflash_draft_quant_group_size', 64],
    ['dflash_draft_window_size', null], ['dflash_block_size', null],
    ['dflash_verify_mode', 'adaptive'],
    ['mtp_enabled', false], ['mtp_adaptive_max_depth', ''],
    ['trust_remote_code', false],
];
function genDefaultsPatch(data, modelRow, state) {
    /* Pure core. `state` (the live seValues) filters the write: a key the
       uplift modelspec does not carry is skipped, so clearing can never
       inject foreign keys into the save payload. */
    const out = {};
    const has = k => !state || Object.prototype.hasOwnProperty.call(state, k);
    for (const k of SE_GEN_SET_KEYS)
        if (has(k)) out[k] = (data && data[k] != null) ? data[k] : null;
    for (const [k, v] of SE_GEN_CLEAR) {
        if (!has(k)) continue;
        if (k === 'qwen35_ane_prefill_fraction')
            out[k] = (modelRow && modelRow.ane_prefill_default_fraction != null)
                ? modelRow.ane_prefill_default_fraction : v;
        else out[k] = Array.isArray(v) ? v.slice() : v;
    }
    return out;
}

function seGenDefaultsBtn(sect) {
    // classic header row: the button sits at the section-header right edge
    if (!sect || !sect.__head) return;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'se-btn se-gen-load';
    b.textContent = C.tf('modal.model_settings.load_defaults', 'Load Defaults');
    b.onclick = () => seGenDefaultsLoad(b);
    sect.__head.append(b);
}
function seGenDefaultsLoad(b) {
    if (!CORE.seModel) return;
    b.disabled = true;
    b.textContent = C.tf('modal.model_settings.loading_defaults', 'Loading...');
    MM_GLUE.fetchJson(
        `${API}/admin/api/models/${encodeURIComponent(CORE.seModel)}/generation_config`)
        .then(data => { seApplyGenDefaults(data || {}); })
        .catch(e => {
            // classic: 404 -> no_config_defaults, anything else -> the
            // generic load_generation_config_failed (dashboard.js:3632-3644)
            MM_GLUE.toast(e && e.status === 404
                ? C.tf('js.error.no_config_defaults',
                       'No config defaults found for this model')
                : D.errText(e)
                          || C.tf('js.error.load_generation_config_failed',
                                  'Failed to load generation config'), 'error');
            b.disabled = false;
            b.textContent = C.tf('modal.model_settings.load_defaults', 'Load Defaults');
        });
}
function seApplyGenDefaults(data) {
    /* Form-side only, classic parity: the patch lands on the base model's
       form as queued edits — classic drops its profile link (activeProfile-
       Name=null, dashboard.js:3646), so the edit always targets the base
       tab; nothing is written to the server until SAVE. */
    seCaptureTab();
    const t0 = CORE.seTabs.find(z => z.id === 'base');
    if (!t0) return;
    if (CORE.seActiveTab !== 'base') {
        CORE.seActiveTab = 'base';
        CORE.seValues = Object.assign({}, t0.workVals || CORE.seBaseVals);
        CORE.seOrig = t0.origVals || CORE.seOrig;
    }
    const patch = genDefaultsPatch(data, CORE.seFormModel || {}, CORE.seValues);
    for (const [k, v] of Object.entries(patch)) {
        CORE.seValues[k] = v;
        const orig = (t0.origVals || CORE.seOrig)[k];
        if (JSON.stringify(orig) === JSON.stringify(v)) t0.dirty.delete(k);
        else t0.dirty.add(k);
    }
    t0.workVals = Object.assign({}, CORE.seValues);
    const root = document.getElementById('se-fields');
    if (root) renderEditorFields(root);
    const panel = document.querySelector('.modal.editor');
    if (panel) seRenderTabs(panel);
    seUpdateSaveBtn();
}

function seSnapshotActions() {
    const wrap = document.createElement('span');
    wrap.className = 'se-snap-actions';
    seApplyBusy = [];                     // a reopened editor owns fresh refs
    for (const [mode, key, en] of [
        ['reset', 'modal.model_settings.actions.reset', 'Reset defaults'],
        ['optimal', 'modal.model_settings.actions.optimal', 'Apply optimal settings'],
        ['recipe', 'modal.model_settings.actions.recipe', 'Apply custom recipe'],
    ]) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'se-btn sa-head-btn';
        b.textContent = C.tf(key, en);
        b.onclick = () => openSettingsApply(mode);
        seApplyBusy.push(b);
        wrap.append(b);
    }
    return wrap;
}
function _saMk(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
}
function openSettingsApply(mode) {
    if (!CORE.seModel || seApplyOverlay) return;
    const model = CORE.seModel;      // the editor reloads behind us; stay bound
    const st = SETTINGS_APPLY.open(mode);
    const overlay = _saMk('div', 'modal-overlay sa-overlay');
    overlay.style.zIndex = '80';            // above the editor modal (70), below a grammar pop (90)
    const box = _saMk('div', 'modal nasa sa-box');
    const head = _saMk('h3', 'sa-head');
    const titleSp = _saMk('span', 'sa-title', SETTINGS_APPLY.title(st));
    const closeB = _saMk('button', 'icon-btn sa-x', '\u00d7');
    closeB.type = 'button';
    closeB.onclick = () => closeSettingsApply();
    head.append(titleSp, closeB);
    const body = _saMk('div', 'sa-body');
    box.append(head, body);
    overlay.append(box);
    document.body.append(overlay);
    seApplyOverlay = { overlay, titleSp, closeB, body, st, model };
    overlay.__upliftModalClose = () => closeSettingsApply();
    overlay.onclick = (e) => { if (e.target === overlay) closeSettingsApply(); };
    renderSettingsApply();
    if (mode === 'optimal') loadOptimalCandidates();
}
function closeSettingsApply() {
    const A = seApplyOverlay;
    if (!A || !SETTINGS_APPLY.canClose(A.st)) return;   // classic: no close mid-flight
    seApplyOverlay = null;
    A.overlay.remove();
}
function _saUrl(path) {
    const model = (seApplyOverlay && seApplyOverlay.model) || CORE.seModel;
    return `${API}/admin/api/models/${encodeURIComponent(model)}/settings/${path}`;
}
function renderSettingsApply() {
    const A = seApplyOverlay; if (!A) return;
    const st = A.st;
    A.titleSp.textContent = SETTINGS_APPLY.title(st);
    A.closeB.disabled = st.phase === 'loading';
    for (const b of seApplyBusy) b.disabled = st.phase === 'loading';
    const b = A.body;
    b.textContent = '';    // container-clear only; every string enters via textContent
    const actRow = () => { const r = _saMk('div', 'sa-actions'); b.append(r); return r; };
    const btn = (cls, key, en, fn) => {
        const n = _saMk('button', cls, C.tf(key, en));
        n.type = 'button'; n.onclick = fn; return n;
    };
    if (st.phase === 'confirm') {
        // classic reset-confirm copy verbatim (_modal_settings_apply.html)
        b.append(_saMk('p', 'sa-msg', C.tf('modal.model_settings.actions.reset_confirm',
            'Reset every setting of this model? Sampling, acceleration, pinned/default flags, aliases and the display name all return to their defaults.')));
        actRow().append(
            btn('se-btn', 'models.manager.delete_no', 'No', () => closeSettingsApply()),
            btn('se-btn danger sa-yes', 'models.manager.delete_yes', 'Yes', () => runSettingsApply()));
    } else if (st.phase === 'input') {
        b.append(_saMk('p', 'sa-msg', C.tf('modal.model_settings.actions.recipe_hint',
            'Paste a recipe copied from the Recipe row of a benchmark detail page on omlx.ai.')));
        const link = _saMk('a', 'sa-link', C.tf('modal.model_settings.actions.none_link',
            'Open community benchmarks'));
        link.href = 'https://omlx.ai/benchmarks/performance';
        link.target = '_blank'; link.rel = 'noopener';
        b.append(link);
        const ta = _saMk('textarea', 'sa-recipe');
        ta.rows = 5; ta.spellcheck = false;
        ta.placeholder = C.tf('modal.model_settings.actions.recipe_placeholder', 'omlx-recipe:1:...');
        ta.value = st.recipeText || '';
        b.append(ta);
        const row = actRow();
        const ap = btn('se-btn sa-apply', 'modal.model_settings.actions.apply', 'Apply', () => runSettingsApply());
        ta.oninput = () => { st.recipeText = ta.value; ap.disabled = !ta.value.trim(); };
        ap.disabled = !String(st.recipeText || '').trim();
        row.append(
            btn('se-btn', 'modal.model_settings.cancel', 'Cancel', () => closeSettingsApply()),
            ap);
    } else if (st.phase === 'loading') {
        b.append(_saMk('p', 'sa-msg sa-loading', '\u27f3 ' + SETTINGS_APPLY.loadingText(st)));
    } else if (st.phase === 'choose') {
        b.append(_saMk('p', 'sa-msg', C.tf('modal.model_settings.actions.choose_hint',
            'Pick a benchmark result to apply its settings. Rows are the best matches for this chip and model with the same or less memory, at a 4k prompt.')));
        for (const g of SETTINGS_APPLY.groups(st)) {
            b.append(_saMk('div', 'sa-group-label', g.label));
            for (const item of g.items) {
                const cand = _saMk('div', 'sa-cand');
                const info = _saMk('div', 'sa-cand-info');
                const a = _saMk('a', 'sa-link sa-cand-url', item.benchmark_url || item.benchmark_id);
                if (item.benchmark_url) { a.href = item.benchmark_url; a.target = '_blank'; a.rel = 'noopener'; }
                info.append(a, _saMk('div', 'sa-cand-stats', SETTINGS_APPLY.stats(item)));
                cand.append(info, btn('se-btn sa-apply', 'modal.model_settings.actions.apply',
                    'Apply', () => applyOptimalCandidate(item.benchmark_id)));
                b.append(cand);
            }
        }
        actRow().append(btn('se-btn', 'modal.model_settings.actions.close', 'Close',
            () => closeSettingsApply()));
    } else if (st.phase === 'done') {
        b.append(_saMk('p', 'sa-msg sa-done', SETTINGS_APPLY.doneText(st)));
        if (st.result && st.result.benchmark_url) {
            const p = _saMk('p', 'sa-cand-done');
            const a = _saMk('a', 'sa-link', st.result.benchmark_url);
            a.href = st.result.benchmark_url; a.target = '_blank'; a.rel = 'noopener';
            p.append(a, _saMk('div', 'sa-cand-stats', SETTINGS_APPLY.stats(st.result)));
            b.append(p);
        }
        const skipped = (st.result && st.result.skipped) || [];
        if (skipped.length) {
            // classic amber box: features this install cannot run, dropped
            const box2 = _saMk('div', 'sa-skipped');
            box2.append(_saMk('div', 'sa-skipped-title',
                C.tf('modal.model_settings.actions.skipped_title', 'Skipped on this machine')));
            const ul = _saMk('ul', 'sa-skipped-list');
            for (const s of skipped) ul.append(_saMk('li', null, s.feature + ': ' + s.reason));
            box2.append(ul);
            b.append(box2);
        }
        if (st.mode !== 'reset') {
            // readonly applied-JSON preview (classic skips it for reset —
            // there is nothing interesting to show for 'back to defaults')
            b.append(_saMk('label', 'sa-applied-label',
                C.tf('modal.model_settings.actions.applied_settings', 'Applied settings')));
            const ta = _saMk('textarea', 'sa-applied');
            ta.readOnly = true; ta.rows = 10; ta.spellcheck = false;
            ta.value = SETTINGS_APPLY.appliedJson(st);
            b.append(ta);
        }
        actRow().append(btn('se-btn', 'modal.model_settings.actions.close', 'Close',
            () => closeSettingsApply()));
    } else if (st.phase === 'none') {
        b.append(_saMk('p', 'sa-msg', C.tf('modal.model_settings.actions.none_title',
            'No benchmark result matches this device and model.')));
        b.append(_saMk('p', 'sa-sub', C.tf('modal.model_settings.actions.none_body',
            'Find a similar model on the community benchmarks and apply its recipe with Apply custom recipe.')));
        const link = _saMk('a', 'sa-link', C.tf('modal.model_settings.actions.none_link',
            'Open community benchmarks'));
        link.href = (st.result && st.result.search_url)
            || 'https://omlx.ai/benchmarks/performance';
        link.target = '_blank'; link.rel = 'noopener';
        b.append(link);
        actRow().append(btn('se-btn', 'modal.model_settings.actions.close', 'Close',
            () => closeSettingsApply()));
    } else if (st.phase === 'error') {
        b.append(_saMk('p', 'sa-msg', C.tf('modal.model_settings.actions.error_title',
            'Could not apply settings')));
        b.append(_saMk('p', 'sa-error', st.error));
        const row = actRow();
        if (SETTINGS_APPLY.canBack(st))
            row.append(btn('se-btn', 'modal.model_settings.actions.back', 'Back',
                () => { SETTINGS_APPLY.back(st); renderSettingsApply(); }));
        row.append(btn('se-btn', 'modal.model_settings.actions.close', 'Close',
            () => closeSettingsApply()));
    }
}
async function loadOptimalCandidates() {
    const A = seApplyOverlay; if (!A) return;
    try {
        const data = await MM_GLUE.fetchJson(_saUrl('optimal'));
        if (seApplyOverlay !== A) return;                 // closed mid-flight
        SETTINGS_APPLY.onCandidates(A.st, data);
    } catch (e) {
        if (seApplyOverlay !== A) return;
        SETTINGS_APPLY.onError(A.st, D.errText(e));
    }
    if (seApplyOverlay === A) renderSettingsApply();
}
async function applyOptimalCandidate(benchmarkId) {
    const A = seApplyOverlay; if (!A) return;
    SETTINGS_APPLY.beginLoading(A.st); renderSettingsApply();
    try {
        const data = await MM_GLUE.postJson(_saUrl('optimal'), { benchmark_id: benchmarkId });
        SETTINGS_APPLY.onApplied(A.st, data);
        renderSettingsApply();
        await seOnSettingsApplied(data);
    } catch (e) {
        SETTINGS_APPLY.onError(A.st, D.errText(e));
        renderSettingsApply();
    }
}
async function runSettingsApply() {
    const A = seApplyOverlay; if (!A) return;
    SETTINGS_APPLY.beginLoading(A.st); renderSettingsApply();
    try {
        const data = A.st.mode === 'recipe'
            ? await MM_GLUE.postJson(_saUrl('recipe'), SETTINGS_APPLY.recipeBody(A.st))
            : await MM_GLUE.postJson(_saUrl('reset'), null);   // classic sends a bodyless POST
        SETTINGS_APPLY.onApplied(A.st, data);
        renderSettingsApply();
        await seOnSettingsApplied(data);
    } catch (e) {
        SETTINGS_APPLY.onError(A.st, D.errText(e));
        renderSettingsApply();
    }
}
async function seOnSettingsApplied(data) {
    /* classic _applySettingsResponse (dashboard.js:3548): rebuild the form
       from the server answer, refresh the model rows, then name the reload
       consequence. Uplift rebuild = a full openEditor (settings + deferred
       + profiles + divergence all moved server-side); alerts become toasts. */
    const A = seApplyOverlay;
    const model = (A && A.model) || CORE.seModel;
    try {
        if (CORE.seReloadAfterApply) await CORE.seReloadAfterApply(model);
        else if (model) await openEditor(model, CORE.seWantProfile);
    } catch (_) { /* the toast below still tells the truth about the write */ }
    if (data && data.requires_reload) {
        if (data.auto_reloaded)
            MM_GLUE.toast(C.tf('js.info.model_settings_auto_reloaded',
                'Settings saved. The pinned model was reloaded with the new settings.'));
        else if (data.auto_unloaded)
            MM_GLUE.toast(C.tf('js.info.model_settings_auto_unloaded',
                'Settings saved. The model was unloaded and will reload with the new settings on next use.'));
        else if (data.reload_deferred)
            MM_GLUE.toast(C.tf('js.info.model_settings_reload_deferred',
                'Settings saved. The model is busy, so it will unload after its current work finishes and reload with the new settings on next use.'));
        else
            MM_GLUE.toast(C.tf('js.info.model_type_reload_required',
                'Model type changed. Unload and reload the model for the change to take effect.'));
    }
}

return {
    SETTINGS_APPLY, SE_GEN_SET_KEYS, SE_GEN_CLEAR, genDefaultsPatch,
    seGenDefaultsBtn, seGenDefaultsLoad, seApplyGenDefaults,
    seSnapshotActions, openSettingsApply, closeSettingsApply,
    renderSettingsApply, loadOptimalCandidates, applyOptimalCandidate,
    runSettingsApply, seOnSettingsApplied,
    get state() { return seApplyOverlay && seApplyOverlay.st; },
};
});
