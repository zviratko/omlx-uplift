/* Editor part: runtime and request divergence banners and base-to-profiles
   sync actions (U85).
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
const seBaseEditKeys = (...a) => CORE.seBaseEditKeys(...a);
const seCaptureTab = (...a) => CORE.seCaptureTab(...a);
const seIsBaseTab = (...a) => CORE.seIsBaseTab(...a);
const seRenderTabs = (...a) => CORE.seRenderTabs(...a);
const seRestoreTab = (...a) => CORE.seRestoreTab(...a);
const seUpdateSaveBtn = (...a) => CORE.seUpdateSaveBtn(...a);

/* ---- item 4: RUNTIME DIVERGENCE ----------------------------------------
   A profile whose effective settings (base merged with the profile's
   overrides) have a runtime signature different from the base's forces a
   model reload whenever its alias / exposed API name is hit. Compute the
   diff for every stored profile and show a banner with a (show) expander. ---- */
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
    // REQ-DIV: the same preview for request-time keys. baseP is built from
    // the base tab's QUEUED state, so a not-yet-saved base edit that WOULD
    // make a snapshot stale warns before the SAVE, not after.
    const reqOut = [];
    for (const p of (MM_DATA.profiles || [])) {
        const diff = S.requestDiff(baseP, p.settings || {}, CORE.seFormModel, CORE.SE_GS);
        if (diff.length)
            reqOut.push({ name: p.name, display_name: p.display_name || p.name,
                          api_name: p.api_name || null, diff });
    }
    MM_DATA.reqDivergence = reqOut;
    renderDivergenceBanner();
    renderReqDivergenceBanner();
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
    const names = diverging.map(d => d.api_name || d.display_name).join(', ');
    line.textContent = '\u26a0 ' + C.tf('uplift.se.runtime_divergence', 'RUNTIME DIVERGENCE') + ' \u2014 ';
    const b = document.createElement('b');
    b.textContent = diverging.length === 1
        ? C.tf('uplift.se.divergence.one', 'profile ') + names
        : C.tf('uplift.se.divergence.many', 'profiles ') + names;
    const expl = document.createElement('span');
    expl.textContent = C.tf('uplift.se.divergence.expl',
        ' differ from the base model in load-time settings. Calling their API name reloads the model.');
    const show = document.createElement('button');
    show.type = 'button'; show.className = 'se-btn se-div-show';
    show.textContent = C.tf('uplift.se.divergence.show', '(show)');
    show.onclick = () => {
        const det = panel.querySelector('.se-div-detail');
        if (det) { det.remove(); show.textContent = C.tf('uplift.se.divergence.show', '(show)'); return; }
        show.textContent = C.tf('uplift.se.divergence.hide', '(hide)');
        panel.querySelector('.se-divergence').append(seDivergenceDetail(diverging));
    };
    line.append(b, expl, show);
    // DIV-3 (user 2026-10-09): offer to eliminate the divergence the other
    // way around — adopt the base model's load-time values in every
    // diverging profile — instead of only warning about it.
    // U85: the PRIMARY verb is applying just the queued base edits; the
    // full reset stays reachable but secondary.
    const apply = seDivergenceEditApplyBtn(panel);
    if (apply) line.append(apply);
    line.append(seDivergenceSyncBtn(diverging, panel));
    host.append(line);
}
/* Two-step arm/confirm button (the write overwrites stored profile
   settings, so it needs an informed confirmation naming what it touches;
   confirmDialog cannot host it — its OK handler closes the editor).
   The sync deletes the diverging load-time keys from each profile's
   SPARSE overrides, i.e. the profile INHERITS them from the base again —
   the same mechanic as reverting a field on a profile tab, and exactly
   why the divergence disappears (effective value = base value). Keys a
   profile keeps because they do not feed the runtime signature (sampling,
   thinking, ...) are untouched; a profile deliberately differing in a
   load-time value is served by NOT clicking this. */
function renderReqDivergenceBanner() {
    const panel = document.querySelector('.modal.editor');
    if (!panel) return;
    let host = panel.querySelector('.se-reqdivergence');
    const fields = panel.querySelector('#se-fields');
    if (!fields) return;
    const diverging = MM_DATA.reqDivergence || [];
    if (!diverging.length) { if (host) host.remove(); return; }
    if (!host) {
        host = document.createElement('div');
        host.className = 'se-reqdivergence';
        fields.prepend(host);
    }
    host.textContent = '';
    const line = document.createElement('div');
    line.className = 'se-div-head';
    const names = diverging.map(d => d.api_name || d.display_name).join(', ');
    line.textContent = '\u26a0 ' + C.tf('uplift.se.request_divergence', 'REQUEST DIVERGENCE') + ' \u2014 ';
    const b = document.createElement('b');
    b.textContent = diverging.length === 1
        ? C.tf('uplift.se.divergence.one', 'profile ') + names
        : C.tf('uplift.se.divergence.many', 'profiles ') + names;
    const expl = document.createElement('span');
    expl.textContent = C.tf('uplift.se.reqdivergence.expl',
        ': request-time values here differ from the base model. A profile keeps its own snapshot; the change shown reflects the base settings queued right now.');
    const show = document.createElement('button');
    show.type = 'button'; show.className = 'se-btn se-div-show';
    show.textContent = C.tf('uplift.se.divergence.show', '(show)');
    show.onclick = () => {
        const det = host.querySelector('.se-div-detail');
        if (det) { det.remove(); show.textContent = C.tf('uplift.se.divergence.show', '(show)'); return; }
        show.textContent = C.tf('uplift.se.divergence.hide', '(hide)');
        host.append(seDivergenceDetail(diverging));
    };
    line.append(b, expl, show);
    const applyR = seDivergenceEditApplyBtn(panel);
    if (applyR) line.append(applyR);
    line.append(seDivergenceSyncBtn(diverging, panel, true));
    host.append(line);
}
function seDivergenceSyncBtn(diverging, panel, isReq) {
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'se-btn se-div-show se-div-sync';
    const label = () => C.tf('uplift.se.divergence.sync', 'SYNC BASE → PROFILES');
    let armed = false, timer = null;
    const disarm = () => { armed = false; btn.textContent = label();
                           btn.classList.remove('restart');
                           if (timer) { clearTimeout(timer); timer = null; } };
    btn.textContent = label();
    btn.title = C.tf('uplift.se.divergence.sync.title',
        'Reset differing load-time settings on these profiles to match the base model so they inherit from it again. Other overrides stay untouched. RESETS ALL DIFFERING VALUES, not just your current edits - to push only one edited value, use APPLY BASE EDITS.');
    if (isReq) btn.title = C.tf('uplift.se.reqdivergence.sync.title',
        'Clear differing request-time values from these profiles so they inherit the base model again. Other profile settings stay untouched, and pending base edits are NOT saved. RESETS ALL DIFFERING VALUES, not just your current edits - to push only one edited value, use APPLY BASE EDITS.');
    btn.onclick = async () => {
        if (!armed) {
            armed = true;
            btn.classList.add('restart');
            btn.textContent = C.tf('uplift.se.divergence.sync.confirm',
                'CONFIRM - sync ') + diverging.map(d => d.api_name || d.display_name).join(', ');
            timer = setTimeout(disarm, 6000);
            return;
        }
        disarm();
        btn.disabled = true;
        const names = diverging.map(d => d.api_name || d.display_name).join(', ');
        try {
            const n = await seSyncBaseToProfiles(diverging, isReq);
            if (n) MM_GLUE.toast(C.tf(isReq ? 'uplift.se.reqdivergence.synced'
                                            : 'uplift.se.divergence.synced',
                isReq ? 'Base request-time settings synced to '
                      : 'Base load-time settings synced to ') + n + ' profile(s): ' + names);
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
async function seSyncBaseToProfiles(diverging, isReq) {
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
/* U85 (user 2026-10-12): profiles are MEANT to diverge — that is their
   point — so the full RESET sync above is demoted (secondary button, its
   title says plainly that it resets ALL diverging values). This is the
   verb the user actually wants: take ONLY the keys just edited on the
   base and push their current values into the chosen profiles. The write
   is an explicit override (not inheritance): a profile keeps tracking
   deliberately — divergence stays possible; the user diverges a value
   again on the profile tab whenever they want. */
async function seApplyBaseEditsToProfiles(edits, vals, targets) {
    if (!CORE.seModel) throw new Error('no model loaded in editor');
    const fields = await MM_GLUE.modelSettingsFields();
    const full = window.UpliftModelSpec.buildPayload(vals || CORE.seValues, CORE.seFormModel);
    const kwargsEdited = edits.has('chat_template_kwargs');
    // TQ-FAMILY (user 2026-12-04): pushing a turboquant knob without its
    // master switch can land a dead override - the profile may store
    // enabled=false from an older base state, and scheme/bits are then
    // ignored at request time. Carry the master along whenever any family
    // member is edited, so the applied values actually take effect.
    const pushKeys = new Set(edits);
    if ([...edits].some(k => k.startsWith('turboquant_kv_')))
        pushKeys.add('turboquant_kv_enabled');
    let n = 0;
    for (const p of targets) {
        const ov = JSON.parse(JSON.stringify(p.settings || {}));
        for (const k of pushKeys) {
            if (k === 'chat_template_kwargs' || k === 'forced_ct_kwargs') continue;
            if (full[k] === undefined) continue;
            if (full[k] === null) { delete ov[k];
                for (const t of (SE_LEGACY_TWINS[k] || [])) delete ov[t]; }
            else ov[k] = full[k];
        }
        if (kwargsEdited) {
            if (full.chat_template_kwargs == null) delete ov.chat_template_kwargs;
            else ov.chat_template_kwargs = full.chat_template_kwargs;
            if (full.forced_ct_kwargs == null) delete ov.forced_ct_kwargs;
            else ov.forced_ct_kwargs = full.forced_ct_kwargs;
        }
        n += await seWriteProfileSettings(p.name, p.display_name || p.name, ov, fields) ? 1 : 0;
    }
    CHIPS.clearProfileCache(CORE.seModel);
    return n;
}
/* One profile settings write + open-tab re-base, shared by BOTH sync
   verbs (U85: 'if U84 landed first, reuse its per-tab commit helper' —
   this is that shared commit seam). The PUT carries the profile's other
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
    // re-based values — both sync verbs confirm by name first, so trading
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
/* The primary U85 verb, rendered in BOTH divergence banners whenever the
   base tab holds queued edits: click opens a checkbox list of the stored
   profiles (default: EVERY profile ticked — follow-up user report
   2026-10-12: a profile appearing pre-deselected read as "not targeted";
   the verb's subject is all profiles of this base, untick to exclude),
   the key list in the confirm tooltip (write-before-confirm honesty:
   nothing is written until CONFIRM in the picker), then APPLY. */
function seDivergenceEditApplyBtn(panel) {
    const edits = seBaseEditKeys();
    if (!edits || !(MM_DATA.profiles || []).length) return null;
    const wrap = document.createElement('span');
    wrap.className = 'se-div-apply';
    const keyList = [...edits].join(', ');
    const mkBtn = () => {
        const btn = document.createElement('button');
        btn.type = 'button'; btn.className = 'se-btn se-div-show';
        btn.textContent = C.tf('uplift.se.editsync.apply', 'APPLY BASE EDITS \u2192 PROFILES');
        btn.title = C.tf('uplift.se.editsync.apply.title',
            'Push ONLY the values you just edited on the base model into the checked profiles as overrides. Every other profile setting stays as it is, including existing differences.')
            + ' [' + keyList + ']';
        btn.onclick = openPicker;
        return btn;
    };
    const close = () => { wrap.textContent = ''; wrap.append(mkBtn()); };
    const openPicker = () => {
        wrap.textContent = '';
        const det = document.createElement('span');
        det.className = 'se-div-apply-pick';
        const boxes = [];
        for (const p of (MM_DATA.profiles || [])) {
            const l = document.createElement('label');
            const cb = document.createElement('input');
            cb.type = 'checkbox'; cb.value = p.name;
            cb.checked = true;   // default: every profile ticked; untick to exclude
            l.append(cb, ' ' + (p.api_name || p.display_name || p.name));
            det.append(l); boxes.push(cb);
        }
        const ok = document.createElement('button');
        ok.type = 'button'; ok.className = 'se-btn restart';
        ok.textContent = C.tf('uplift.se.editsync.confirm',
            'CONFIRM - apply these base values to the checked profiles');
        ok.title = C.tf('uplift.se.editsync.keys', 'Keys: ') + keyList;
        const cancel = document.createElement('button');
        cancel.type = 'button'; cancel.className = 'se-btn se-div-show';
        cancel.textContent = C.tf('uplift.se.editsync.cancel', '(cancel)');
        ok.onclick = async () => {
            const names = boxes.filter(c => c.checked).map(c => c.value);
            if (!names.length) { MM_GLUE.toast(C.tf('uplift.se.editsync.none',
                'check at least one profile')); return; }
            ok.disabled = true; cancel.disabled = true;
            const targets = (MM_DATA.profiles || []).filter(p => names.includes(p.name));
            try {
                seCaptureTab();   // the queued base edits must be current
                const bt = CORE.seTabs.find(z => z.id === 'base');
                const vals = seIsBaseTab() ? CORE.seValues : (bt && bt.workVals) || CORE.seValues;
                const n = await seApplyBaseEditsToProfiles(edits, vals, targets);
                MM_GLUE.toast(C.tf('uplift.se.editsync.applied',
                    'Base edits applied to ') + n + ' profile(s): ' + names.join(', ')
                    + ' \u00b7 ' + keyList);
            } catch (err) {
                MM_GLUE.toast(C.tf('uplift.toast.action_failed',
                    { action: 'apply base edits to profiles', msg: D.errText(err) }));
            }
            refreshDivergence();
            seRenderTabs(panel);
            seUpdateSaveBtn();
            if (panel.isConnected) renderDivergenceBanner();
        };
        cancel.onclick = close;
        det.append(ok, cancel);
        wrap.append(det);
    };
    wrap.append(mkBtn());
    return wrap;
}
function seDivergenceDetail(diverging) {
    const det = document.createElement('div');
    det.className = 'se-div-detail';
    for (const d of diverging) {
        const h = document.createElement('div');
        h.className = 'se-div-prof';
        h.textContent = (d.api_name ? d.api_name + ' — ' : '') + d.display_name;
        det.append(h);
        for (const row of d.diff) {
            const r = document.createElement('div');
            r.className = 'se-div-row';
            const k = document.createElement('span'); k.className = 'se-div-k';
            k.textContent = row.key;
            const v1 = document.createElement('span'); v1.textContent = MM_GLUE.gsDisplay(row.base);
            const arrow = document.createElement('span'); arrow.textContent = ' → ';
            const v2 = document.createElement('span'); v2.className = 'se-div-new';
            v2.textContent = MM_GLUE.gsDisplay(row.other);
            r.append(k, v1, arrow, v2);
            det.append(r);
        }
    }
    return det;
}

return {
    seBasePayload, seProfilePayload, refreshDivergence,
    renderDivergenceBanner, renderReqDivergenceBanner,
    seDivergenceSyncBtn, seSyncBaseToProfiles, seApplyBaseEditsToProfiles,
    seWriteProfileSettings, seDivergenceEditApplyBtn, seDivergenceDetail,
};
});
