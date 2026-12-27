/* Editor part: global template editor, profile tabs UI, profile sidebar,
   and UP-30 profile management / edit dialog.
   Part of the model settings editor: uplift_mmeditor.js calls this factory
   once with a bridge (CORE) to its helpers and live state. Code moved from
   uplift_mmeditor.js without behaviour change. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory;
    else (root.UpliftEditorParts = root.UpliftEditorParts || {}).profiles = factory;
})(typeof window !== 'undefined' ? window : (typeof self !== 'undefined' ? self : this), function (CORE) {
'use strict';

const API = CORE.API;
const C = CORE.C;
const D = CORE.D;
const S = CORE.S;
const MM_DATA = CORE.MM_DATA;
const MM_GLUE = CORE.MM_GLUE;
const MM_STATE = CORE.MM_STATE;
const MM_TPL = CORE.MM_TPL;
const SE_INHERIT_KEYS = CORE.SE_INHERIT_KEYS;
const closeEditor = (...a) => CORE.closeEditor(...a);
const editorNode = (...a) => CORE.editorNode(...a);
const openEditor = (...a) => CORE.openEditor(...a);
const refreshDivergence = (...a) => CORE.refreshDivergence(...a);
const renderEditorFields = (...a) => CORE.renderEditorFields(...a);
const seAddProfileTab = (...a) => CORE.seAddProfileTab(...a);
const seCaptureTab = (...a) => CORE.seCaptureTab(...a);
const seErrorText = (...a) => CORE.seErrorText(...a);
const seInitSnap = (...a) => CORE.seInitSnap(...a);
const seIsBaseTab = (...a) => CORE.seIsBaseTab(...a);
const seNormalizeKwargs = (...a) => CORE.seNormalizeKwargs(...a);
const seOvSnap = (...a) => CORE.seOvSnap(...a);
const seProfileSettingsFrom = (...a) => CORE.seProfileSettingsFrom(...a);
const seResetRail = (...a) => CORE.seResetRail(...a);
const seRestoreTab = (...a) => CORE.seRestoreTab(...a);
const seSavedText = (...a) => CORE.seSavedText(...a);
const seTab = (...a) => CORE.seTab(...a);
const seTabChangeCount = (...a) => CORE.seTabChangeCount(...a);
const seUpdateSaveBtn = (...a) => CORE.seUpdateSaveBtn(...a);

/* ---- global-template editor (round 5): a template is a universal-settings
   bundle; the model editor's fields are built from buildState(model, stored),
   so the trick is to build state from the TEMPLATE with a neutral pseudo-model
   and PUT back only the universal keys (same filter tSnap uses) ------------ */
async function openTemplateEditor(name) {
    let tpl = null;
    try {
        const d = await MM_GLUE.fetchJson(`${API}/admin/api/profile-templates`);
        tpl = (d.templates || []).find(t => t.name === name) || null;
    } catch (_) {}
    if (!tpl) { MM_GLUE.toast(C.tf('uplift.se.template_missing', 'template "{name}" not found', { name: name })); return; }
    CORE.seModel = null;
    CORE.seFormModel = { id: name, _template: true };
    CORE.seDeferred = {};   // templates never have deferred engine settings
    CORE.seValues = window.UpliftModelSpec.buildState(CORE.seFormModel, tpl.settings || {});
    CORE.seOrig = JSON.parse(JSON.stringify(CORE.seValues));
    CORE.seBaseVals = JSON.parse(JSON.stringify(CORE.seValues));
    CORE.seTabs = [{ id: 'base', dirty: new Set(), origVals: JSON.parse(JSON.stringify(CORE.seOrig)) }];
    seResetRail();   // SPL-RAIL: fresh editor, fresh tab state
    CORE.seActiveTab = 'base';
    const panel = editorNode();
    panel.querySelector('.editor-head').textContent =
        C.tf('uplift.se.global_template', 'GLOBAL TEMPLATE') + '  ' + (tpl.display_name || tpl.name);
    const pr = panel.querySelector('.se-profs'); if (pr) pr.hidden = true;
    const tabs = panel.querySelector('.se-tabs'); if (tabs) tabs.hidden = true;
    renderEditorFields(panel.querySelector('#se-fields'));
    seRenderTabs(panel);
    const save = panel.querySelector('#se-save');
    if (save) save.onclick = () => saveTemplateEditor(tpl, panel);
    seUpdateSaveBtn();
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay editor-overlay';
    overlay.append(panel);
    document.body.append(overlay);
    panel.tabIndex = -1; panel.focus();
    overlay.__upliftModalClose = closeEditor;   // Escape via global handler
}
async function saveTemplateEditor(tpl, panel) {
    const msg = panel.querySelector('#se-msg');
    const errors = window.UpliftModelSpec.validate(CORE.seValues, CORE.seFormModel, C.tf);
    if (errors.length) { msg.textContent = errors[0]; MM_GLUE.toast(errors[0]); return; }
    // BUG-6 doctrine: no intermediate label; the button carries busy state
    const sb = document.getElementById('se-save');
    if (sb) sb.disabled = true;
    try {
        const full = window.UpliftModelSpec.buildPayload(CORE.seValues, CORE.seFormModel);
        let uni = [];
        try { uni = (await MM_GLUE.fetchJson(`${API}/admin/api/profile-fields`)).universal || []; } catch (_) {}
        const allowed = new Set(uni);
        const settings = {};
        for (const [k, v] of Object.entries(full))
            if (allowed.has(k) && v !== null && v !== undefined) settings[k] = v;
        await D.putJson(`${API}/admin/api/profile-templates/${encodeURIComponent(tpl.name)}`,
            { settings });   // putJson throws with the flattened detail on !ok
        msg.textContent = seSavedText();
        MM_GLUE.toast(C.tf('uplift.mm.tpl_saved', 'Template saved: ') + (tpl.display_name || tpl.name));
        CORE.seOrig = JSON.parse(JSON.stringify(CORE.seValues));
        seUpdateSaveBtn();
        MM_TPL.render(true);
        setTimeout(closeEditor, 1000);
    } catch (err) {
        msg.textContent = seErrorText(D.errText(err));
        MM_GLUE.toast(C.tf('uplift.mm.tpl_save_fail', 'Template save failed: ') + D.errText(err));
        if (sb) sb.disabled = false;   // reactivates for a retry
    }
}

function seRenderTabs(panel) {
    const strip = panel.querySelector('.se-tabs');
    if (!strip) return;
    strip.textContent = '';
    for (const t of CORE.seTabs) {
        const b = document.createElement('button');
        b.className = 'se-tab' + (t.id === CORE.seActiveTab ? ' active' : '');
        let mark = '';
        const nameChanged = t.id !== 'base' &&
            ((t._origExpose || false) !== !!t.expose_as_model ||
             (t._origApi || '') !== (t.api_name || ''));
        if (t.dirty.size || nameChanged) mark = ' ●';
        // item 4: a stored profile whose effective load-time settings differ
        // from base reloads the model when its alias is hit — mark its tab
        if (t.profileId && (MM_DATA.divergence || [])
                .some(d => d.name === t.profileId))
            mark += ' ⚠';
        const nm = t.id === 'base' ? C.tf('uplift.se.base', 'BASE')
            : (t.template ? '\u25f1 ' : '') + (t.display_name || t.name || t.id);
        b.textContent = nm + mark;
        b.title = t.id === 'base' ? C.tf('uplift.se.tab_base', 'Model settings (base)')
            : (t.template ? C.tf('uplift.se.tab_template', 'Global template (copy, unsaved)') : C.tf('uplift.se.tab_profile', 'Profile: {name}', { name: t.name || '' }));
        // UP-30 (classic pill :276-332): an exposed profile carries the API
        // badge on its pill — AMBER when the profile also holds engine-
        // (load-time) fields, green for a request-time-only one. The server
        // answers has_engine_fields per row (model_settings.py:1389).
        const sp = t.profileId
            && (MM_DATA.profiles || []).find(x => x.name === t.profileId);
        if (sp && sp.expose_as_model) {
            const badge = document.createElement('span');
            badge.className = 'se-tab-api ' + (sp.has_engine_fields ? 'api-eng' : 'api-ok');
            badge.textContent = 'API';
            if (sp.has_engine_fields)
                badge.title = C.tf('modal.model_settings.profiles.expose_engine_fields_hint',
                    "Engine-level settings in this profile only take effect when it is applied to the base model \u2014 they don't change the exposed model.");
            b.append(badge);
        }
        b.onclick = () => {
            seCaptureTab();                 // save edits of the tab we leave
            CORE.seActiveTab = t.id;
            if (t.id !== 'base') seRestoreTab(t);
            else { CORE.seValues = Object.assign({}, t.workVals || CORE.seBaseVals);
                   CORE.seOrig = t.origVals || CORE.seOrig; }
            renderEditorFields(document.getElementById('se-fields'));
            seRenderTabs(panel);
            seUpdateSaveBtn();
        };
        if (t.id !== 'base' && !t.template) {
            const x = document.createElement('span');
            x.className = 'se-tab-x'; x.textContent = '✕'; x.title = C.tf('uplift.se.tab_close', 'Close this tab (the profile stays on the server)');
            x.onclick = (ev) => {
                ev.stopPropagation();
                CORE.seTabs = CORE.seTabs.filter(z => z.id !== t.id);
                if (CORE.seActiveTab === t.id) { CORE.seActiveTab = 'base';
                    CORE.seValues = JSON.parse(JSON.stringify(CORE.seBaseVals));
                    CORE.seOrig = JSON.parse(JSON.stringify(CORE.seTabs[0].origVals)); }
                renderEditorFields(document.getElementById('se-fields'));
                seRenderTabs(panel); seUpdateSaveBtn();
            };
            b.append(x);
        }
        strip.append(b);
    }
    // New profile: focused input with incremental "Model profile X", values
    // inherited from the tab we were on, dropdown of global templates + models
    const nb = document.createElement('button');
    nb.className = 'se-tab se-new'; nb.textContent = C.tf('modal.model_settings.profiles.new_profile', '+ New profile').toUpperCase();
    nb.onclick = () => seNewProfile(panel);
    strip.append(nb);
    const drop = document.createElement('select');
    drop.className = 'se-tab-drop';
    const ph = document.createElement('option'); ph.value = ''; ph.textContent = C.tf('uplift.se.apply_from', 'apply from…');
    drop.append(ph);
    // grouped: bundled GLOBAL PRESETS (qwen3.5/…, gemma4, llama4 …), then
    // user templates, then copy-from-other-model
    const g1 = document.createElement('optgroup'); g1.label = C.tf('uplift.se.group_presets', 'Global presets');
    for (const p of (MM_DATA.presets || [])) {
        const o = document.createElement('option'); o.value = 'pre:' + p.name;
        o.textContent = '◧ ' + (p.display_name || p.name); g1.append(o);
    }
    if (g1.children.length) drop.append(g1);
    const g2 = document.createElement('optgroup'); g2.label = C.tf('uplift.se.group_profiles', 'Model profiles (this model)');
    // U4: this model's own stored profiles live HERE now (apply values into
    // the active tab, no tab of their own). seLoadProfiles fills the list
    // async and re-renders the strip once loaded.
    for (const p of (MM_DATA.profiles || [])) {
        const o = document.createElement('option'); o.value = 'own:' + p.name;
        o.textContent = '◧ ' + (p.display_name || p.name) + ' ' + C.tf('uplift.se.mark_profile', '(profile)'); g2.append(o);
    }
    for (const t of (MM_DATA.templates || [])) {
        const o = document.createElement('option'); o.value = 'tpl:' + t.name;
        o.textContent = '◱ ' + (t.display_name || t.name) + ' ' + C.tf('uplift.se.mark_template', '(template)'); g2.append(o);
    }
    if (g2.children.length) drop.append(g2);
    const g3 = document.createElement('optgroup'); g3.label = C.tf('uplift.se.group_copy', 'Copy settings from model');
    for (const mm of (MM_STATE.adminModels || [])) {
        if (mm.id === CORE.seModel) continue;
        const o = document.createElement('option'); o.value = 'mdl:' + mm.id;
        o.textContent = '⊕ ' + (mm.display_name || mm.id); g3.append(o);
        // the model's aliases/profiles carry their own settings — copyable too
        for (const ep of (mm.exposed_profiles || [])) {
            const po = document.createElement('option');
            po.value = 'mpr:' + encodeURIComponent(mm.id) + '|' + ep.name;
            po.textContent = '⊕ ' + (mm.display_name || mm.id) + ' ▸ ' + (ep.api_name || ep.name);
            g3.append(po);
        }
    }
    if (g3.children.length) drop.append(g3);
    // missing (stored-only) models + their profiles — round 4: the stored
    // records are copy sources too, marked (missing) in the dropdown
    const present = new Set((MM_STATE.adminModels || []).map(x => x.id));
    const idxM = S.settingsIdx || {};
    const missingEnt = (idxM.entries || []).filter(e => !present.has(e.id));
    const g4 = document.createElement('optgroup');
    g4.label = C.tf('uplift.se.group_copy_missing', 'Copy settings from missing model');
    for (const e of missingEnt) {
        const o = document.createElement('option'); o.value = 'msm:' + e.id;
        o.textContent = '⊕ ' + e.id + ' ' + C.tf('uplift.se.mark_missing', '(missing)'); g4.append(o);
    }
    for (const p of (idxM.profiles || [])) {
        if (!missingEnt.some(e => e.id === p.base)) continue;  // present bases: own-profile group covers them
        const o = document.createElement('option');
        o.value = 'msp:' + encodeURIComponent(p.base) + '|' + p.name;
        o.textContent = '⊕ ' + p.base + ':' + (p.display_name || p.name) + ' ' + C.tf('uplift.se.mark_missing', '(missing)');
        g4.append(o);
    }
    if (g4.children.length) drop.append(g4);
    drop.onchange = () => {
        const v = drop.value; if (!v) return;
        drop.value = '';
        const kind = v.slice(0, 3), id = v.slice(4);
        if (kind === 'msm') {
            MM_GLUE.fetchJson(`${API}/admin/api/models/${encodeURIComponent(id)}/settings`)
                .then(d => seApplyIntoActiveTab(d.settings || {}, id + ' ' + C.tf('uplift.se.mark_missing', '(missing)')))
                .catch(e => MM_GLUE.toast(C.tf('uplift.mm.load_fail', 'Load failed: ') + D.errText(e)));
        } else if (kind === 'msp') {
            const mid = decodeURIComponent(id.slice(0, id.indexOf('|')));
            const pname = id.slice(id.indexOf('|') + 1);
            MM_GLUE.fetchJson(`${API}/uplift/api/models/${encodeURIComponent(mid)}/profiles`)
                .then(d => {
                    const p = (d.profiles || []).find(x => x.name === pname);
                    if (p) seApplyIntoActiveTab(p.settings || {}, mid + ':' + pname + ' ' + C.tf('uplift.se.mark_missing', '(missing)'));
                    else MM_GLUE.toast(C.tf('uplift.mm.profile_missing', 'profile not found: ') + pname);
                })
                .catch(e => MM_GLUE.toast(C.tf('uplift.mm.load_fail', 'Load failed: ') + D.errText(e)));
        } else if (kind === 'own') {
            const p = (MM_DATA.profiles || []).find(x => x.name === id);
            if (p) seApplyIntoActiveTab(p.settings || {}, p.display_name || p.name);
        } else if (kind === 'mpr') {
            // U4: model profile -> apply values into the ACTIVE tab, no new
            // tab. Settings are already local in adminModels.
            const mid = decodeURIComponent(id.slice(0, id.indexOf('|')));
            const pname = id.slice(id.indexOf('|') + 1);
            const mm = (MM_STATE.adminModels || []).find(x => x.id === mid);
            const ep = mm && (mm.exposed_profiles || []).find(x => x.name === pname);
            if (ep) seApplyIntoActiveTab(ep.settings || {}, mid + ' ▸ ' + pname);
        } else if (kind === 'pre') {
            const pre = (MM_DATA.presets || []).find(x => x.name === id);
            if (pre) seApplyIntoActiveTab(pre.settings || {}, pre.display_name || pre.name);
        } else if (kind === 'tpl') {
            const tpl = (MM_DATA.templates || []).find(x => x.name === id);
            if (tpl) seApplyIntoActiveTab(tpl.settings || {}, tpl.display_name || tpl.name);
        } else {
            MM_GLUE.toast(C.t('uplift.toast.loading_settings', {id: id}));
            MM_GLUE.fetchJson(`${API}/admin/api/models/${encodeURIComponent(id)}/settings`)
                .then(d => seApplyIntoActiveTab(d.settings || {}, id))
                .catch(e => MM_GLUE.toast(C.tf('uplift.mm.load_fail', 'Load failed: ') + D.errText(e)));
        }
    };
    // UP-20 (5): classic refreshPresets (dashboard.js:94690) — POST the
    // admin refresh, repopulate the preset group and the 1-day cache.
    const rfb = document.createElement('button');
    rfb.type = 'button'; rfb.className = 'se-btn'; rfb.textContent = '\u21bb';
    rfb.title = C.tf('uplift.se.refresh_presets', 'Fetch latest presets');
    rfb.onclick = () => {
        rfb.disabled = true;
        MM_GLUE.postJson(`${API}/admin/api/presets/refresh`, null)
            .then(d => {
                MM_DATA.presets = (d && d.presets) || [];
                try { localStorage.setItem('omlx_preset_cache', JSON.stringify(d)); } catch (_) {}
                g1.replaceChildren();
                for (const p2 of MM_DATA.presets) {
                    const o2 = document.createElement('option'); o2.value = 'pre:' + p2.name;
                    o2.textContent = '\u25A7 ' + (p2.display_name || p2.name); g1.append(o2);
                }
                if (g1.children.length && !g1.parentElement) drop.append(g1);
            })
            .catch(e => MM_GLUE.toast(D.errText(e), 'error'))
            .finally(() => { rfb.disabled = false; });
    };
    strip.append(drop, rfb);
    // UP-30: the picker-row drift dot (classic active-profile dot, :276-332)
    // rides the same dirty truth the tab badges just recomputed — refresh it
    // here so it stays live while the user types on the profile's tab.
    const profHost = panel.querySelector && panel.querySelector('.se-profs');
    if (profHost && profHost._syncDrift) profHost._syncDrift();
}
/* U4: merge a settings blob INTO the active tab as unsaved edits —
   profile tabs receive overrides (empty-able via inherit), the base tab
   receives plain values. Dirty bookkeeping mirrors the widgets' own logic
   so SAVE counts, the CHANGES rail and revert all stay exact. */
function seApplyIntoActiveTab(rawSettings, sourceLabel) {
    const t = seTab();
    const st = window.UpliftModelSpec.buildState(CORE.seFormModel || { id: CORE.seModel },
        JSON.parse(JSON.stringify(rawSettings || {})));
    const base = seIsBaseTab() ? CORE.seOrig : (t.id !== 'base' ? t.origVals : CORE.seOrig);
    const ovSnap = !seIsBaseTab() && SE_INHERIT_KEYS.size ? seOvSnap(t) : null;
    let n = 0;
    for (const [k, v] of Object.entries(st)) {
        if (k === 'ctKwargEntries' || k === 'model_alias' || k === 'additional_aliases' || v === undefined) continue;
        const origV = (t.id !== 'base' && SE_INHERIT_KEYS.has(k)) ? ovSnap[k] : base[k];
        const changed = JSON.stringify(origV) !== JSON.stringify(v);
        if (changed) { t.dirty.add(k); n++; } else t.dirty.delete(k);
        if (t.id !== 'base') {
            // inheritable key applied with the base value == inherit (drop override)
            const inheritVal = CORE.seBaseVals ? CORE.seBaseVals[k] : undefined;
            if (SE_INHERIT_KEYS.has(k) && JSON.stringify(v) === JSON.stringify(inheritVal)) {
                delete t.overrides[k];
                continue;
            }
            t.overrides[k] = v;
        }
    }
    // chat-template kwargs ride the entries list; replace it wholesale when
    // the source defines any (classic apply is a full-merge too)
    if (st.ctKwargEntries && st.ctKwargEntries.length) {
        CORE.seValues.ctKwargEntries = st.ctKwargEntries;
        if (t.id !== 'base') t.overrides.ctKwargEntries = st.ctKwargEntries;
        if (!t._origKwargs) t._origKwargs = JSON.parse(JSON.stringify(CORE.seValues.ctKwargEntries));
    }
    Object.assign(CORE.seValues, st, { ctKwargEntries: CORE.seValues.ctKwargEntries });
    seNormalizeKwargs(CORE.seValues);
    renderEditorFields(document.getElementById('se-fields'));
    seRenderTabs(document.querySelector('.modal.editor'));
    seUpdateSaveBtn();
    MM_GLUE.toast(n ? C.t('uplift.toast.applied_review', {source: sourceLabel, target: seIsBaseTab() ? C.tf('uplift.se.base', 'BASE') : (t.display_name || t.name), n: n})
            : C.tf('uplift.se.nothing_to_change', '{source}: nothing to change on this tab', { source: sourceLabel }));
}

function seNextAutoName() {
    let i = 1;
    const used = new Set(CORE.seTabs.filter(t => t.name).map(t => (t.name || '').toLowerCase()));
    while (used.has('model-profile-' + i)) i++;
    // Must satisfy server validate_profile_name ^[a-z0-9][a-z0-9_-]{0,31}$ —
    // "Model profile 1" (space + caps) was rejected on save.
    return 'model-profile-' + i;
}
function seNewProfile(panel) {
    seCaptureTab();
    const from = CORE.seValues;                   // inherited from current tab
    const name = seNextAutoName();
    const ov = {};
    if (CORE.seActiveTab !== 'base') {
        const src = seTab();
        Object.assign(ov, JSON.parse(JSON.stringify(src.overrides || {})));
    }
    const t = { id: 'new' + Date.now(), name, display_name: name,
        expose_as_model: false, api_name: '', overrides: ov,
        workVals: JSON.parse(JSON.stringify(from)),
        origVals: Object.assign({}, CORE.seBaseVals, JSON.parse(JSON.stringify(ov))),
        dirty: new Set(), _new: true, _origExpose: false, _origApi: '' };
    // ALIAS-DIRTY fix: same raw-vs-normalized seed rule as seAddProfileTab —
    // without this a brand-new profile inherits a phantom kwargs count from
    // its origVals staying in the raw shape.
    seNormalizeKwargs(t.origVals);
    seInitSnap(t);
    CORE.seTabs.push(t);
    CORE.seActiveTab = t.id;
    seRestoreTab(t);
    renderEditorFields(document.getElementById('se-fields'));
    seRenderTabs(panel); seUpdateSaveBtn();
    // focus the name input for incremental rename
    const inp = panel.querySelector('.se-newname');
    if (inp) { inp.focus(); inp.select(); }
}

function seOpenProfileTab(panel, name) {
    // Open (or reuse) + activate the tab for a stored profile so the
    // alias-line EDIT button lands directly on the thing it edits.
    const p = (MM_DATA.profiles || []).find(x => x.name === name);
    if (!p) { MM_GLUE.toast(C.tf('uplift.mm.profile_missing', 'profile not found: ') + name); return; }
    const t = seAddProfileTab(p);
    seCaptureTab();
    CORE.seActiveTab = t.id;
    seRestoreTab(t);
    renderEditorFields(document.getElementById('se-fields'));
    seRenderTabs(panel); seUpdateSaveBtn();
}


/* ---- per-model profiles (sidebar of the classic editor) ----
   U4 (user round): selecting a profile must NOT open a tab (the classic
   quirk duplicated tabs and looked like "create new profile"). Profiles
   live in the editor's 'apply from…' dropdown and apply their values into
   the ACTIVE tab as unsaved edits; a new profile is created only through
   '+ NEW PROFILE'. This host keeps management rows only (delete / save
   current as). */
async function seLoadProfiles(model, host) {
    let profs = [];
    try { profs = (await MM_GLUE.fetchJson(`${API}/uplift/api/models/${encodeURIComponent(model)}/profiles`)).profiles || []; } catch (_) {}
    host.textContent = '';
    MM_DATA.profiles = profs;
    // UX 2026-12b: one fold line for the management rows below
    const fold = document.createElement('button');
    fold.type = 'button'; fold.className = 'se-profs-toggle';
    const OPEN_KEY = 'uplift.se.manage_open';
    let open = false;
    try { open = localStorage.getItem(OPEN_KEY) === '1'; } catch (_) {}
    const paintFold = () => {
        host.classList.toggle('collapsed', !open);
        fold.setAttribute('aria-expanded', String(open));
        fold.textContent = (open ? '\u25be ' : '\u25b8 ')
            + C.tf('uplift.se.manage_fold', 'Manage profiles and templates ({p} profiles, {t} templates)')
                .replace('{p}', profs.length)
                .replace('{t}', MM_DATA.templates ? MM_DATA.templates.length : 0);
    };
    fold.onclick = () => {
        open = !open;
        try { localStorage.setItem(OPEN_KEY, open ? '1' : '0'); } catch (_) {}
        paintFold();
    };
    host.append(fold);
    paintFold();
    const oldPt = null;
    const row = document.createElement('div');
    row.className = 'se-prof-row';
    const sel = document.createElement('select');
    const none = document.createElement('option'); none.value = ''; none.textContent = C.tf('uplift.se.profiles_ph', 'profiles…');
    // UP-30 (classic pill :276-332): exposed profiles read as API pills, an
    // engine-field one carrying the amber ⚠ warning instead of the green
    // plain-API — the server computes has_engine_fields on every row
    // (omlx/model_settings.py:1389), so no client diff is needed.
    const optsByName = new Map();
    const mkOpt = p => {
        const o = document.createElement('option');
        o.value = p.name;
        optsByName.set(p.name, o);
        return o;
    };
    sel.append(none, ...profs.map(mkOpt));
    function paintPicker() {
        // UP-30: re-label the classic pills from the store — ⚠ once the
        // runtime-divergence pass ran, API⚠ amber per has_engine_fields
        const div = new Set((MM_DATA.divergence || []).map(d => d.name));
        for (const p of profs) {
            const o = optsByName.get(p.name);
            if (!o) continue;
            o.textContent = profileOptionLabel(p, div.has(p.name))
                + (p.expose_as_model
                    ? (p.has_engine_fields ? ' (API\u26a0)' : ' (API)') : '');
            o.title = profileOptionTitle(p);
        }
        syncDriftDot();
    }
    // U4: no Apply button here — applying values lives in the 'apply from…'
    // dropdown (client-side, into the active tab). This row manages profiles.
    // UP-30: management = EDIT (classic pencil dialog :202-235) + two-step
    // delete (never window.confirm) + the classic drift dot for the profile
    // whose tab is open with unsaved changes.
    const editB = document.createElement('button');
    editB.className = 'se-btn'; editB.textContent = C.tf('chat.composer.edit_profile', 'Edit');
    const delB = document.createElement('button'); delB.className = 'se-btn'; delB.textContent = C.tf('modal.model_settings.profiles.delete', 'Delete');
    const noB = document.createElement('button'); noB.className = 'se-btn';
    noB.textContent = C.tf('models.manager.delete_no', 'No'); noB.hidden = true;
    const driftDot = document.createElement('span');
    driftDot.className = 'se-drift-dot'; driftDot.hidden = true;
    driftDot.title = C.tf('modal.model_settings.profiles.drift_hint',
        'Form has unsaved changes vs. profile');
    let armed = null;                                   // classic profileDeleteConfirm
    function paintArm() {
        delB.textContent = armed
            ? C.tf('models.manager.delete_yes', 'Yes')
            : C.tf('modal.model_settings.profiles.delete', 'Delete');
        delB.classList.toggle('danger', !!armed);
        noB.hidden = !armed;
    }
    delB.onclick = async () => {
        if (!sel.value) return;
        const next = nextDeleteState(armed, sel.value, armed ? 'yes' : 'ask');
        if (next !== 'FIRE') { armed = next; paintArm(); return; }
        armed = null; paintArm();
        try {
            await D.deleteJson(`${API}/admin/api/models/${encodeURIComponent(model)}/profiles/${encodeURIComponent(sel.value)}`);
            MM_GLUE.toast(C.t('uplift.toast.deleted_profile', {name: sel.value}));
            seLoadProfiles(model, host);
        } catch (e) { MM_GLUE.toast(C.t('uplift.toast.delete_failed', {msg: D.errText(e)})); }
    };
    noB.onclick = () => { armed = null; paintArm(); };
    // classic drift dot: the SELECTED profile owns unsaved edits in its tab
    function syncDriftDot() {
        let drift = false;
        if (sel.value) {
            const t = CORE.seTabs.find(z => z.profileId === sel.value);
            drift = !!t && seTabChangeCount(t) > 0;
        }
        driftDot.hidden = !drift;
    }
    host._syncDrift = paintPicker;
    sel.onchange = syncDriftDot;
    paintPicker();
    const dlg = document.createElement('div');
    dlg.className = 'se-pedit'; dlg.hidden = true;
    editB.onclick = () => seProfileEditDialog(dlg, model, host, sel.value);
    const saveAs = document.createElement('input');
    saveAs.type = 'text'; saveAs.placeholder = C.tf('uplift.se.save_current_as', 'save current as…'); saveAs.className = 'se-prof-name';
    const saveB = document.createElement('button'); saveB.className = 'se-btn'; saveB.textContent = C.tf('modal.model_settings.profiles.save', 'Save');
    // FE-2: private `write` closure deleted — it was a fetchJson clone
    // with worse error messages (no url, no err.status). All five call
    // sites pass explicit method/headers/body opts straight to fetchJson.
    const write = D.fetchJson;
    saveB.onclick = async () => {
        const name = saveAs.value.trim();
        if (!name) { MM_GLUE.toast(C.t('uplift.toast.profile_name_required')); return; }
        const payload = window.UpliftModelSpec.buildPayload(CORE.seValues, CORE.seFormModel);
        try {
            await write(`${API}/admin/api/models/${encodeURIComponent(model)}/profiles`,
                { method: 'POST', headers: { 'Content-Type': 'application/json' },
                  // F-033: API schema requires display_name (FastAPI 422);
                  // this strip-path omitted it while saveProfileTab sent it.
                  body: JSON.stringify({ name, display_name: name, settings: payload }) });
            MM_GLUE.toast(C.t('uplift.toast.saved_profile', {name: name}));
            seLoadProfiles(model, host);
        } catch (e) { MM_GLUE.toast(C.t('uplift.toast.profile_error', {msg: D.errText(e)})); }
    };
    row.append(sel, driftDot, editB, delB, noB, saveAs, saveB);
    host.append(row, dlg);
    syncDriftDot();
    // keep the 'apply from…' strip in sync: own-profile options were just
    // (re)loaded or changed
    const stripPanel = document.querySelector('.modal.editor');
    if (stripPanel) {
        // tabs follow the store: drop tabs of deleted profiles, add new ones
        const names = new Set(profs.map(p => p.name));
        const wasActive = CORE.seTabs.find(z => z.id === CORE.seActiveTab);
        CORE.seTabs = CORE.seTabs.filter(z => !z.profileId || names.has(z.profileId));
        if (wasActive && !CORE.seTabs.includes(wasActive)) {
            CORE.seActiveTab = 'base';
            CORE.seValues = JSON.parse(JSON.stringify(CORE.seBaseVals));
            CORE.seOrig = JSON.parse(JSON.stringify(CORE.seBaseVals));
        }
        for (const p of profs) seAddProfileTab(p);   // item 2: tabs follow the store
        refreshDivergence();
        seRenderTabs(stripPanel);
    }
    // Global templates (global_templates.json): apply or snapshot into a template.
    let tpls = [];
    try { tpls = (await MM_GLUE.fetchJson(`${API}/admin/api/profile-templates`)).templates || []; } catch (_) {}
    MM_DATA.templates = tpls;
    paintFold();
    // Bundled global presets (same source as the classic editor's preset
    // menu: /admin/static/omlx_preset.json), cached 1 day like classic does.
    if (!MM_DATA.presets) {
        try {
            const cached = JSON.parse(localStorage.getItem('omlx_preset_cache') || 'null');
            if (cached && cached.presets) MM_DATA.presets = cached.presets;
            else {
                const d = await MM_GLUE.fetchJson(`${API}/admin/static/omlx_preset.json`);
                MM_DATA.presets = d.presets || [];
                localStorage.setItem('omlx_preset_cache', JSON.stringify(d));
            }
        } catch (_) { MM_DATA.presets = []; }
    }
    /* Templates row ALWAYS renders (no length gate): 'Snapshot as' is how
       the FIRST template gets created. The `|| true` this replaces was a
       deliberate always-run written as a tautology — unreadable, but the
       behavior stays: empty tpls must not hide the row. */
    {
        const trow = document.createElement('div');
        trow.className = 'se-prof-row';
        const tsel = document.createElement('select');
        const tnone = document.createElement('option'); tnone.value = ''; tnone.textContent = C.tf('uplift.se.templates_ph', 'templates…');
        tsel.append(tnone, ...tpls.map(t => { const o = document.createElement('option');
            o.value = t.name; o.textContent = t.display_name || t.name; return o; }));
        const tApply = document.createElement('button'); tApply.className = 'se-btn'; tApply.textContent = C.tf('modal.model_settings.actions.apply', 'Apply');
        const tSnap = document.createElement('button'); tSnap.className = 'se-btn'; tSnap.textContent = C.tf('uplift.se.snapshot_as', 'Snapshot as');
        const uniFields = async () => {
            try { return (await MM_GLUE.fetchJson(`${API}/admin/api/profile-fields`)).universal || []; } catch (_) { return []; }
        };
        tApply.onclick = async () => {
            if (!tsel.value) return;
            try {
                // Classic applyTemplateToForm: template is source of truth —
                // upsert the model profile from it, then apply the profile.
                // UP-30: the two writes moved into seApplyTemplateUpsert so
                // the RESYNC verb shares this exact path.
                const tpl = tpls.find(t => t.name === tsel.value) || {};
                await seApplyTemplateUpsert(model, tpl);
                MM_GLUE.toast(C.t('uplift.toast.applied_template', {name: tpl.name}));
                openEditor(model);
            } catch (e) { MM_GLUE.toast(C.t('uplift.toast.template_apply_failed', {msg: D.errText(e)})); }
        };
        tSnap.onclick = async () => {
            const typed = saveAs.value.trim() || tsel.value;
            if (!typed) { MM_GLUE.toast(C.t('uplift.toast.type_save_name_first')); return; }
            // Classic contract (dashboard.js createTemplate): `name` is the
            // machine slug, `display_name` the human text — POST 422s without
            // display_name (F-019). Slug must match ^[a-z0-9][a-z0-9_-]{0,31}$.
            const slug = typed.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32);
            const name = /^[a-z0-9][a-z0-9_-]{0,31}$/.test(slug)
                ? slug : 't-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 6);
            const full = window.UpliftModelSpec.buildPayload(CORE.seValues, CORE.seFormModel);
            const uni = new Set(await uniFields());
            const settings = {};
            for (const [k, v] of Object.entries(full)) if (uni.has(k)) settings[k] = v;
            try {
                await write(`${API}/admin/api/profile-templates`,
                    { method: 'POST', headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify({ name, display_name: typed, description: null, settings }) });
                MM_GLUE.toast(C.t('uplift.toast.saved_template', {name: typed}));
                const _tp = window.Uplift.mmTemplates;
                if (_tp && _tp.invalidate) _tp.invalidate();   // POLL-BATCH
                seLoadProfiles(model, host);
            } catch (e) { MM_GLUE.toast(C.t('uplift.toast.template_error', {msg: D.errText(e)})); }
        };
        const tt = document.createElement('div');
        tt.className = 'se-hint'; tt.textContent = C.tf('modal.model_settings.profiles.templates_row', 'Templates (global)');
        host.append(tt);
        trow.append(tsel, tApply, tSnap);
        host.append(trow);
    }
}


/* ---- UP-30: profile-management depth (classic modal :202-235, :276-332) --
   Pure helpers first (tests/u30-profile-management.test.cjs drives them over
   classic-shaped rows), then the picker-row wiring that replaces the old
   unconfirmed one-click delete.                                            ---- */
const SE_PROFILE_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;  // classic isValidProfileName (dashboard.js:2338)
function isValidProfileName(name) {
    return SE_PROFILE_NAME_RE.test((name || '').trim());
}
function profileFieldsPatch(f) {
    /* classic updateProfileFromEdit (dashboard.js:2472): the internal name
       stays stable, the PUT carries exactly these four fields (a server PUT
       keeps None-valued siblings, so '' for description really clears it). */
    const displayName = String(f.display_name == null ? '' : f.display_name).trim();
    const apiName = String((f.api_name == null || f.api_name === '')
        ? (f.name || '') : f.api_name).trim();
    const description = String(f.description == null ? '' : f.description).trim();
    const exposeAsModel = !!f.expose_as_model;
    if (!displayName)
        return { error: C.tf('js.error.name_required', 'Name required') };
    if (!isValidProfileName(apiName))
        return { error: C.tf('modal.model_settings.profiles.invalid_name',
            'API name must be lowercase letters, digits, underscore, or dash (1-32 chars)') };
    return { patch: { display_name: displayName, api_name: apiName,
                      description: description, expose_as_model: exposeAsModel } };
}
function nextDeleteState(cur, name, ev) {
    /* Two-step inline delete (classic profileDeleteConfirm + delete_yes/
       delete_no buttons, never window.confirm): 'ask' arms one row, 'no'
       disarms, 'yes' fires ONLY while that same row is armed. */
    if (ev === 'ask') return name;
    if (ev === 'no') return null;
    if (ev === 'yes') return cur === name ? 'FIRE' : null;
    return cur;
}
function resyncTargetTemplate(p, templates) {
    /* classic RESYNC button (:276-332) renders only for a profile that
       names a source_template; a template the store lost is a no-op. */
    if (!p || !p.source_template) return null;
    return (templates || []).find(t => t.name === p.source_template) || null;
}
function profileOptionLabel(p, diverging) {
    return (p.display_name || p.name) + (diverging ? ' \u26a0' : '');
}
function profileOptionTitle(p) {
    /* classic pill tooltip (profileTooltip dashboard.js:1822) + the amber
       engine-field warning (:276-332 API badge: has_engine_fields reads as
       a warning, plain expose reads green). */
    const lines = [];
    if (p.expose_as_model && p.model_id) lines.push(p.model_id);
    const d = (p.description || '').trim();
    if (d) lines.push(d);
    if (p.expose_as_model)
        lines.push(C.tf('modal.model_settings.profiles.'
            + (p.has_engine_fields ? 'expose_engine_fields_hint' : 'expose_as_model'),
            p.has_engine_fields
                ? "Engine-level settings in this profile only take effect when it is applied to the base model \u2014 they don't change the exposed model."
                : 'Use as API model'));
    return lines.join('\n');
}
async function seApplyTemplateUpsert(model, tpl) {
    // Classic applyTemplateToForm: template is source of truth — upsert the
    // model profile from it, then apply the profile. Shared by the
    // templates row and the UP-30 RESYNC FROM TEMPLATE verb.
    const prof = `${API}/admin/api/models/${encodeURIComponent(model)}/profiles`;
    await MM_GLUE.postJson(prof,
        { name: tpl.name, display_name: tpl.display_name || tpl.name,
          description: tpl.description || null,
          settings: tpl.settings || {}, source_template: tpl.name });
    await MM_GLUE.postJson(`${prof}/${encodeURIComponent(tpl.name)}/apply`, null);
}
function seProfileEditDialog(dlg, model, host, name) {
    /* classic 'Edit profile inline dialog' (_modal_model_settings.html:202-235):
       display_name / api_name + expose / description, and the three verbs —
       SAVE fields (updateProfileFromEdit), UPDATE SETTINGS FROM FORM
       (updateProfileSettingsFromForm, dashboard.js:2496), RESYNC FROM
       TEMPLATE (only while p.source_template names a live template).
       The internal profile name stays stable — api_name is the exposed
       suffix, classic comment dashboard.js:2473. */
    const p = (MM_DATA.profiles || []).find(x => x.name === name);
    if (!p) { MM_GLUE.toast(C.tf('uplift.mm.profile_missing', 'profile not found: ') + name); return; }
    dlg.hidden = false;
    dlg.textContent = '';   // container-clear only; every string enters via textContent
    const cap = document.createElement('div');
    cap.className = 'se-pedit-cap dim';
    cap.textContent = p.name;                 // the stable internal id
    dlg.append(cap);
    const mkRow = (key, en, val) => {
        const lab = document.createElement('label'); lab.className = 'se-row pedit-row';
        const cp = document.createElement('span'); cp.textContent = C.tf(key, en);
        const inp = document.createElement('input');
        inp.type = 'text'; inp.value = val == null ? '' : val;
        lab.append(cp, inp); dlg.append(lab);
        return inp;
    };
    const dIn = mkRow('modal.model_settings.profiles.display_name_label',
        'Display name', p.display_name || p.name);
    const aIn = mkRow('modal.model_settings.profiles.name_placeholder',
        'API name e.g. coding-v1', p.api_name || p.name);
    const expLab = document.createElement('label'); expLab.className = 'se-row pedit-row';
    const expBox = document.createElement('input');
    expBox.type = 'checkbox'; expBox.checked = !!p.expose_as_model;
    const expTxt = document.createElement('span');
    expTxt.textContent = ' ' + C.tf('modal.model_settings.profiles.expose_as_model',
        'Use as API model');
    expLab.append(expBox, expTxt); dlg.append(expLab);
    const descIn = mkRow('modal.model_settings.profiles.description_label',
        'Description (optional)', p.description || '');
    const err = document.createElement('div');
    err.className = 'se-pedit-err'; err.hidden = true;
    dlg.append(err);
    const showErr = msg => { err.textContent = msg || ''; err.hidden = !msg; };
    const row = document.createElement('div'); row.className = 'se-pedit-actions';
    const btn = (key, en, fn) => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'se-btn'; b.textContent = C.tf(key, en);
        b.onclick = fn; row.append(b); return b;
    };
    btn('modal.model_settings.profiles.save', 'Save', saveFields);
    btn('modal.model_settings.profiles.update_from_form',
        'Update to current form values', saveSettingsFromForm);
    if (resyncTargetTemplate(p, MM_DATA.templates))
        btn('modal.model_settings.profiles.resync_template',
            'Re-sync from template', resync);
    btn('modal.model_settings.profiles.cancel', 'Cancel',
        () => { dlg.hidden = true; dlg.textContent = ''; });
    dlg.append(row);
    async function saveFields() {
        const res = profileFieldsPatch({ display_name: dIn.value,
            api_name: aIn.value, description: descIn.value,
            expose_as_model: expBox.checked, name: p.name });
        if (res.error) { showErr(res.error); return; }
        showErr('');
        try {
            await MM_GLUE.putJson(`${API}/admin/api/models/${encodeURIComponent(model)}/profiles/${encodeURIComponent(p.name)}`, res.patch);
            MM_GLUE.toast(C.t('uplift.toast.saved_profile',
                { name: res.patch.display_name }));
            // the tab owning this profile mirrors the stored truth (its
            // label/badges repaint from the store on the reload below)
            const t = CORE.seTabs.find(z => z.profileId === p.name);
            if (t) {
                t.display_name = res.patch.display_name;
                t.api_name = res.patch.api_name;
                t.expose_as_model = res.patch.expose_as_model;
            }
            dlg.hidden = true;
            seLoadProfiles(model, host);
        } catch (e) { showErr(D.errText(e)); }
    }
    async function saveSettingsFromForm() {
        showErr('');
        try {
            seCaptureTab();
            const t = seTab();
            let vals = (t && (t.workVals || CORE.seValues)) || CORE.seValues;
            if (vals.ctKwargEntries) {   // kwargs ride the payload shape (same rule as saveProfileCommit)
                const kw = window.UpliftModelSpec.buildPayload(vals, CORE.seFormModel);
                vals = Object.assign({}, vals, { chat_template_kwargs: kw.chat_template_kwargs,
                                                 forced_ct_kwargs: kw.forced_ct_kwargs });
            }
            let ov = seProfileSettingsFrom(vals);
            ov = window.UpliftModelSpec.adaptToServerSettings(
                ov, await MM_GLUE.modelSettingsFields());
            await MM_GLUE.putJson(`${API}/admin/api/models/${encodeURIComponent(model)}/profiles/${encodeURIComponent(p.name)}`,
                { settings: ov });
            MM_GLUE.toast(C.t('uplift.toast.saved_profile',
                { name: p.display_name || p.name }));
            dlg.hidden = true;
            seLoadProfiles(model, host);
        } catch (e) { showErr(D.errText(e)); }
    }
    async function resync() {
        const tpl = resyncTargetTemplate(p, MM_DATA.templates);
        if (!tpl) return;
        showErr('');
        try {
            await seApplyTemplateUpsert(model, tpl);
            MM_GLUE.toast(C.t('uplift.toast.applied_template',
                { name: tpl.display_name || tpl.name }));
            dlg.hidden = true;
            // the server moved active_profile_name — full refresh (the same
            // injectable reload seam the snapshot-apply flow uses)
            if (CORE.seReloadAfterApply) await CORE.seReloadAfterApply(model);
            else openEditor(model);
        } catch (e) { showErr(D.errText(e)); }
    }
}


/* After a successful phase-1 save every dirty key is persisted (live keys
   in the classic store, runtime keys in the deferred store), so the tab's
   baseline moves to the current values and the fields stop reading dirty.
   deferredKeys additionally get a pending-restart mark (amber, not the red
   dirty tint) that only phase 2 clears. */

return {
    openTemplateEditor, saveTemplateEditor, seRenderTabs, seApplyIntoActiveTab,
    seNextAutoName, seNewProfile, seOpenProfileTab, seLoadProfiles,
    SE_PROFILE_NAME_RE, isValidProfileName, profileFieldsPatch,
    nextDeleteState, resyncTargetTemplate, profileOptionLabel,
    profileOptionTitle, seApplyTemplateUpsert, seProfileEditDialog,
};
});
