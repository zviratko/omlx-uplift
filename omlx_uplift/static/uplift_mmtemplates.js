/* SPLIT-2 stage 3 (uplift_modelmgr.js split): the Global templates box
   and the Models-tab filter controls. Editor-side calls (confirmDialog,
   openEditor) late-bind through the modelmgr facade — init() runs from
   the facade tail, listener bodies at user-interaction time. Exports
   window.Uplift.mmTemplates. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const $ = D.$;
const API = window.Uplift.state.API;
const S = window.Uplift.state;
const MM_GLUE = { fetchJson: D.fetchJson, cell: D.cell };
const MMF = {
    get confirmDialog() { return (...a) => window.Uplift.modelmgr.confirmDialog(...a); },
    get openEditor() { return (...a) => window.Uplift.modelmgr.openEditor(...a); },
    get closeEditor() { return (...a) => window.Uplift.modelmgr.closeEditor(...a); },
    get render() { return (...a) => window.Uplift.modelmgr.render(...a); },
    get seModel() { return window.Uplift.modelmgr.seModel; },
};
/* Global templates (global_templates.json): slim model-style rows. The old
   description+date view said nothing useful (round 5) — a template is a
   settings bundle, so the row gets EDIT (opens the same editor on the
   template) and DELETE SETTINGS (removes the stored bundle). */
/* POLL-BATCH: the template list changes only through writes (this box's
   own DELETE, the editor's template save — both invalidate) or externally
   (caught on tab entry, which renders force). The soft 8 s Manager tick
   repaints from cache instead of refetching. */
const TPL_TTL_MS = 60000;
/* UP-30 two-step delete state machine — same shape as uplift_mmeditor.js
   nextDeleteState (classic templateDeleteConfirm + delete_yes/no pills,
   _modal_model_settings.html:139-154): 'ask' arms, 'no' disarms, 'yes'
   fires ONLY while armed. Kept per-row (cur boolean), one row per
   template. Pinned by tests/u30-profile-management.test.cjs. */
function u30DelState(cur, ev) {
    if (ev === 'ask') return true;
    if (ev === 'no') return false;
    if (ev === 'yes') return cur ? 'FIRE' : false;
    return !!cur;
}
let _tpl = null, _tplAt = 0;
function renderTemplatesBox(force) {
    const host = $('ms-templates');
    if (!host) return;
    const paint = (templates) => {
        host.innerHTML = '';   // empty string + static markup only, no user data
        if (!templates.length) { D.emptyMsg(host, C.t('uplift.mm.no_templates')); return; }
        // FE-6: hand the list to the editor via the module store
        const _md = window.Uplift.mmData; if (_md) _md.templates = templates;
        else S._mmTemplates = templates;
        for (const t of templates) {
            const row = document.createElement('div'); row.className = 'urow admin tpl';
            const name = document.createElement('span'); name.className = 'uname';
            const head1 = document.createElement('span'); head1.className = 'nrow1';
            const badge = document.createElement('span');
            badge.className = 'typebadge t-tpl'; badge.textContent = C.tf('uplift.mm.template_badge', 'TEMPLATE');
            const nmain = document.createElement('span'); nmain.className = 'nmain';
            const uid = MM_GLUE.cell(t.display_name || t.name); uid.className = 'uid';
            // round 8 item 4: show the friendly name like models do — the
            // raw t-… id is an internal key (shown in EDIT/delete dialogs)
            uid.title = t.name;
            nmain.append(badge, uid);   // round 6 item 10: no copy icon for the internal id. Template rows are NOT model cards — CARD-1's name-first order applies to #model-admin rows only, by the user's 'nothing else moves' guard.
            const desc = MM_GLUE.cell(t.description || ''); desc.className = 'dim umeta tpl-desc';
            head1.append(desc);
            name.append(nmain, head1);
            const box = document.createElement('span');
            box.className = 'settings-box hrow tpl-box solo';
            const aDel = document.createElement('span'); aDel.className = 'act-col';
            const del = document.createElement('button');
            del.className = 'se-btn act danger'; del.textContent = C.tf('uplift.mm.delete_settings', 'DELETE SETTINGS');
            del.title = C.tf('uplift.ui.delete_global_template',
                'Delete this global template (stored settings bundle)');
            // UP-30 (classic template pills :139-154): TWO-STEP inline
            // delete — the trash arms a Yes/No pair right on the row
            // (models.manager.delete_yes/no), a click elsewhere on No
            // re-arms. No dialog, no window.confirm; one armed row at a
            // time is per-row state, matching classic's templateDeleteConfirm.
            const yes = document.createElement('button');
            yes.className = 'se-btn act danger';
            yes.textContent = C.tf('models.manager.delete_yes', 'Yes');
            yes.hidden = true;
            const no = document.createElement('button');
            no.className = 'se-btn act';
            no.textContent = C.tf('models.manager.delete_no', 'No');
            no.hidden = true;
            let armed = false;
            const paintDel = () => {
                del.hidden = armed; yes.hidden = !armed; no.hidden = !armed;
            };
            del.onclick = () => { armed = u30DelState(false, 'ask'); paintDel(); };
            no.onclick = () => { armed = u30DelState(armed, 'no'); paintDel(); };
            yes.onclick = async () => {
                if (u30DelState(armed, 'yes') !== 'FIRE') {
                    armed = false; paintDel(); return;
                }
                armed = false; paintDel();
                try {
                    await D.deleteJson(`${API}/admin/api/profile-templates/${encodeURIComponent(t.name)}`);
                    _tpl = null;   // POLL-BATCH: a delete IS a write — invalidate
                    renderTemplatesBox(true);
                } catch (e) {
                    D.toast(D.errText(e), 'error');
                }
            };
            aDel.append(del, yes, no);
            const aEdit = document.createElement('span'); aEdit.className = 'act-col right';
            const ed = document.createElement('button');
            ed.className = 'se-btn act edit'; ed.textContent = C.tf('uplift.voices.edit', 'EDIT');
            ed.title = C.tf('uplift.ui.edit_global_template', 'Edit this template');
            ed.onclick = () => MMF.openEditor(null, null, t.name);
            aEdit.append(ed);
            box.append(aDel, document.createElement('span'), aEdit);
            row.append(name, box);
            host.append(row);
        }
    };
    if (_tpl && !force && Date.now() - _tplAt <= TPL_TTL_MS) { paint(_tpl); return; }
    MM_GLUE.fetchJson(`${API}/admin/api/profile-templates`)
        .then(d => d.templates || []).catch(() => []).then(templates => {
            _tpl = templates; _tplAt = Date.now();
            paint(templates);
        });
}
function init() {
    $('ma-filter').oninput = () => {
        // the filter felt dead while the editor was open: close the editor on filter
        if (MMF.seModel) MMF.closeEditor();
        MMF.render(true);
    };
    $('ma-type').onchange = () => { if (MMF.seModel) MMF.closeEditor(); MMF.render(true); };
    $('ma-only-loaded').onchange = () => { if (MMF.seModel) MMF.closeEditor(); MMF.render(true); };
    $('ma-only-fav').onchange = () => { if (MMF.seModel) MMF.closeEditor(); MMF.render(true); };
    $('ma-present-only').onchange = () => { if (MMF.seModel) MMF.closeEditor(); MMF.render(true); };
}

window.Uplift.mmTemplates = { render: renderTemplatesBox, init: init,
    // POLL-BATCH: write paths that create templates OUTSIDE the box (the
    // editor's snapshot-to-template POST) must invalidate the cache too.
    invalidate: () => { _tpl = null; },
    // UP-30 test seam (no runtime consumer): the two-step delete machine
    _u30: { u30DelState } };
})();
