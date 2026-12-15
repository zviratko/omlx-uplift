/* SPLIT-2 stage 5 (uplift_modelmgr.js split): the spec-driven settings
   editor — profile tabs, kwargs, grammar parsers, runtime divergence,
   deferred runtime settings, save/restart flows. All se* state is
   editor-private; the facade in uplift_modelmgr.js re-exports
   openEditor/closeEditor/seModel for the table, chips and templates
   files (MMF getters resolve at call time). Loads after
   uplift_mmtable.js, BEFORE uplift_modelmgr.js. Exports
   window.Uplift.mmEditor. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const S = window.Uplift.state;
const $ = D.$;
const API = S.API;
const MM_GLUE = {
    toast: D.toast,
    fetchJson: D.fetchJson,
    // UP-20 fix: the landed MTPLX-import and preset-refresh call sites already
    // call MM_GLUE.postJson but the kit members were never wired here — every
    // click threw "MM_GLUE.postJson is not a function". postJson/putJson/
    // deleteJson join fetchJson straight from domkit (pinned by
    // tests/u20-snapshot-actions.test.cjs).
    postJson: D.postJson,
    putJson: D.putJson,
    deleteJson: D.deleteJson,
    get stats() { return window.Uplift._modelGlue.stats; },
    get SECRET_KEYS() { return window.Uplift._modelGlue.SECRET_KEYS; },
    get gsDisplay() { return window.Uplift._modelGlue.gsDisplay; },
    cell: D.cell,
    get putModelSettings() { return window.Uplift._modelGlue.putModelSettings; },
    get modelSettingsFields() { return window.Uplift._modelGlue.modelSettingsFields; },
    get postModelAction() { return window.Uplift._modelGlue.postModelAction; },
    emptyMsg: D.emptyMsg,
};
const MM_STATE = window.Uplift.state;   // 'S' is shadowed by UpliftModelSpec in editor funcs
const CHIPS = window.Uplift.mmChips;
const MM_TABLE = window.Uplift.mmTable;
const renderModelAdmin = (...a) => MM_TABLE.render(...a);
const confirmDialog = (...a) => MM_TABLE.confirmDialog(...a);
const MM_TPL = window.Uplift.mmTemplates;
/* ---------------- model manager (Models tab) ---------------- */
/* S.settingsIdx lives in window.Uplift.state: the stored-settings page in
   uplift.js refreshes it after writes (PH2-1 stage 5). Survives MM_STATE.adminModels
   refreshes while the editor is open. */
let seModel = null, seValues = {};   // seValues = live form state (modelspec shape)
let seWantProfile = null;            // openEditor(model, name): land on this profile's tab
/* UP-20 (1,2): snapshot-apply modal state — one at a time; the machine is
   pure (SETTINGS_APPLY), the modal keeps the state object + node refs here.
   seApplyBusy = the editor-head action buttons (greyed during 'loading').
   seReloadAfterApply = editor-reload seam shared by the snapshot-apply flow
   and the UP-30 RESYNC verb (a recorder replaces it headless; the default
   is a full openEditor). */
let seReloadAfterApply = null;
let GRAMMAR_PARSERS = null;          // R10-7: cached /admin/api/grammar/parsers payload
async function loadGrammarParsers() {
    if (GRAMMAR_PARSERS) return;
    try {
        const d = await MM_GLUE.fetchJson(`${API}/admin/api/grammar/parsers`);
        if (Array.isArray(d)) GRAMMAR_PARSERS = d;
    } catch (_) { /* offline/upstream missing: fall back to model-reported list */ }
}
/* SYNC-1 run 29 (upstream f50cd819 #5449): LoRA adapters live inside the model
   folders, so the picker is per model: classic fills it from
   GET /admin/api/models/{id}/lora-adapters when the settings modal opens
   (dashboard.js loadLoraAdapters, called from its open Promise.all). Each row
   carries why it does not fit THIS model, which is what the option's disabled
   state and the amber line show. Cached per editor open and keyed by model id,
   because a stale list for another model would offer an unusable path. */
let LORA_ADAPTERS = null;            // { model, adapters } | null
async function loadLoraAdapters(model) {
    LORA_ADAPTERS = { model: model, adapters: [] };
    try {
        const d = await MM_GLUE.fetchJson(
            `${API}/admin/api/models/${encodeURIComponent(model)}/lora-adapters`);
        if (d && Array.isArray(d.adapters)) LORA_ADAPTERS.adapters = d.adapters;
    } catch (_) { /* older keg / offline: the row still shows the stored path */ }
}
function seLoraAdapters() {
    return (LORA_ADAPTERS && LORA_ADAPTERS.model === seModel)
        ? LORA_ADAPTERS.adapters : [];
}
let seOrig = {};                     // baseline snapshot for dirty tracking
/* U41 two-phase save (user design): phase 1 SAVE persists EVERYTHING —
   live keys go through the classic sparse PUT, engine-rebuild keys cannot
   (the server auto-unloads on their mere presence) so they persist in the
   uplift deferred-settings store; phase 2 RESTART MODEL pushes the full
   payload (classic auto-unload fires) and clears the deferred record. */
let seDeferred = {};                 // stored runtime payload awaiting phase 2 (open model)
const seDeferKeys = () => new Set([...window.UpliftModelSpec.RUNTIME_SETTING_KEYS,
                                   'model_type_override']);
async function seLoadDeferred(model) {
    try {
        seDeferred = (await MM_GLUE.fetchJson(
            `${API}/uplift/api/models/${encodeURIComponent(model)}/deferred-settings`)).settings || {};
    } catch (_) { seDeferred = {}; }
}
async function sePersistDeferred(model, settings) {
    // FE-2: postJson — the old fire-and-forget POST showed 'saved ✓' even
    // when the deferred write failed; the caller's catch now sees it.
    await D.postJson(`${API}/uplift/api/models/${encodeURIComponent(model)}/deferred-settings`,
        { settings });
    seDeferred = settings;
}
async function seClearDeferred(model) {
    if (!Object.keys(seDeferred).length) return;
    seDeferred = {};
    try {
        await D.deleteJson(`${API}/uplift/api/models/${encodeURIComponent(model)}/deferred-settings`);
    } catch (_) { /* best-effort; next load re-syncs from server */ }
}
function seDirtyKeys() {                     // dirty keys of the ACTIVE tab
    const t = seTab();
    return t ? [...t.dirty] : [];
}
/* item 3: honest save. Keys that would rebuild a loaded engine (runtime
   signature, replica in modelspec) or flip the engine type. Everything else
   saves live — no reload, no lie. */
function seIsRuntimeKey(k) {
    return k === 'model_type_override' ||
        window.UpliftModelSpec.RUNTIME_SETTING_KEYS.has(k) ||
        seCtxQueuedRebuild(k) ||
        seSpQueuedRebuild(k);
}
/* The SECOND conditional reload key (SYNC-1 run 34, upstream 69abd86f
   #5562): a SpecPrefill draft attaches to the loaded engine in place, so
   PICKING one saves live; changing or clearing a draft the settings carry
   releases only on an unload (admin routes requires_reload). Base tab only:
   on a profile tab the whole family is request-time activation — the alias's
   own switch decides whether its requests use the attached drafter, and an
   alias never owns an engine rebuild. Contract in modelspec. */
function seSpQueuedRebuild(k) {
    if (k !== 'specprefill_enabled' && k !== 'specprefill_draft_model') return false;
    if (!seIsBaseTab()) return false;
    const t = seTab();
    if (!t || !seFormModel) return false;
    const orig = t.origVals || seOrig || {};
    return window.UpliftModelSpec.specprefillQueuedRebuild(seFormModel, orig, seValues);
}
/* The first conditional reload key: max_context_window is engine material only
   where the queued window passes the checkpoint's native one (YaRN scaling
   baked into the rope tables); inside the native window it is a request-time
   limit the running engine picks up live. Deciding it from the static key set
   was wrong in both directions — a 32k tweak on a 128k model asked for a
   restart it did not need, and a 262k -> 524k tweak on a Qwen3.5 reloaded the
   model behind a plain SAVE (user report 2026-11-02). Same measurement the
   server makes, so the row mark, the rail badge and the deferred split agree. */
function seCtxQueuedRebuild(k) {
    if (k !== 'max_context_window') return false;
    const t = seTab();
    if (!t || !seFormModel) return false;
    // the tab's own ORIGINAL (stored) window vs what is queued now; for a
    // profile origVals is base-merged, i.e. the value actually in force
    const orig = (t.origVals || seOrig || {})[k];
    return window.UpliftModelSpec.ctxRebuilds(seFormModel, orig, seValues[k]);
}
function seRuntimeDirtyKeys() { return seDirtyKeys().filter(seIsRuntimeKey); }
function sePlainDirtyKeys() { return seDirtyKeys().filter(k => !seIsRuntimeKey(k)); }
// dirty state keys -> the payload keys they own (some are derived). One map
// for the base save AND the U85 edit-sync (shared site on purpose).
const SE_KEY_MAP = {
    enableThinkingBudget: ['thinking_budget_enabled', 'thinking_budget_tokens'],
    enableIndexCache: ['index_cache_freq'],
    enableToolResultLimit: ['max_tool_result_tokens'],
    // SYNC-1 (upstream d59d797): classic's UI helper owns the watts payload
    enableGpuPowerLimit: ['gpu_power_limit_w'],
};
// the runtimeDiff keys speak the payload shape; old servers store the
// legacy twin name in the profile (adaptToServerSettings renames)
const SE_LEGACY_TWINS = { mtp_adaptive_max_depth: ['mtp_num_draft_tokens'],
                          mtp_fixed_depth: ['mtp_num_draft_tokens'] };
/* U85 (user 2026-10-12): the keys JUST EDITED on the base tab, in payload
   shape (KEY_MAP resolved + kwargs handled via their entry list). These,
   and ONLY these, are what "APPLY BASE EDITS → PROFILES" pushes — the old
   full-reset SYNC wiped every deliberate divergence, which defeats the
   point of profiles. Returns null when the base tab holds no edit to apply
   (the button must not offer an empty write). Unsaved-and-then-applied
   values are the editor's queued state — honest wording: apply pushes the
   CURRENT base values, it does not save the base itself. */
function seBaseEditKeys() {
    const bt = seTabs.find(z => z.id === 'base');
    if (!bt) return null;
    const out = new Set();
    for (const k of (bt.dirty || []))
        for (const pk of (SE_KEY_MAP[k] || [k])) out.add(pk);
    const vals = seIsBaseTab() ? seValues : (bt.workVals || {});
    if (JSON.stringify((vals || {}).ctKwargEntries || []) !==
        JSON.stringify((bt.origVals || {}).ctKwargEntries || [])) {
        out.add('chat_template_kwargs'); out.add('forced_ct_kwargs');
    }
    return out.size ? out : null;
}
function seModelIsLoaded() {
    return !!(seFormModel && !seFormModel._missing &&
              (seFormModel.loaded || seFormModel.is_loading));
}
/* ---- EFF-1: effective (fallback) values -------------------------------
   An EMPTY settings field is not "nothing" — the server falls back to a
   reported default (global sampling section, the model's native context,
   the global idle timeout / pin). Classic shows this for TTL only; uplift
   shows it for every key the API actually reports, as the input's dim
   placeholder. Values come from ONE global-settings GET per editor open
   (cached across opens) — modelspec.effDefault re-exports the tiers, this
   host only localizes and refreshes the placeholder live while typing.
   Keys the server does not report (min_p, presence_penalty) keep the bare
   '(default)'; nothing is ever invented here. */
let SE_GS = null;            // cached global-settings payload
let SE_GS_FOR = null;        // model id the cache was fetched for (pin/native)

async function seLoadGs() {
    try {
        SE_GS = await MM_GLUE.fetchJson(`${API}/admin/api/global-settings`);
    } catch (_) { SE_GS = null; }
}

function seEffHint(key) {
    if (seFormModel && seFormModel._template) return '';   // bundles: no server context
    const d = window.UpliftModelSpec.effDefault(key, seFormModel, SE_GS);
    if (!d) return '';
    if (d.kind === 'pinned')
        return C.tf('modal.model_settings.ttl_pinned', 'Pinned');
    if (d.kind === 'no_ttl')
        return C.tf('modal.model_settings.ttl_no_ttl', 'No TTL');
    if (d.kind === 'global_ttl')
        return C.tf('modal.model_settings.ttl_global_fallback', 'Global default: {seconds}s')
            .replace('{seconds}', d.seconds);
    const val = String(d.value);
    const tag = d.kind === 'model_config'
        ? C.tf('uplift.se.eff.model_config', 'model config')
        : d.kind === 'policy_clamp'   // CW-1: value bound by the global policy.
        // NOT a cap here: a per-model value (THIS very field) wins over the
        // policy upstream (tier 1 in get_max_context_window), so what the
        // policy decides is the DEFAULT applied when the field stays empty.
        ? C.tf('uplift.se.eff.policy_clamp', 'policy default')
        : C.tf('uplift.se.eff.global_default', 'global default');
    return val + ' \u00b7 ' + tag;
}

/* The placeholder IS the effective-value display: empty input shows the
   fallback, any stored/typed value hides it (native placeholder behavior).
   On a profile tab an empty field inherits the BASE first — when the base
   has a value that is the honest placeholder; the fallback only surfaces
   when the base is empty too (same precedence the widget uses at build). */
function seEffLive(key, input) {
    // number widgets ONLY: text/checkbox inputs own their placeholder
    if (!input || input.type !== 'number') return;
    const v = seValues[key];
    if (v !== null && v !== undefined && v !== '') { input.placeholder = ''; return; }
    const bv = seBaseVals ? seBaseVals[key] : undefined;
    if (seTab() && seTab().id !== 'base' && bv != null && bv !== '') {
        input.placeholder = bv + ' (inherited)';
        return;
    }
    input.placeholder = seEffHint(key) || '(default)';
}

function seUpdateSaveBtn() {
    const b = document.getElementById('se-save'); if (!b) return;
    const rb = document.getElementById('se-restart');
    const at = seTab();
    const activeN = (at ? seTabChangeCount(at) : 0) + (seTtsIsDirty() ? 1 : 0);
    // U84: the label counts changes across ALL tabs (one press commits
    // every one of them). The active tab's own change count (dirty keys +
    // kwargs + expose/api flips — seTabChangeCount) decides the single-tab
    // wording; it also FIXED a dead end: an expose/api_name flip alone now
    // enables SAVE instead of leaving a CHANGES entry nobody could commit.
    const all = seTabs.reduce((s, t) => s + seTabChangeCount(t), 0)
        + (seTtsIsDirty() ? 1 : 0);
    // KWARGS DEAD END (user report 2026-11-02, same class as U84's flip):
    // the dirty-KEY set never carries chat-template kwargs (they live in an
    // entry list by design, R10-6), so an effort/thinking kwarg edit counted
    // in the tab total but in nothing that armed the button — SAVE stayed
    // grey and the queued change could not be committed from the tab holding
    // it. The active tab's TOTAL is what arms and labels the button.
    const multi = all > activeN;
    const shown = multi ? all : activeN;
    const onProfile = !seIsBaseTab();
    // U41 two-phase (user design): SAVE commits EVERY dirty key — live keys
    // via the sparse classic PUT, runtime keys via the uplift deferred
    // store (the classic PUT auto-unloads on their presence). It is never
    // blocked. RESTART MODEL is phase 2: push everything and reload; it is
    // offered while anything waits for a reload — deferred (saved) or dirty.
    const loaded = seModelIsLoaded();
    const pending = onProfile ? 0 : Object.keys(seDeferred).length;
    const runtimeDirty = !onProfile && loaded ? seRuntimeDirtyKeys().length : 0;
    const awaitingReload = pending + runtimeDirty;
    b.classList.toggle('queued', shown > 0);
    b.classList.toggle('restart-mode', false);
    const tabTxt = multi ? ' ALL' : (onProfile ? ' PROFILE' : '');
    b.textContent = shown
        ? ('SAVE' + tabTxt + ' (' + shown + ')')
        : (multi ? 'SAVE ALL' : (onProfile ? 'SAVE PROFILE' : 'SAVE'));
    b.title = multi
        ? C.tf('uplift.se.save_all_title',
            'Saves the base model and every profile tab with unsaved changes in one go (base first)')
        : (runtimeDirty || pending
            ? C.tf('uplift.se.save_split_title',
                'SAVE writes settings that apply live. The rest need a model reload - use RESTART MODEL.')
            : '');
    b.disabled = shown === 0;
    if (rb) {
        rb.hidden = awaitingReload === 0;
        // unloaded base tab: SAVE already stores everything, RESTART MODEL
        // additionally loads the engine with them now
        rb.textContent = (loaded ? '▶ RESTART MODEL (' : '▶ LOAD MODEL (') + awaitingReload + ')';
        rb.title = C.tf('uplift.se.restart_title',
            'Some queued settings take effect only after you reload the model');
    }
    seUpdateRailBadges();   // SPL-RAIL: badges re-derive from state
    renderEdChanges();
    refreshDivergence();
}
/* CHANGES box above the editor buttons: yaml-style key: old -> key: new,
   including inherit flips for profile tabs and the expose/api lines */
function renderEdChanges() {
    /* FE-4: line FORMAT + box come from uplift_dirty.js (shared with the
       global settings tab); the entries (inherit-snapshot orig resolution,
       expose/api flips) stay here — this editor's state model. Canonical
       rendering picks gsys's richer form (.ch-new accent half, secret old
       side '•••', new side '••• CHANGED'). */
    const box = document.getElementById('se-changes'); if (!box) return;
    const t = seTab();
    const entries = [];
    const disp = MM_GLUE.gsDisplay;
    const sec = k => MM_GLUE.SECRET_KEYS.has(k);
    if (seIsBaseTab()) {
        for (const k of t.dirty)
            entries.push({ key: k, orig: seOrig[k], cur: seValues[k], isSecret: sec(k), display: disp });
    } else {
        for (const k of t.dirty) {
            const o = SE_INHERIT_KEYS.has(k) ? seOvSnap(t)[k] : t.origVals[k];
            entries.push({ key: k, orig: o, cur: seValues[k], isSecret: sec(k), display: disp });
        }
    }
    if (!seIsBaseTab()) {
        if ((t._origExpose || false) !== !!t.expose_as_model)
            entries.unshift({ key: 'expose_as_model', orig: !!t._origExpose,
                              cur: !!t.expose_as_model, isSecret: false, display: disp });
        if ((t._origApi || '') !== (t.api_name || ''))
            entries.unshift({ key: 'api_name', orig: t._origApi, cur: t.api_name || '',
                              isSecret: false, display: disp });
    }
    if (seTts) {           // TTS-1: voice defaults ride the same CHANGES list
        for (const k of ['speaker', 'language', 'instructions'])
            if (seTts.vals[k] !== seTts.orig[k])
                entries.push({ key: 'voice_' + k, orig: seTts.orig[k] || '',
                               cur: seTts.vals[k] || '', isSecret: false,
                               display: disp });
    }
    // CHAT TEMPLATE KWARGS (user report 2026-11-02): these bypass the dirty
    // KEY set by design, so the rail never showed them either — an effort or
    // thinking kwarg edit armed nothing the user could see. One line per
    // parameter that actually moved (added, changed or removed), named the
    // way the payload names it.
    for (const l of seKwargChanges(t)) entries.push(l);
    window.UpliftDirty.renderChangesBox(box, entries, C.tf);
}
/* payload-shaped view of one tab's kwargs: {name: value} + the forced set.
   Same mapping modelspec.buildPayload applies, so the rail cannot promise a
   line the save will not write. */
function seKwargMap(entries) {
    const out = {}, forced = {};
    const S = window.UpliftModelSpec;
    for (const e of entries || []) {
        const k = S.kwargIdentity(e);
        if (!k) continue;
        out[k] = e.type === 'reasoning_effort' && e.custom ? e.customValue : e.value;
        if (e.force) forced[k] = true;
    }
    return { vals: out, forced: forced };
}
function seKwargChanges(t) {
    if (!t) return [];
    const cur = (seTab() === t && t.id === 'base') ? seValues : (t.workVals || {});
    const a = seKwargMap((t.origVals || {}).ctKwargEntries);
    const b = seKwargMap(cur.ctKwargEntries);
    const out = [];
    for (const k of [...new Set([...Object.keys(a.vals), ...Object.keys(b.vals)])].sort()) {
        const av = k in a.vals ? a.vals[k] : '', bv = k in b.vals ? b.vals[k] : '';
        const af = !!a.forced[k], bf = !!b.forced[k];
        if (String(av) === String(bv) && af === bf) continue;
        const nm = 'chat_template_kwargs.' + k + (bf ? ' (forced)' : '');
        out.push({ key: nm, orig: af ? av + ' (forced)' : av, cur: bv,
                   isSecret: false, display: MM_GLUE.gsDisplay });
    }
    return out;
}

/* ---- spec-driven settings form (parity with classic _modal_model_settings) ---- */
/* seValues holds the modelspec form state (UpliftModelSpec.buildState shape).
   Widgets write straight into seValues and re-run renderEditorFields() so the
   same conditional visibility the classic modal uses (x-show rules) applies. */
let seFormModel = null;      // the /admin/api/models entry this editor is for

/* ---- editor profile tabs -------------------------------------------------
   The editor edits a STACK of targets: the Base model settings plus one tab
   per model profile. Profile tabs hold sparse overrides: keys absent from a
   profile are INHERITED from the base at request time (server does exactly
   this: merged = base.to_dict(); merged.update(profile.settings)). The UI
   mirrors that — an empty input shows the base value as placeholder
   "value (inherited)", a filled input is an override. Only overrides are
   persisted, so changing the base never needs manual syncing. */
let seTabs = [];            // [{id:'base',dirty:Set}|{id,name,display_name,
                            //   expose_as_model,api_name,overrides:{},base?,
                            //   template?,dirty:Set}]
let seActiveTab = 'base';
let seBaseVals = null;      // base modelspec-shape state (source of inherit display)
let seBaseRaw = {};         // raw stored base settings dict (fetched in openEditor)
/* FE-6 step 4: one module store for the data that travelled on
   window globals (__seProfiles / __sePresets / __seTemplates /
   __seProfileDivergence) —
   globals were the only channel between functions 1000 lines apart.
   Exposed as Uplift.mmData (mmtemplates writes templates into it). */
const MM_DATA = {
    profiles: [],      // stored profiles of seModel (fetched in openEditor)
    presets: null,     // bundled global presets, lazily fetched + cached
    templates: MM_STATE._mmTemplates || [],     // profile-templates (renderTemplatesBox also fills)
    divergence: [],    // [{name, display_name, api_name, diff:[…]}]
    reqDivergence: [], // REQ-DIV: same shape, request-time keys
};
/* Sampling keys are inheritable on profile tabs (empty = follow base). */
const SE_INHERIT_KEYS = new Set(['temperature', 'top_p', 'top_k',
    'repetition_penalty', 'min_p', 'presence_penalty']);
function seOvSnap(t) {                       // frozen stored-override snapshot
    if (!t._ovSnap) t._ovSnap = JSON.parse(JSON.stringify(t.overrides || {}));
    return t._ovSnap;
}
function seInitSnap(t) { t._ovSnap = JSON.parse(JSON.stringify(t.overrides || {})); return t; }
function seTab() { return seTabs.find(t => t.id === seActiveTab) || seTabs[0]; }
function seIsBaseTab() { return seTab().id === 'base'; }

// ---- controls: moved to uplift_mmeditor_controls.js ----
function seBind(...a) { return _controls.seBind(...a); }
function seGate(...a) { return _controls.seGate(...a); }
function seFam(...a) { return _controls.seFam(...a); }
function seGatedDiv(...a) { return _controls.seGatedDiv(...a); }
function seRefreshGates(...a) { return _controls.seRefreshGates(...a); }
function seSection(...a) { return _controls.seSection(...a); }
function seRailHost(...a) { return _controls.seRailHost(...a); }
function seUpdateRailBadges(...a) { return _controls.seUpdateRailBadges(...a); }
function seRail(...a) { return _controls.seRail(...a); }
function seResetRail() { return _controls.seResetRail(); }
function seModelEntry(...a) { return _controls.seModelEntry(...a); }
function seIsLlmFamily(...a) { return _controls.seIsLlmFamily(...a); }
function seTypeNote(...a) { return _controls.seTypeNote(...a); }
function seReapplyMarks(...a) { return _controls.seReapplyMarks(...a); }
// ---- fields: moved to uplift_mmeditor_fields.js ----
function renderEditorFields(...a) { return _fields.renderEditorFields(...a); }
function editorNode() {
    const panel = document.createElement('div');
    panel.className = 'modal nasa editor';
    const head = document.createElement('div');
    head.className = 'editor-head';
    head.textContent = (seFormModel && seFormModel.model_alias ? seFormModel.model_alias + ' \u2192 ' : '')
        + seModel + (seFormModel && seFormModel._missing ? '  (missing — stored settings only)' : '');
    const tabsRow = document.createElement('div');
    tabsRow.className = 'se-tabs';
    // F-013: profile/template management rows need their own container —
    // seRenderTabs() wipes .se-tabs on every tab switch and used to erase them.
    const profsRow = document.createElement('div');
    profsRow.className = 'se-profs';
    const scroll = document.createElement('div');
    scroll.className = 'editor-scroll';
    const fields = document.createElement('div');
    fields.id = 'se-fields';
    scroll.append(fields);
    const bar = document.createElement('div');
    bar.className = 'editor-bar';
    // CHANGES lives to the RIGHT of the form, not below it: when changes are
    // queued the panel widens and the box appears as a side rail
    const bodyRow = document.createElement('div');
    bodyRow.className = 'editor-body';
    // SPL-RAIL: vertical section tabs, a column left of the form (classic
    // #4415's settings-rail pattern in uplift shape); built once per editor
    const nav = document.createElement('nav');
    nav.className = 'se-rail'; nav.hidden = true;
    const changes = document.createElement('div');
    changes.id = 'se-changes'; changes.className = 'changelist ed'; changes.hidden = true;
    bodyRow.append(nav, scroll, changes);
    const save = document.createElement('button');
    save.className = 'se-btn'; save.textContent = C.tf('modal.model_settings.save', 'Save'); save.id = 'se-save';
    // item 3: separate honest reload action — hidden until runtime-signature
    // settings are actually queued on the base tab of a loaded model
    const restart = document.createElement('button');
    restart.className = 'se-btn restart'; restart.id = 'se-restart';
    restart.hidden = true;
    restart.onclick = () => restartModel();
    const close = document.createElement('button');
    close.className = 'se-btn'; close.textContent = C.tf('modal.model_settings.actions.close', 'Close'); close.id = 'se-cancel';
    const msg = document.createElement('span');
    msg.className = 'stat-sub'; msg.id = 'se-msg';
    bar.append(save, restart, close, msg);
    panel.append(head, tabsRow, profsRow, bodyRow, bar);
    save.onclick = saveEditor;
    close.onclick = () => closeEditor();
    return panel;
}
/* ---- TTS-1: per-model voice defaults INSIDE the shared editor ----------
   The TEXT TO SPEECH tab's SETTINGS button and the manager's EDIT open the
   SAME editor (openEditor), so these fields exist in exactly one place.
   Honest by construction: the section renders only for audio_tts models
   whose CAPABILITIES PROBE proves the support (Qwen3-TTS checkpoints
   declare tts_model_type/size + spk_id in config.json — never guessed
   from names); every other engine sees NOTHING (silent-absence doctrine).
   What is set here is applied by uplift's OWN speech paths (stored-voice
   synthesis, the /uplift/v1 standard route, chat read-aloud) as
   request > voice > model-default per field; vanilla /v1 semantics are
   untouched. Storage is the uplift voice store (tts_defaults map), not
   classic model settings — a dirty TTS block counts like any other change
   and commits through POST /voices/tts/defaults inside the same SAVE. */
let seTts = null;             // {host, vals, orig, fields} | null
let seTtsGen = 0;             // editor-instance token (async attach race)
const TTS_EMPTY = { speaker: '', language: '', instructions: '' };

function seTtsIsDirty() {
    return !!seTts && JSON.stringify(seTts.vals) !== JSON.stringify(seTts.orig);
}

async function seCommitTts() {
    // the whole 3-key entry is (re)written: a control this model cannot
    // show keeps orig == vals, so it can never be dirtied by accident
    const d = await D.postJson(`${API}/uplift/api/voices/tts/defaults`,
        Object.assign({ model: seModel }, seTts.vals));
    const stored = (d && d.defaults && d.defaults[seModel]) || {};
    seTts.orig = Object.assign({}, TTS_EMPTY, stored);
}

function seTtsField(body, labelText, ctl) {
    const row = document.createElement('label');
    row.className = 'se-row';
    const cap = document.createElement('span');
    cap.textContent = labelText;
    row.append(cap, ctl);
    body.append(row);
    return row;
}

async function seTtsAttach(panel) {
    seTts = null;
    const gen = ++seTtsGen;
    const m = seFormModel || {};
    if ((m.engine_type || m.model_type) !== 'audio_tts') return;
    const model = seModel;
    // caps: reuse the voices-page probe cache when that module is loaded,
    // fetch directly otherwise (the editor may open before the Voices
    // page ever rendered); both answer the same shape
    let caps = null;
    try {
        caps = window.Uplift && window.Uplift.capsFor
            ? await window.Uplift.capsFor(model)
            : await MM_GLUE.fetchJson(`${API}/uplift/api/voices/capabilities`
                + `?model=${encodeURIComponent(model)}`);
    } catch (_) { return; }
    if (gen !== seTtsGen || !caps || !caps.qwen3) return;   // stale / silent
    let defaults = {};
    try {
        const d = await MM_GLUE.fetchJson(`${API}/uplift/api/voices/tts/defaults`);
        defaults = (d && d.defaults) || {};
    } catch (_) { defaults = {}; }
    if (gen !== seTtsGen || seModel !== model) return;
    const cur = Object.assign({}, TTS_EMPTY, defaults[model] || {});
    const vals = Object.assign({}, TTS_EMPTY, cur);

    const box = document.createElement('div');
    box.className = 'se-box se-tts';
    const h = document.createElement('h5');
    h.className = 'se-section';
    h.textContent = C.tf('uplift.voices.tts_section', 'TTS voice defaults');
    const body = document.createElement('div');
    body.className = 'se-box-body';
    const note = document.createElement('div');
    note.className = 'se-typenote';
    note.textContent = C.tf('uplift.voices.tts_section_note',
        'Applies to all read-aloud and voice output from this model, unless a voice or request overrides it.');
    body.append(note);
    box.append(h, body);
    const touch = () => seUpdateSaveBtn();
    if (caps.type === 'custom_voice' && (caps.speakers || []).length) {
        const sel = document.createElement('select');
        const o0 = document.createElement('option');
        o0.value = '';
        o0.textContent = C.tf('uplift.voices.tts_no_default',
            'No default (each request decides)');
        sel.append(o0);
        for (const s of caps.speakers) {
            const o = document.createElement('option');
            o.value = s; o.textContent = s;
            sel.append(o);
        }
        sel.value = vals.speaker = cur.speaker || '';
        sel.onchange = () => { vals.speaker = sel.value; touch(); };
        seTtsField(body, C.tf('uplift.voices.speaker', 'Speaker'), sel);
    }
    if ((caps.languages || []).length) {
        const dl = document.createElement('datalist');
        dl.id = 'se-tts-lang-dl';
        for (const l of caps.languages) {
            const o = document.createElement('option'); o.value = l; dl.append(o);
        }
        const inp = document.createElement('input');
        inp.type = 'text'; inp.setAttribute('list', 'se-tts-lang-dl');
        inp.autocomplete = 'off';
        inp.placeholder = C.tf('uplift.voices.lang_auto', 'Auto (adaptive)');
        inp.value = vals.language = cur.language || '';
        inp.oninput = () => { vals.language = inp.value; touch(); };
        const wrap = document.createElement('span');
        wrap.append(inp, dl);
        seTtsField(body, C.tf('uplift.voices.language', 'Language'), wrap);
    }
    if (caps.instruct) {
        const ta = document.createElement('textarea');
        ta.rows = 2;
        ta.placeholder = C.tf('uplift.voices.instruct_ph',
            'e.g. Very happy. - tone, emotion, speaking rate in plain words');
        ta.value = vals.instructions = cur.instructions || '';
        ta.oninput = () => { vals.instructions = ta.value; touch(); };
        seTtsField(body, C.tf('uplift.voices.instruct', 'Instruct'), ta);
    }
    const orig = JSON.parse(JSON.stringify(vals));
    seTts = { host: box, vals, orig,
        labels: { speaker: 'speaker', language: 'language',
                  instructions: 'instruction' } };
    const scroll = panel.querySelector('.editor-scroll');
    if (!scroll) { seTts = null; return; }
    scroll.append(box);
    box.hidden = !seIsBaseTab();
}
/* ---- TTS-2: the editor's CUSTOM VOICES block ---------------------------
   The manager's EDIT SETTINGS presents the stored voices cloned on THIS
   model. Read-only list + EDIT: the click closes the editor and hands the
   voice to the voices page's own edit form (window.Uplift.voices.openVoices
   with the voice id) — one voice form in the app, zero duplication here.
   Silent-absence doctrine as with seTtsAttach: no rows, no box. Base tab
   only: voices belong to the model, not to a profile. */
let seVoicesGen = 0;              // editor-instance token (async attach race)
let seVoicesBox = null;

async function seVoicesAttach(panel) {
    const gen = ++seVoicesGen;
    seVoicesBox = null;
    const model = seModel;
    let d = null;
    try {
        d = await MM_GLUE.fetchJson(`${API}/uplift/api/voices`);
    } catch (_) { return; }        // a dead store keeps the form untouched
    if (gen !== seVoicesGen || seModel !== model) return;   // stale editor
    const own = ((d && d.voices) || []).filter(v =>
        String((v && v.model) || '') === model
        && String(v.model || '').indexOf('say:') !== 0);
    if (!own.length) return;
    const box = document.createElement('div');
    box.className = 'se-box se-voices';
    const h = document.createElement('h5');
    h.className = 'se-section';
    h.textContent = C.tf('uplift.voices.editor_title',
        'Custom voices on this model');
    const body = document.createElement('div');
    body.className = 'se-box-body';
    const note = document.createElement('div');
    note.className = 'se-typenote';
    note.textContent = C.tf('uplift.voices.editor_hint',
        'EDIT closes this dialog and opens the voice in TTS & Voices, '
        + 'where its reference clip, transcript and settings live.');
    body.append(note);
    for (const v of own) {
        const edit = document.createElement('button');
        edit.type = 'button'; edit.className = 'se-btn';
        edit.textContent = C.tf('uplift.voices.edit', 'EDIT');
        edit.onclick = () => {
            closeEditor();
            const go = () => window.Uplift.voices.openVoices(
                'clone', model, v.id);
            if (window.Uplift.voices) go();
            else D.loadScript('./uplift_voices.js')
                .then(go, () => MM_GLUE.toast(C.t('uplift.toast.failed',
                    { msg: 'voices page unavailable' }), 'error'));
        };
        seTtsField(body, String(v.name || v.id || ''), edit);
    }
    box.append(h, body);
    const scroll = panel.querySelector('.editor-scroll');
    if (!scroll) return;
    scroll.append(box);
    seVoicesBox = box;
    box.hidden = !seIsBaseTab();
}
/* U2: roomy grammar editing pop-out over the model editor. OK copies the
   text back into the small textarea through its own 'input' event, so the
   bound listener does dirty-marking / override bookkeeping exactly as if
   the user typed it there. Cancel discards the draft. */
function openGrammarPop(srcTa, btn) {
    const existing = document.querySelector('.grammar-pop-overlay');
    if (existing) existing.remove();
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay grammar-pop-overlay';
    overlay.style.zIndex = '90';                 // above the editor modal (70)
    const panel = document.createElement('div');
    panel.className = 'modal nasa grammar-pop';
    const head = document.createElement('div');
    head.className = 'editor-head';
    head.textContent = C.tf('uplift.ui.guided_grammar', 'GUIDED GRAMMAR - ') + seModel;
    const ta = document.createElement('textarea');
    ta.value = srcTa.value;
    ta.spellcheck = false;
    const bar = document.createElement('div');
    bar.className = 'editor-bar';
    const ok = document.createElement('button');
    ok.className = 'se-btn'; ok.textContent = 'OK';
    const cancel = document.createElement('button');
    cancel.className = 'se-btn'; cancel.textContent = C.tf('uplift.layout.cancel', 'Cancel');
    const stat = document.createElement('span'); stat.className = 'stat-sub';
    const count = () => { stat.textContent = ta.value.split('\n').length + ' lines · '
                                   + ta.value.length + ' chars'; };
    ta.addEventListener('input', count); count();
    ok.onclick = () => {
        srcTa.value = ta.value;
        srcTa.dispatchEvent(new Event('input', { bubbles: true }));
        overlay.remove();
    };
    cancel.onclick = () => overlay.remove();
    bar.append(ok, cancel, stat);
    panel.append(head, ta, bar);
    overlay.append(panel);
    // Escape is handled by the global modal handler (uplift_state.js)
    document.body.append(overlay);
    ta.focus();
}
function closeEditor() {
    if (seModel) CHIPS.clearProfileCache(seModel);   // tree must show new profiles
    seTts = null; seTtsGen++;   // TTS-1: a stale probe must not attach here
    seVoicesBox = null; seVoicesGen++;   // TTS-2: same token rule for voices
    seModel = null; seFormModel = null;
    seResetRail();
    renderModelAdmin(); // rows were frozen while the editor was open
    document.querySelectorAll('.editor-overlay').forEach(n => n.remove());
    document.querySelectorAll('.row-editor').forEach(n => n.remove());
    document.querySelectorAll('.urow.expanded').forEach(r => r.classList.remove('expanded'));
    const fb = $('model-editor-fallback');
    if (fb) { fb.hidden = true; fb.querySelector('.row-editor')?.remove(); }
}
async function openEditor(model, profileName, templateName) {
    closeEditor();
    if (templateName) { return openTemplateEditor(templateName); }
    seModel = model;
    seWantProfile = profileName || null;   // alias/profile EDIT lands on that tab
    await loadGrammarParsers().catch(() => {});   // R10-7: fill the reasoning-parser list (classic does the same)
    // SYNC-1 run 29 (upstream f50cd819 #5449): the LoRA picker is per model, so
    // classic also fetches it as part of opening the modal (dashboard.js:3122).
    await loadLoraAdapters(model).catch(() => {});
    let row = [...document.querySelectorAll('#model-admin .urow:not(.head)')]
        .find(r => r.dataset.mid === model);
    if (!row) { await renderModelAdmin(true);
        row = [...document.querySelectorAll('#model-admin .urow:not(.head)')]
            .find(r => r.dataset.mid === model); }
    let settings = {}, entry = null;
    try {
        const d = await MM_GLUE.fetchJson(`${API}/admin/api/models/${encodeURIComponent(model)}/settings`);
        settings = d.settings || {};
    } catch (_) { settings = {}; }
    try {
        const list = MM_STATE.adminModels.length ? MM_STATE.adminModels
            : (await MM_GLUE.fetchJson(`${API}/admin/api/models`)).models;
        entry = list.find(x => x.id === model) || null;
    } catch (_) { entry = null; }
    seFormModel = entry || { id: model, _missing: !entry };
    seBaseRaw = JSON.parse(JSON.stringify(settings));
    // EFF-1: one global-settings read per editor open feeds the
    // dim effective-value placeholders (cheap, cache-busted on model change)
    if (SE_GS_FOR !== model) { SE_GS_FOR = model; await seLoadGs(); }
    // U41 phase-1 survivors: settings already stored but not yet applied by
    // a reload. They are SAVED, so they seed the form baseline (not dirty)
    // and get an amber pending-restart mark until phase 2 consumes them.
    await seLoadDeferred(model);
    seValues = window.UpliftModelSpec.buildState(seFormModel,
        Object.assign({}, settings, seDeferred));
    seOrig = JSON.parse(JSON.stringify(seValues));
    seBaseVals = JSON.parse(JSON.stringify(seValues));
    seTabs = [{ id: 'base', dirty: new Set(), origVals: JSON.parse(JSON.stringify(seOrig)) }];
    seResetRail();   // SPL-RAIL: fresh editor, fresh tab state
    seActiveTab = 'base';
    window.__seDeferred = () => seDeferred;   // debug handle (__upLayout pattern)
    // is_hidden/is_favorite/is_default/pinned are toggled from the models ROW
    // (classic _models.html), never in the settings modal — parity: not here.
    // popup modal, not an inline accordion: stable size for long forms
    const panel = editorNode();
    // UP-20 (1,2): classic's title-bar snapshot actions
    // (_modal_model_settings.html:24-30): reset / optimal / recipe. Model
    // rows only — openTemplateEditor never reaches this line.
    panel.querySelector('.editor-head').append(seSnapshotActions());
    renderEditorFields(panel.querySelector('#se-fields'));
    seTtsAttach(panel).then(() => seVoicesAttach(panel));
    // TTS-1: silent unless this is a probed TTS model; TTS-2 chained AFTER
    // it so the CUSTOM VOICES box always lands below the voice defaults —
    // two racing async appends would shuffle with every warm cache flip
    seLoadProfiles(model, panel.querySelector('.se-profs')).then(() => {
        // item 2: existing profiles are prominent top tabs, each showing
        // that profile's merged values (item 1: values are visible)
        for (const p of (MM_DATA.profiles || [])) seAddProfileTab(p);
        refreshDivergence();
        seRenderTabs(panel);
        // alias/profile EDIT button: land directly on that profile's tab
        if (seWantProfile) { const w = seWantProfile; seWantProfile = null;
                             seOpenProfileTab(panel, w); }
    });
    panel._reRender = () => {
        renderEditorFields(panel.querySelector('#se-fields'));
        seMarkPendingRows();
        seRenderTabs(panel);
        seUpdateSaveBtn();
    };
    if (!row) $('se-msg') && ($('se-msg').textContent = C.tf('uplift.se.not_listed', 'Model {model} not listed').replace('{model}', model));
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay editor-overlay';
    overlay.append(panel);
    document.body.append(overlay);
    // deferred settings surface only once the panel lives in the document
    // (seMarkPendingRows locates it via document.querySelector)
    seMarkPendingRows();
    seUpdateSaveBtn();   // deferred-only reopen: RESTART must already show
    panel.tabIndex = -1;
    panel.focus();
    // Escape is handled globally (uplift_state.js); closeEditor does the
    // teardown (row unfreeze, editor removal) the old local listener did.
    overlay.__upliftModalClose = closeEditor;
}

// ---- profiles/templates/tabs: moved to uplift_mmeditor_profiles.js ----
function openTemplateEditor(...a) { return _profiles.openTemplateEditor(...a); }
function seRenderTabs(...a) { return _profiles.seRenderTabs(...a); }
function seCaptureTab() {
    // pull live widget values into the active tab before switching
    const t = seTab(); if (!t) return;
    if (t.id === 'base') { t.workVals = Object.assign({}, seValues); return; }
    t.workVals = Object.assign({}, seValues);
    for (const k of Object.keys(seValues)) {
        if (seValues[k] === undefined) delete t.workVals[k];
    }
    // overrides = keys whose value differs from base. R10-6: ctKwargEntries
    // and model_alias are UI/internal fields, never real profile settings —
    // persisting them corrupts the kwargs editor after a tab switch.
    const ov = {};
    for (const [k, v] of Object.entries(t.workVals)) {
        if (k === 'ctKwargEntries' || k === 'model_alias') continue;
        if (JSON.stringify(v) !== JSON.stringify(seBaseVals[k])) ov[k] = v;
    }
    // keep overrides that were captured but reverted-to-inherit out
    for (const k of Object.keys(t.overrides)) if (!(k in ov)) delete t.overrides[k];
    t.overrides = Object.assign({}, t.overrides, ov);
    seNormalizeKwargs(t.overrides);
}
/* ---- item 4: moved to uplift_mmeditor_divergence.js ---- */
function refreshDivergence(...a) { return _divergence.refreshDivergence(...a); }
function seNormalizeKwargs(vals) {
    // R10-6: raw settings payloads (profiles/templates) carry
    // chat_template_kwargs + forced_ct_kwargs; the editor works on the
    // modelspec ctKwargEntries shape. Convert so kwargs render editable;
    // when entries already exist, drop the raw twins so a save can't write
    // a stale chat_template_kwargs alongside the edited entries.
    if (!vals) return;
    const hasRaw = vals.chat_template_kwargs || vals.forced_ct_kwargs;
    if (vals.ctKwargEntries && vals.ctKwargEntries.length && !hasRaw) return;
    if (!hasRaw) return;
    // CT-1: raw kwargs present: they win over entries built from base;
    // base entries for keys the raw payload doesn't mention are kept —
    // merged BY IDENTITY (modelspec.mergeRawKwargs). The old filter used
    // `!(e.key in raw)`, but typed rows have no e.key, so the base
    // reasoning_effort/enable_thinking row always survived the merge on
    // top of its rebuilt twin: duplicated kwargs rows in the editor.
    // (After the first kwargs render, seSyncKwEntries has removed the raw
    // twins from workVals, so re-renders keep the user's edited entries.)
    vals.ctKwargEntries = window.UpliftModelSpec.mergeRawKwargs(
        vals.chat_template_kwargs || {}, vals.forced_ct_kwargs,
        vals.ctKwargEntries || [], false);
    delete vals.chat_template_kwargs;
    delete vals.forced_ct_kwargs;
}
function seRestoreTab(t) {
    seValues = Object.assign({}, seBaseVals, JSON.parse(JSON.stringify(t.workVals || t.overrides || {})));
    seNormalizeKwargs(seValues);
}
function seNextAutoName(...a) { return _profiles.seNextAutoName(...a); }
function seNewProfile(...a) { return _profiles.seNewProfile(...a); }
function seAddProfileTab(p) {
    // Build (once) a working tab for a stored profile. Tab click shows the
    // profile's merged values; saving PUTs to /profiles/<name>, never POSTs.
    let t = seTabs.find(z => z.profileId === p.name || z.name === p.name);
    if (t) return t;
    const ov = JSON.parse(JSON.stringify(p.settings || {}));
    // ALIAS-DIRTY fix: seed BOTH maps through the exact normalization the
    // first render performs (R10-6 raw chat_template_kwargs -> entries).
    // Seeding raw left origVals un-normalized, so merely VISITING a profile
    // that stores its own kwargs re-derived workVals entries and the
    // ctKwargEntries compare in seTabChangeCount counted a change the user
    // never made — SAVE ALL then committed every visited profile.
    const seedW = Object.assign({}, seBaseVals, JSON.parse(JSON.stringify(ov)));
    const seedO = Object.assign({}, seBaseVals, JSON.parse(JSON.stringify(ov)));
    seNormalizeKwargs(seedW); seNormalizeKwargs(seedO);
    t = seInitSnap({ id: 'prof' + Date.now() + Math.random().toString(36).slice(2, 5),
        name: p.name,
        display_name: p.display_name || p.name,
        expose_as_model: !!p.expose_as_model, api_name: p.api_name || '',
        profileId: p.name, overrides: ov,
        workVals: seedW, origVals: seedO,
        dirty: new Set(), _origExpose: !!p.expose_as_model, _origApi: p.api_name || '' });
    seTabs.push(t);
    return t;
}
function seOpenProfileTab(...a) { return _profiles.seOpenProfileTab(...a); }
function seLoadProfiles(...a) { return _profiles.seLoadProfiles(...a); }
// ---- apply: moved to uplift_mmeditor_apply.js ----
const PARTS = (typeof module !== 'undefined' && module.exports)
    ? {
        controls: require('./uplift_mmeditor_controls.js'),
        fields: require('./uplift_mmeditor_fields.js'),
        divergence: require('./uplift_mmeditor_divergence.js'),
        profiles: require('./uplift_mmeditor_profiles.js'),
        apply: require('./uplift_mmeditor_apply.js'),
    }
    : (window.UpliftEditorParts || {});

const CORE = {
    C, D, S, $, API, MM_GLUE, MM_STATE, CHIPS, MM_TABLE, MM_TPL, MM_DATA,
    SE_INHERIT_KEYS, SE_LEGACY_TWINS,
    get seModel() { return seModel; },
    set seModel(v) { seModel = v; },
    get seValues() { return seValues; },
    set seValues(v) { seValues = v; },
    get seOrig() { return seOrig; },
    set seOrig(v) { seOrig = v; },
    get seWantProfile() { return seWantProfile; },
    set seWantProfile(v) { seWantProfile = v; },
    get seReloadAfterApply() { return seReloadAfterApply; },
    set seReloadAfterApply(v) { seReloadAfterApply = v; },
    get seDeferred() { return seDeferred; },
    set seDeferred(v) { seDeferred = v; },
    get SE_GS() { return SE_GS; },
    get GRAMMAR_PARSERS() { return GRAMMAR_PARSERS; },
    get seFormModel() { return seFormModel; },
    set seFormModel(v) { seFormModel = v; },
    get seTabs() { return seTabs; },
    set seTabs(v) { seTabs = v; },
    get seActiveTab() { return seActiveTab; },
    set seActiveTab(v) { seActiveTab = v; },
    get seBaseVals() { return seBaseVals; },
    set seBaseVals(v) { seBaseVals = v; },
    get seBaseRaw() { return seBaseRaw; },
    openEditor: (...a) => openEditor(...a),
    closeEditor: (...a) => closeEditor(...a),
    editorNode: (...a) => editorNode(...a),
    renderEditorFields: (...a) => renderEditorFields(...a),
    seCaptureTab: (...a) => seCaptureTab(...a),
    seRenderTabs: (...a) => seRenderTabs(...a),
    seUpdateSaveBtn: (...a) => seUpdateSaveBtn(...a),
    refreshDivergence: (...a) => refreshDivergence(...a),
    seBind: (...a) => seBind(...a),
    seGate: (...a) => seGate(...a),
    seFam: (...a) => seFam(...a),
    seGatedDiv: (...a) => seGatedDiv(...a),
    seRefreshGates: (...a) => seRefreshGates(...a),
    seSection: (...a) => seSection(...a),
    seRail: (...a) => seRail(...a),
    seRailHost: (...a) => seRailHost(...a),
    seResetRail: (...a) => seResetRail(...a),
    seUpdateRailBadges: (...a) => seUpdateRailBadges(...a),
    seModelEntry: (...a) => seModelEntry(...a),
    seIsLlmFamily: (...a) => seIsLlmFamily(...a),
    seTypeNote: (...a) => seTypeNote(...a),
    seReapplyMarks: (...a) => seReapplyMarks(...a),
    seDirtyKeys: (...a) => seDirtyKeys(...a),
    seEffHint: (...a) => seEffHint(...a),
    seEffLive: (...a) => seEffLive(...a),
    seIsBaseTab: (...a) => seIsBaseTab(...a),
    seIsRuntimeKey: (...a) => seIsRuntimeKey(...a),
    seMarkPendingRows: (...a) => seMarkPendingRows(...a),
    seOvSnap: (...a) => seOvSnap(...a),
    seInitSnap: (...a) => seInitSnap(...a),
    seTab: (...a) => seTab(...a),
    seBaseEditKeys: (...a) => seBaseEditKeys(...a),
    seRestoreTab: (...a) => seRestoreTab(...a),
    seNormalizeKwargs: (...a) => seNormalizeKwargs(...a),
    seAddProfileTab: (...a) => seAddProfileTab(...a),
    seTabChangeCount: (...a) => seTabChangeCount(...a),
    seProfileSettingsFrom: (...a) => seProfileSettingsFrom(...a),
    seSavedText: (...a) => seSavedText(...a),
    seErrorText: (...a) => seErrorText(...a),
    seLoraAdapters: (...a) => seLoraAdapters(...a),
    openGrammarPop: (...a) => openGrammarPop(...a),
    seGenDefaultsBtn: (...a) => _apply.seGenDefaultsBtn(...a),
};

const _controls = PARTS.controls(CORE);
const _fields = PARTS.fields(CORE);
const _divergence = PARTS.divergence(CORE);
const _profiles = PARTS.profiles(CORE);
const _apply = PARTS.apply(CORE);
function seGenDefaultsBtn(...a) { return _apply.seGenDefaultsBtn(...a); }
function seSnapshotActions(...a) { return _apply.seSnapshotActions(...a); }
function closeSettingsApply(...a) { return _apply.closeSettingsApply(...a); }
// ---- UP-30 profiles: moved to uplift_mmeditor_profiles.js ----
function seCommitSaved(t0, deferredKeys) {
    const kwChanged = JSON.stringify(seValues.ctKwargEntries || [])
        !== JSON.stringify((t0 && t0.origVals || {}).ctKwargEntries || []);
    for (const k of [...(t0 ? t0.dirty : seDirtyKeys())]) {
        seOrig[k] = seValues[k];
        seBaseVals[k] = seValues[k];
    }
    if (kwChanged) {
        seOrig.ctKwargEntries = seValues.ctKwargEntries;
        seBaseVals.ctKwargEntries = seValues.ctKwargEntries;
    }
    if (t0) { t0.dirty.clear(); t0.origVals = Object.assign({}, seBaseVals); }
    for (const el of document.querySelectorAll('#se-fields .se-row.dirty'))
        el.classList.remove('dirty');
    for (const k of (deferredKeys || [])) {
        const row = document.querySelector(`#se-fields [data-key="${k}"]`);
        if (row) row.classList.add('pending-restart');
    }
}

/* Pending-restart surfacing (U41): rows holding a deferred value get an
   amber .pending-restart tint plus a banner that names the wait and offers
   DISCARD (drop the stored values, back to what the engine runs). */
function seMarkPendingRows() {
    for (const el of document.querySelectorAll('#se-fields .se-row.pending-restart'))
        el.classList.remove('pending-restart');
    const panel = document.querySelector('.modal.editor');
    if (!panel) return;
    const keys = Object.keys(seDeferred);
    for (const k of keys) {
        const row = document.querySelector(`#se-fields [data-key="${k}"]`);
        if (row) row.classList.add('pending-restart');
    }
    let host = panel.querySelector('.se-pending');
    const fields = panel.querySelector('#se-fields');
    if (!fields) return;
    if (!keys.length) { if (host) host.remove(); return; }
    if (!host) {
        host = document.createElement('div');
        host.className = 'se-pending';   // NOT .se-divergence: that banner's
        fields.prepend(host);            // renderer would steal and remove it
    }
    host.textContent = '';
    const line = document.createElement('div');
    line.textContent = C.tf('uplift.se.pending.banner',
        'PENDING RESTART - {n} saved setting(s) apply the next time the model reloads').replace('{n}', keys.length);
    const discard = document.createElement('button');
    discard.type = 'button';
    discard.className = 'se-btn tiny';
    discard.textContent = C.tf('uplift.se.pending.discard', 'DISCARD');
    discard.onclick = async () => {
        // revert each deferred key to the classic-store value (seOrig was
        // seeded WITH the deferred values, so consult seBaseRaw instead)
        const baseState = window.UpliftModelSpec.buildState(seFormModel, seBaseRaw);
        for (const k of keys) {
            if (k in baseState) seValues[k] = baseState[k];
            const t0 = seTabs.find(z => z.id === 'base');
            if (t0) { delete t0.origVals[k]; }
            delete seOrig[k]; delete seBaseVals[k];
        }
        await seClearDeferred(seModel);
        renderEditorFields(fields);
        seUpdateSaveBtn();
    };
    line.append(discard);
    host.append(line);
}

/* U84 (user 2026-10-12): one SAVE commits EVERY dirty tab — base and the
   profiles edited in the same session. Tab change accounting: the dirty
   set (widgets) plus the chat-template kwargs list (bypasses the dirty set
   everywhere — R10-6 design) plus the expose/api_name flips on profiles
   (the CHANGES box already counts them; the button used to ignore them, a
   dead end). Order is load-bearing: the base goes FIRST — profile
   overrides are a sparse diff against seBaseVals, and seCommitSaved
   advances those; committing profiles later makes values that just became
   equal to the base drop out as pure inheritance. Partial failure stays
   honest: tabs commit independently, a failed tab keeps its dirty state
   and its reason in the summary (no blanket success). */
function seTabChangeCount(t) {
    let n = t.dirty.size;
    // live kwargs: for the ACTIVE base tab seValues is the live state (its
    // workVals copy only refreshes on capture); every other tab owns a live
    // workVals reference (seSyncKwEntries + in-place entry mutation share it)
    const cur = (seTab() === t && t.id === 'base') ? seValues : (t.workVals || {});
    if (JSON.stringify(cur.ctKwargEntries || []) !==
        JSON.stringify((t.origVals || {}).ctKwargEntries || [])) n++;
    if (t.id !== 'base') {
        if ((t._origExpose || false) !== !!t.expose_as_model) n++;
        if ((t._origApi || '') !== (t.api_name || '')) n++;
    }
    return n;
}
function seTabHasChanges(t) { return seTabChangeCount(t) > 0; }
function seTabLabel(t) { return t.id === 'base' ? 'BASE' : (t.display_name || t.name || t.id); }
function seActivateTab(panel, t) {
    // the tab-click activation, shared with the U84 save loop so a
    // not-currently-shown tab can be committed through the very same
    // globals the single-tab flows expect
    seCaptureTab();
    seActiveTab = t.id;
    if (t.id !== 'base') seRestoreTab(t);
    else { seValues = Object.assign({}, t.workVals || seBaseVals);
           seOrig = t.origVals || seOrig; }
    renderEditorFields(document.getElementById('se-fields'));
    // TTS-1: voice defaults are model-wide (base scope) — the block rides
    // the base tab only; its dirty state still commits from any tab
    if (seTts && seTts.host) seTts.host.hidden = t.id !== 'base';
    // TTS-2: same base-only rule for the custom-voices block
    if (seVoicesBox) seVoicesBox.hidden = t.id !== 'base';
    seRenderTabs(panel); seUpdateSaveBtn();
}
async function commitBaseTab(panel, msg) {
    // the ACTIVE tab must be the base (seActivateTab) — this is the old
    // saveEditor body, minus the close decision (the orchestrator owns it)
    const errors = window.UpliftModelSpec.validate(seValues, seModelEntry());
    if (errors.length) {
        msg.textContent = errors[0];
        MM_GLUE.toast(errors[0]);
        return { ok: false, validation: true, error: errors[0] };
    }
    const full = window.UpliftModelSpec.buildPayload(seValues, seFormModel);
    // boolean management flags ride the same PUT (real API accepts them too)
    if ('is_hidden' in seValues) full.is_hidden = !!seValues.is_hidden;
    if ('is_favorite' in seValues) full.is_favorite = !!seValues.is_favorite;
    // item 3: the server auto-unloads a loaded engine whenever a reload-key
    // is PRESENT in the PUT payload — the old full-payload save therefore
    // reloaded the model even for sampling tweaks. SAVE-now sends only the
    // dirty keys that apply live (sparse PUT; the server treats "not sent"
    // as "don't touch"). Runtime keys stay queued for RESTART MODEL.
    const loaded = seModelIsLoaded();
    const t0 = seTabs.find(z => z.id === 'base');
    const achvOld = t0 && t0.origVals ? Object.assign({}, t0.origVals) : null;
    const announce = () => {
        try {
            const AC = window.Uplift && window.Uplift.achv;
            if (AC && achvOld) AC.announce(AC.modelSavedReaction(achvOld, seValues));
        } catch (_) { /* a verdict must never break the save */ }
    };
    // UP-18 (10): classic reads the PUT verdict (dashboard.js:3388-3398) —
    // the server knows whether the engine auto-reloaded, unloaded, deferred,
    // or still needs a manual restart. Uplift's own reload guess stays for
    // the deferred-store flow; this surfaces the SERVER truth when it answers.
    const seReloadVerdict = (data) => {
        if (!data || !data.requires_reload) return;
        MM_GLUE.toast(data.auto_reloaded
            ? C.tf('js.info.model_settings_auto_reloaded',
                   'Model reloaded automatically to apply the new settings.')
            : data.auto_unloaded
            ? C.tf('js.info.model_settings_auto_unloaded',
                   'Model was unloaded to apply the new settings; it loads with them next time.')
            : data.reload_deferred
            ? C.tf('js.info.model_settings_reload_deferred',
                   'Reload deferred — the new settings apply when the model restarts.')
            : C.tf('js.info.model_type_reload_required',
                   'Restart the model to apply the new settings.'), 'info');
    };
    let payload = full, reloadStep = false;
    if (loaded) {
        const plain = sePlainDirtyKeys();
        const runtime = seRuntimeDirtyKeys();
        // dirty state keys -> the payload keys they own (some are derived)
        const KEY_MAP = SE_KEY_MAP;
        payload = {};
        for (const k of plain) {
            for (const pk of (KEY_MAP[k] || [k])) if (pk in full) payload[pk] = full[pk];
        }
        // chat-template kwargs bypass the dirty set (entries list) — include
        // them whenever they differ from the tab's saved baseline
        const kwNow = JSON.stringify(seValues.ctKwargEntries || []);
        const kwWas = JSON.stringify((t0 && t0.origVals || {}).ctKwargEntries || []);
        if (kwNow !== kwWas) {
            payload.chat_template_kwargs = full.chat_template_kwargs;
            payload.forced_ct_kwargs = full.forced_ct_kwargs;
        }
        // U41 phase 1 (user design): runtime keys are STORED too, never
        // blocked — they go to the uplift deferred-settings store and apply
        // on phase 2 (RESTART MODEL). Only keys dirty NOW are written, so a
        // previously-deferred value survives an unrelated later save.
        const deferAdd = {};
        if (runtime.length) {
            const ks = seDeferKeys();
            for (const k of runtime) {
                const pk = (KEY_MAP[k] || [k]).find(x => ks.has(x)) || k;
                if (pk in full) deferAdd[pk] = full[pk];
            }
        }
        const deferred = Object.keys(deferAdd).length
            ? Object.assign({}, seDeferred, deferAdd) : seDeferred;
        reloadStep = Object.keys(deferred).length > 0;
        // live keys ride the sparse classic PUT (empty payload = nothing
        // live changed; skip it so we never touch the engine path)
        if (Object.keys(payload).length)
            seReloadVerdict(await MM_GLUE.putModelSettings(seModel, payload));
        if (Object.keys(deferAdd).length) await sePersistDeferred(seModel, deferred);
        else seDeferred = deferred;
        // the classic store now holds the live keys: keep the raw base
        // (divergence merge baseline for profiles) honest — DIV-3
        Object.assign(seBaseRaw, JSON.parse(JSON.stringify(payload)));
        // mark every committed key saved (baseline moves to current), so
        // the deferred set no longer reads as dirty-but-unsaved
        seCommitSaved(t0, Object.keys(deferAdd));
        seMarkPendingRows();
        msg.textContent = reloadStep
            ? seSavedText() + ' — ' + seRestartText(Object.keys(seDeferred).length)
            : seSavedText();
        MM_GLUE.toast(C.t('uplift.toast.settings_saved_model', {model: seModel}));
        seUpdateSaveBtn();
        refreshDivergence();
        announce();
        // restart still pending: editor stays open, RESTART MODEL visible
        return { ok: true, reloadStep };
    }
    // no engine running: the full PUT stores everything classic-side —
    // a leftover deferred record is redundant, drop it
    seReloadVerdict(await MM_GLUE.putModelSettings(seModel, payload));
    await seClearDeferred(seModel);
    seCommitSaved(t0, []);
    msg.textContent = seSavedText();
    MM_GLUE.toast(C.t('uplift.toast.settings_saved_model', {model: seModel}));
    seUpdateSaveBtn();
    refreshDivergence();
    announce();
    return { ok: true, reloadStep: false };
}
async function saveEditor() {
    if (!seModel) return;
    const panel = document.querySelector('.modal.editor');
    if (!panel) return;
    seCaptureTab();
    const msg = panel.querySelector('#se-msg');
    const baseTab = seTabs.find(z => z.id === 'base');
    const changed = seTabs.filter(seTabHasChanges);
    // single dirty profile tab, base untouched: the BUG-6-pinned wrapper
    // carries the busy state + rejection handling — behavior unchanged
    const ttsDirty = seTtsIsDirty();   // TTS-1: independent store, one SAVE
    if (changed.length === 1 && changed[0].id !== 'base' && !seIsBaseTab()
        && !ttsDirty)
        return saveProfileTab(panel);
    if (!changed.length && !ttsDirty) return;
    // base FIRST when it carries changes (sparse-diff ordering, see header)
    const targets = [];
    if (baseTab && seTabHasChanges(baseTab)) targets.push(baseTab);
    for (const t of changed) if (t.id !== 'base') targets.push(t);
    const btn = document.getElementById('se-save');
    if (btn) btn.disabled = true;
    const saved = [], failed = [];
    let baseReload = false;
    try {
        for (const t of targets) {
            if (seTab() !== t) seActivateTab(panel, t);
            const label = seTabLabel(t);
            try {
                if (t.id === 'base') {
                    const r = await commitBaseTab(panel, msg);
                    if (r.ok) saved.push(label);
                    else failed.push([label, r.error]);
                    baseReload = baseReload || !!r.reloadStep;
                } else {
                    const nm = (t.name || '').trim();
                    if (!nm) {
                        failed.push([label, C.t('uplift.toast.profile_name_required')]);
                        MM_GLUE.toast(C.t('uplift.toast.profile_name_required'));
                        continue;
                    }
                    const st = await saveProfileCommit(panel, t, nm, msg);
                    if (st === 'saved') saved.push(label);
                    else failed.push([label, msg.textContent || 'invalid']);
                }
            } catch (e) {
                failed.push([label, D.errText(e)]);
                MM_GLUE.toast(t.id === 'base'
                    ? C.t('uplift.toast.save_failed', {msg: D.errText(e)})
                    : C.t('uplift.toast.profile_save_failed', {msg: D.errText(e)}));
            }
        }
        // TTS-1: commit the voice-defaults block through the same SAVE press
        let ttsAttempted = false;
        if (ttsDirty) {
            ttsAttempted = true;
            const lab = C.tf('uplift.voices.tts_section', 'TTS voice defaults');
            try { await seCommitTts(); saved.push(lab); }
            catch (e) { failed.push([lab, D.errText(e)]); MM_GLUE.toast(D.errText(e)); }
        }
        if (targets.length > 1 || (ttsAttempted && (targets.length >= 1 || failed.length))) {
            // per-tab honest summary (BUG-6 doctrine: final state only)
            const parts = [];
            if (saved.length) parts.push(C.tf('uplift.se.saved_all', 'saved') + ': ' + saved.join(', '));
            if (failed.length) parts.push(C.tf('uplift.se.failed_suffix', 'failed') + ': '
                + failed.map(x => x[0] + ' (' + x[1] + ')').join(', '));
            msg.textContent = parts.join(' — ');
            if (baseReload && Object.keys(seDeferred).length)
                msg.textContent += ' · ' + seRestartText(Object.keys(seDeferred).length);
            if (baseReload && baseTab) seActivateTab(panel, baseTab);  // RESTART lives on the base tab
            seRenderTabs(panel); seUpdateSaveBtn();
        } else if (failed.length === 1) {
            // single target that failed via a soft path (validation short-
            // circuit already wrote its message) — keep the old bare-error
            // label shape, no 'failed: X ()' wrapper
            if (!seMsgIsFinal(msg))
                msg.textContent = seErrorText(failed[0][1]);
        } else if (!ttsAttempted && saved.length === 1 && targets[0].id === 'base'
                   && !baseReload && seTabs.every(t => !seTabHasChanges(t))) {
            setTimeout(closeEditor, 1200);   // old single-base close behavior
        }
    } finally {
        // recompute from tab state: clean tabs leave the button disabled,
        // a failed one re-enables it for a retry (BUG-6 doctrine)
        if (btn) btn.disabled = !seTabs.some(seTabHasChanges) && !seTtsIsDirty();
    }
}
/* RESTART MODEL (phase 2): push EVERYTHING — deferred values are already in
   seValues, so the full classic PUT carries them and the server's
   auto-unload fires; then load. The deferred record is cleared. A failed
   LOAD is fatal; the unload 400 ("not loaded" — the server already
   unloaded on save) is expected and tolerated. */
async function restartModel(msg) {
    const panel = document.querySelector('.modal.editor');
    if (!panel) return;
    seCaptureTab();
    const b = document.getElementById('se-restart');
    if (b) b.disabled = true;
    const full = window.UpliftModelSpec.buildPayload(seValues, seFormModel);
    msg = msg || panel.querySelector('#se-msg');
    msg.textContent = C.tf('uplift.se.saving_reloading', 'saving + reloading…');
    try {
        await MM_GLUE.putModelSettings(seModel, full);
        try { await MM_GLUE.postModelAction(seModel, 'unload'); }
        catch (_) { /* already unloaded by the server on save */ }
        await MM_GLUE.postModelAction(seModel, 'load');
        await seClearDeferred(seModel);
        MM_GLUE.toast(C.t('uplift.toast.reloaded_with_settings', {model: seModel}));
        closeEditor();
    } catch (e) {
        msg.textContent = seErrorText(D.errText(e));
        MM_GLUE.toast(C.t('uplift.toast.reload_failed', {msg: D.errText(e)}));
        if (b) b.disabled = false;
    }
}
async function saveProfileTab(panel) {
    const msg = panel.querySelector('#se-msg');
    const t = seTab();
    const name = (t.name || '').trim();
    if (!name) { MM_GLUE.toast(C.t('uplift.toast.profile_name_required')); return; }
    // BUG-6 (user doctrine): NO intermediate "saving…" label — the label
    // shows only saved ✓ or the error; the button carries the busy state
    // (disabled while the request is in flight) and reactivates when the
    // write truly finished. The save call site must also catch rejections
    // — an uncaught async error used to strand both label and button.
    const btn = document.getElementById('se-save');
    if (btn) btn.disabled = true;
    try {
        await saveProfileCommit(panel, t, name, msg);
    } catch (e) {
        msg.textContent = seErrorText(D.errText(e));
        MM_GLUE.toast(C.t('uplift.toast.profile_save_failed', {msg: D.errText(e)}));
    } finally {
        // the tab's TOTAL, not the dirty-key set: a kwargs-only edit on a
        // profile must re-arm SAVE exactly like a widget edit did (same blind
        // spot as the button's initial arming)
        if (btn) btn.disabled = !seTabHasChanges(seTab());
    }
}
function seProfileSettingsFrom(vals) {
    // only keys that differ from base persist (inheritance semantics) —
    // the same diff saveProfileCommit runs, shared so the UP-30
    // 'update to current form values' verb cannot drift from the save path.
    // Lives INSIDE the saveProfileTab..exports region: the sliced harnesses
    // (bug6-profile-save, u84-save-all-tabs) run that block in their own
    // sandbox and must find this helper in scope.
    const ov = {};
    for (const [k, v] of Object.entries(vals || {})) {
        if (k === 'ctKwargEntries' || k === 'model_alias') continue;
        if (v === undefined) continue;
        if (JSON.stringify(v) !== JSON.stringify(seBaseVals[k])) ov[k] = v;
    }
    return ov;
}
async function saveProfileCommit(panel, t, name, msg) {
    // full modelspec-shaped settings + inheritable validation via base merge
    const mergedForValidate = Object.assign({}, seBaseVals,
        JSON.parse(JSON.stringify(t.workVals || {})));
    seNormalizeKwargs(mergedForValidate);   // R10-6
    const errors = window.UpliftModelSpec.validate(mergedForValidate, seModelEntry());
    if (errors.length) { msg.textContent = errors[0]; MM_GLUE.toast(errors[0]); return 'invalid'; }
    // R10-6: convert the tab's edited kwargs entries back to the raw
    // settings shape so the inheritance diff below can persist them
    if (t.workVals && t.workVals.ctKwargEntries) {
        const kw = window.UpliftModelSpec.buildPayload(t.workVals, seFormModel);
        t.workVals.chat_template_kwargs = kw.chat_template_kwargs;
        t.workVals.forced_ct_kwargs = kw.forced_ct_kwargs;
    }
    // only keys that differ from base persist (inheritance semantics) —
    // UP-30: the diff loop now lives in seProfileSettingsFrom, shared with
    // the 'Update to current form values' verb (same semantics, one code
    // path; pinned by tests/u30-profile-management.test.cjs)
    let ov = seProfileSettingsFrom(t.workVals);
    // version adaptation: an older server drops unknown keys from profile
    // settings (silent mis-save) — translate renamed fields first.
    // BUG-6 root cause: `ov` used to be const and reassigned here — a
    // runtime TypeError that killed EVERY profile save before the request
    // was issued (node --check parses sloppy mode, so the gate could not
    // see it; pinned behaviourally in bug6-profile-save.test.cjs).
    ov = window.UpliftModelSpec.adaptToServerSettings(
        ov, await MM_GLUE.modelSettingsFields());
    const body = { name, display_name: t.display_name || name, settings: ov,
        expose_as_model: !!t.expose_as_model, api_name: t.api_name || null };
    const path = `${API}/admin/api/models/${encodeURIComponent(seModel)}/profiles` +
        (t.profileId ? '/' + encodeURIComponent(t.profileId) : '');
    try {
        if (t.profileId) {
            await D.putJson(path, { settings: ov, display_name: t.display_name || name,
                expose_as_model: !!t.expose_as_model, api_name: t.api_name || null });
        } else {
            await D.postJson(path, body);
        }
    } catch (e) {
        if (e.status !== 404) throw e;
        // missing base model: classic routes 404 (no engine entry);
        // uplift's upsert create-or-updates the stored profile instead
        await D.postJson(`${API}/uplift/api/models/${encodeURIComponent(seModel)}/profiles`, body);
    }
    MM_GLUE.toast(C.t('uplift.toast.saved_profile', {name: name}));
    t.profileId = name; t.dirty = new Set();
    t._origExpose = !!t.expose_as_model; t._origApi = t.api_name || '';
    // ALIAS-DIRTY fix: name is the INTERNAL id — never let a save overwrite
    // the human display label with it (the tab read 'QA ON' before the save
    // and 'qa-on' after, until refresh; a second save then persisted that).
    t.name = name;
    if (!t.display_name) t.display_name = name;
    t.origVals = Object.assign({}, seBaseVals, JSON.parse(JSON.stringify(t.workVals || {})));
    t._ovSnap = JSON.parse(JSON.stringify(ov));   // saved overrides are the new original
    const mirror = (MM_DATA.profiles || []).find(x => x.name === name);
    if (mirror) mirror.settings = JSON.parse(JSON.stringify(ov));
    msg.textContent = seSavedText();
    seRenderTabs(panel); seUpdateSaveBtn();
    return 'saved';
}


/* Editor status line texts. seMsgIsFinal() tells a final saved/error line
   apart from progress text in any language (it used to match the English
   'error: ' / 'saved' words, which broke on translated boards). */
function seSavedText() { return C.tf('uplift.se.saved', 'saved \u2713'); }
function seErrorText(m) { return C.tf('uplift.se.error', 'error: {msg}').replace('{msg}', m); }
function seRestartText(n) {
    return C.tf('uplift.se.apply_on_restart', '{n} setting(s) apply on RESTART MODEL').replace('{n}', n);
}
function seMsgIsFinal(msg) {
    const t = msg.textContent || '';
    return t.startsWith(seSavedText())
        || t.startsWith(C.tf('uplift.se.error', 'error: {msg}').split('{msg}')[0]);
}
window.Uplift.mmEditor = {
    openEditor: openEditor,
    closeEditor: closeEditor,
    get seModel() { return seModel; },
    data: MM_DATA,          // FE-6: shared store (was window.__se*)
    /* UP-20/UP-30 test seams (the _dl14/_up22 pattern from the downloader):
       the vm harnesses drive the pure machine + the modal/picker shells;
       no runtime consumer outside this file. */
    _u20: {
        SETTINGS_APPLY: _apply.SETTINGS_APPLY,
        genDefaultsPatch: _apply.genDefaultsPatch,
        SE_GEN_SET_KEYS: _apply.SE_GEN_SET_KEYS,
        SE_GEN_CLEAR: _apply.SE_GEN_CLEAR,
        seApplyGenDefaults: _apply.seApplyGenDefaults,
        openSettingsApply: _apply.openSettingsApply,
        closeSettingsApply: _apply.closeSettingsApply,
        renderSettingsApply: _apply.renderSettingsApply,
        runSettingsApply: _apply.runSettingsApply,
        applyOptimalCandidate: _apply.applyOptimalCandidate,
        loadOptimalCandidates: _apply.loadOptimalCandidates,
        seOnSettingsApplied: _apply.seOnSettingsApplied,
        seSnapshotActions: _apply.seSnapshotActions,
        // install/inspect editor state headless (openEditor is a full page
        // fetch chain a vm cannot drive); assignment only — no logic here
        inject(o) {
            if ('seModel' in o) seModel = o.seModel;
            if ('seValues' in o) seValues = o.seValues;
            if ('seOrig' in o) seOrig = o.seOrig;
            if ('seBaseVals' in o) seBaseVals = o.seBaseVals;
            if ('seTabs' in o) seTabs = o.seTabs;
            if ('seActiveTab' in o) seActiveTab = o.seActiveTab;
            if ('seFormModel' in o) seFormModel = o.seFormModel;
        },
        get live() {
            return { seModel, seValues, seOrig, seBaseVals,
                     seTabs, seActiveTab };
        },
        get state() { return _apply.state; },
        // a full openEditor is un-driveable headless; tests install a
        // recorder here and assert the post-apply reload fires on it
        get reloadHook() { return seReloadAfterApply; },
        set reloadHook(fn) { seReloadAfterApply = fn; },
        get MM_GLUE_kit() {   // proves the MM_GLUE.postJson wiring fix
            return { postJson: MM_GLUE.postJson, putJson: MM_GLUE.putJson,
                     deleteJson: MM_GLUE.deleteJson }; },
    },
    _u30: {
        isValidProfileName: _profiles.isValidProfileName,
        profileFieldsPatch: _profiles.profileFieldsPatch,
        nextDeleteState: _profiles.nextDeleteState,
        resyncTargetTemplate: _profiles.resyncTargetTemplate,
        profileOptionLabel: _profiles.profileOptionLabel,
        profileOptionTitle: _profiles.profileOptionTitle,
        seProfileSettingsFrom,
        seApplyTemplateUpsert: _profiles.seApplyTemplateUpsert,
        seProfileEditDialog: _profiles.seProfileEditDialog,
        seLoadProfiles: _profiles.seLoadProfiles,
    },
};
window.Uplift.mmData = MM_DATA;   // loaded early; mmtemplates fills .templates
})();
