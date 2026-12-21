/* Editor part: the runtime divergence banner and its base-to-profiles
   sync action.
   Part of the model settings editor: uplift_mmeditor.js calls this factory
   once with a bridge (CORE) to its helpers and live state. Code moved from
   uplift_mmeditor.js without behaviour change. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory;
    else (root.UpliftEditorParts = root.UpliftEditorParts || {}).divergence = factory;
})(typeof window !== 'undefined' ? window : (typeof self !== 'undefined' ? self : this), function (CORE) {
'use strict';

const API = CORE.API;
const C = CORE.C;
const CHIPS = CORE.CHIPS;
const D = CORE.D;
const MM_DATA = CORE.MM_DATA;
const MM_GLUE = CORE.MM_GLUE;
const SE_LEGACY_TWINS = CORE.SE_LEGACY_TWINS;
const renderEditorFields = (...a) => CORE.renderEditorFields(...a);
const seIsBaseTab = (...a) => CORE.seIsBaseTab(...a);
const seRenderTabs = (...a) => CORE.seRenderTabs(...a);
const seRestoreTab = (...a) => CORE.seRestoreTab(...a);
const seUpdateSaveBtn = (...a) => CORE.seUpdateSaveBtn(...a);

/* ---- item 4: RUNTIME DIVERGENCE ----------------------------------------
   A profile whose effective settings (base merged with the profile's
   overrides) have a runtime signature different from the base's forces a
   model reload whenever its alias / exposed API name is hit. Compute the
   diff for every stored profile and show one banner that names the
   profiles and the differing engine settings inline. Profiles that differ
   only in request settings (sampling, thinking, kwargs) get no banner:
   that is what profiles are for (owner 2026-12-21). ---- */
function seBasePayload() {
    // the CURRENT base state (unsaved edits on the base tab included) as a
    // payload
    if (seIsBaseTab())
        return window.UpliftModelSpec.buildPayload(CORE.seValues, CORE.seFormModel);
    const baseTab = CORE.seTabs.find(z => z.id === 'base');
    const vals = baseTab && baseTab.workVals ? baseTab.workVals : CORE.seBaseVals;
    return window.UpliftModelSpec.buildPayload(vals || CORE.seValues, CORE.seFormModel);
}
function seProfilePayload(p) {
    // profile settings are sparse RAW overrides on the stored base; merge
    // in raw shape, then convert through the same spec path as the editor
    const merged = Object.assign({}, CORE.seBaseRaw || {},
        JSON.parse(JSON.stringify(p.settings || {})));
    const st = window.UpliftModelSpec.buildState(CORE.seFormModel || { id: CORE.seModel }, merged);
    return window.UpliftModelSpec.buildPayload(st, CORE.seFormModel);
}
function refreshDivergence() {
    const S = window.UpliftModelSpec;
    const baseP = seBasePayload();
    const out = [];
    for (const p of (MM_DATA.profiles || [])) {
        const diff = S.runtimeDiff(baseP, seProfilePayload(p), CORE.seFormModel);
        if (diff.length)
            out.push({ name: p.name, display_name: p.display_name || p.name,
                       api_name: p.api_name || null, diff });
    }
    MM_DATA.divergence = out;
    renderDivergenceBanner();
}
function seDivDiffText(diff) {
    // "mtp_enabled: true → false; mtp_fixed_depth: 3 → 2" (field label
    // when the editor has one, else the key)
    return diff.map(row => C.tf('uplift.se.' + row.key, row.key) + ': '
        + MM_GLUE.gsDisplay(row.base) + ' \u2192 ' + MM_GLUE.gsDisplay(row.other)).join('; ');
}
function renderDivergenceBanner() {
    const panel = document.querySelector('.modal.editor');
    if (!panel) return;
    let host = panel.querySelector('.se-divergence');
    const fields = panel.querySelector('#se-fields');
    if (!fields) return;
    const diverging = MM_DATA.divergence || [];
    if (!diverging.length) { if (host) host.remove(); return; }
    if (!host) {
        host = document.createElement('div');
        host.className = 'se-divergence';
        fields.prepend(host);
    }
    host.textContent = '';
    const line = document.createElement('div');
    line.className = 'se-div-head';
    // one plain sentence: which profiles, which engine settings, what it costs
    const list = diverging.map(d => (d.api_name || d.display_name)
        + ' (' + seDivDiffText(d.diff) + ')').join(', ');
    const text = document.createElement('span');
    text.textContent = '\u26a0 ' + (diverging.length === 1
        ? C.tf('uplift.se.divergence.one',
            'Profile {list} loads this model with different engine settings. Each call to it unloads and reloads the model.',
            { list })
        : C.tf('uplift.se.divergence.many',
            'Profiles {list} load this model with different engine settings. Each call to them unloads and reloads the model.',
            { list }));
    line.append(text, seDivergenceSyncBtn(diverging, panel));
    host.append(line);
}
/* Two-step arm/confirm button (the write overwrites stored profile
   settings, so it needs an informed confirmation naming what it touches;
   confirmDialog cannot host it — its OK handler closes the editor).
   It deletes ONLY the runtime-divergent keys (the banner's diff rows) from
   each profile's SPARSE overrides, so the profile INHERITS them from the
   base again - the same mechanic as reverting a field on a profile tab.
   Every other override (sampling, thinking, kwargs, ...) stays untouched;
   a profile that should keep its own engine setting is served by NOT
   clicking this. */
function seDivergenceSyncBtn(diverging, panel) {
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'se-btn se-div-show se-div-sync';
    const label = () => C.tf('uplift.se.divergence.sync', 'USE BASE VALUES');
    const names = diverging.map(d => d.api_name || d.display_name).join(', ');
    let armed = false, timer = null;
    const disarm = () => { armed = false; btn.textContent = label();
                           btn.classList.remove('restart');
                           if (timer) { clearTimeout(timer); timer = null; } };
    btn.textContent = label();
    btn.title = C.tf('uplift.se.divergence.sync.title',
        'Set only these engine settings on the profiles back to the base model values. All other profile settings stay as they are.');
    btn.onclick = async () => {
        if (!armed) {
            armed = true;
            btn.classList.add('restart');
            btn.textContent = C.tf('uplift.se.divergence.sync.confirm',
                'CONFIRM - reset on {names}', { names });
            timer = setTimeout(disarm, 6000);
            return;
        }
        disarm();
        btn.disabled = true;
        try {
            const n = await seSyncBaseToProfiles(diverging);
            if (n) MM_GLUE.toast(C.tf('uplift.se.divergence.synced',
                'Engine settings reset to the base values on {n} profile(s): {names}', { n, names }));
            else MM_GLUE.toast(C.tf('uplift.se.divergence.sync.none',
                'Nothing to sync - profiles already match the base'));
        } catch (err) {
            MM_GLUE.toast(C.tf('uplift.toast.action_failed',
                { action: 'sync profiles', msg: D.errText(err) }));
        }
        btn.disabled = false;
        refreshDivergence();
        seRenderTabs(panel);
        seUpdateSaveBtn();
    };
    return btn;
}
async function seSyncBaseToProfiles(diverging) {
    if (!CORE.seModel) throw new Error('no model loaded in editor');
    const fields = await MM_GLUE.modelSettingsFields();
    let n = 0;
    for (const d of diverging) {
        const p = (MM_DATA.profiles || []).find(x => x.name === d.name);
        if (!p) continue;
        // sparse overrides minus the diverging load-time keys = inherit base
        const ov = JSON.parse(JSON.stringify(p.settings || {}));
        for (const row of d.diff) {
            delete ov[row.key];
            for (const t of (SE_LEGACY_TWINS[row.key] || [])) delete ov[t];
        }
        n += await seWriteProfileSettings(d.name, d.display_name, ov, fields) ? 1 : 0;
    }
    CHIPS.clearProfileCache(CORE.seModel);   // alias-tree chips must re-fetch
    return n;
}
/* One profile settings write + open-tab re-base (the sync verb's commit
   seam). The PUT carries the profile's other
   fields unchanged; 404 (no engine entry) falls back to uplift upsert
   exactly like saveProfileCommit. */
async function seWriteProfileSettings(name, display_name, ov, fields) {
    const body = window.UpliftModelSpec.adaptToServerSettings(ov, fields);
    const p = (MM_DATA.profiles || []).find(x => x.name === name);
    const req = { settings: body, display_name: display_name || (p && p.display_name) || name,
        expose_as_model: !!(p && p.expose_as_model), api_name: (p && p.api_name) || null };
    try {
        await D.putJson(`${API}/admin/api/models/${encodeURIComponent(CORE.seModel)}`
            + `/profiles/${encodeURIComponent(name)}`, req);
    } catch (e) {
        if (e.status !== 404) throw e;
        // missing base model: classic PUT 404s; uplift upserts (same
        // fallback saveProfileTab uses)
        await D.postJson(`${API}/uplift/api/models/${encodeURIComponent(CORE.seModel)}/profiles`,
            Object.assign({ name }, req));
    }
    if (p) p.settings = body;
    // an open tab of this profile must not re-save the stale overrides:
    // re-base it on the written record. If that tab is ACTIVE (visible
    // widgets holding possibly-unsaved edits), re-render it from the
    // re-based values — the sync verb confirms by name first, so trading
    // that tab's unsaved edits for an honest display is the informed
    // outcome. Other tabs re-base silently (not displayed).
    const t = CORE.seTabs.find(z => z.profileId === name);
    if (t) {
        t.overrides = JSON.parse(JSON.stringify(body));
        t._ovSnap = JSON.parse(JSON.stringify(body));
        t.workVals = Object.assign({}, CORE.seBaseVals, JSON.parse(JSON.stringify(body)));
        t.origVals = Object.assign({}, CORE.seBaseVals, JSON.parse(JSON.stringify(body)));
        t.dirty = new Set();
        if (t.id === CORE.seActiveTab) {
            seRestoreTab(t);
            renderEditorFields(document.getElementById('se-fields'));
        }
    }
    return true;
}

return {
    seBasePayload, seProfilePayload, refreshDivergence,
    renderDivergenceBanner, seDivDiffText,
    seDivergenceSyncBtn, seSyncBaseToProfiles, seWriteProfileSettings,
};
});
