/* Model manager facade. runSecondary loads chips and templates before
   the table and facade. The editor and inspector load on first use. */
(function () {
'use strict';
const S = window.Uplift.state;
/* FE-6 step 4: every sibling read happens AT CALL time — the old eager
   consts (mmTable, mmTemplates, mmEditor, inspector.open) pinned the
   script order in index.html; the facade now only requires that the
   module exists by the first user action. */
const T = () => window.Uplift.mmTable;
const P = () => window.Uplift.mmTemplates;
const E = () => window.Uplift.mmEditor;
const D = window.UpliftDom;
const C = window.UpliftCore;
const $ = D.$;

/* Editor part files, loaded before the core uplift_mmeditor.js.
   Same list as EDITOR_FILES in tests/static-src.cjs (a node test pins both). */
const EDITOR_PARTS = ['./uplift_mmeditor_controls.js', './uplift_mmeditor_fields.js',
                      './uplift_mmeditor_divergence.js', './uplift_mmeditor_profiles.js',
                      './uplift_mmeditor_apply.js'];

window.Uplift.modelmgr = {
    render: (...a) => T().render(...a),
    renderTemplates: (...a) => P().render(...a),
    openEditor: (...a) => {
        if (E()) return E().openEditor(...a);
        return Promise.all(EDITOR_PARTS.map(f => D.loadScript(f)))
            .then(() => (E() ? null : D.loadScript('./uplift_mmeditor.js')))
            .then(() => E().openEditor(...a));
    },
    closeEditor: (...a) => E() && E().closeEditor(...a),
    openInspector: (...a) => window.Uplift._reqGlue.openInspector(...a),
    get adminModels() { return S.adminModels; },
    get seModel() { return E() ? E().seModel : null; },
    confirmDialog: (...a) => T().confirmDialog(...a),
};
/* The prune dialog lives in uplift_helper.js, which only Models/Helper loads
   on entry - so the Manager button fetches it on the first click. */
async function openPrune() {
    const b = $('btn-prune');
    if (b.disabled) return;
    b.disabled = true;
    try {
        if (!window.Uplift.helper) await D.loadScript('./uplift_helper.js');
        await window.Uplift.helper.openPruneDialog();
    } catch (err) {
        D.toast(C.tf('uplift.helper.prune_check_fail', 'prune check failed: ') + D.errText(err), 'error');
    } finally { b.disabled = false; }
}
/* Classic's Manager "Reload" (POST /admin/api/reload): re-reads the model
   settings, scans the model folders again and preloads pinned models. The
   server unloads EVERY model first, so ask when that would stop one. */
async function rescanModels() {
    const b = $('btn-rescan');
    if (b.disabled) return;
    b.disabled = true;
    b.setAttribute('aria-busy', 'true');
    b.textContent = C.tf('uplift.models.rescanning', 'Rescanning\u2026');
    try {
        const list = async () => (await D.fetchJson(`${S.API}/admin/api/models`)).models || [];
        const live = (await list()).filter(m => m.loaded || m.is_loading).map(m => m.id);
        if (live.length && !window.confirm(C.tf('uplift.models.rescan_confirm',
            'Rescanning unloads all models and stops their running requests. Loaded now: {models}. Continue?',
            { models: live.join(', ') }))) return;
        const r = await D.postJson(`${S.API}/admin/api/reload`);
        const n = (await list()).length;
        D.toast(C.tf('uplift.models.rescan_done', 'Rescan finished: {n} models found', { n }));
        if (r.settings_error) D.toast(C.tf('uplift.models.rescan_settings_error',
            'Settings for new models could not be saved: {error}', { error: r.settings_error }), 'error');
        T().render(true);
    } catch (err) {
        D.toast(C.tf('uplift.models.rescan_fail', 'Rescan failed: {error}', { error: D.errText(err) }), 'error');
    } finally {
        b.disabled = false;
        b.removeAttribute('aria-busy');
        b.textContent = C.tf('uplift.models.rescan_btn', 'Rescan model folder');
    }
}
$('btn-prune').onclick = openPrune;
$('btn-rescan').onclick = rescanModels;
P().init();
})();
