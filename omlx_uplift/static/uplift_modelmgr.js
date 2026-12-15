/* Uplift MODEL MANAGER — facade (SPLIT-2 2026-10-01). The page was split
   user-gated into: uplift_inspector.js (RL-2 modal), uplift_mmchips.js
   (row chips/alias tree/DELETE ops), uplift_mmtemplates.js (templates
   box + filter listeners), uplift_mmtable.js (table, sort, flags,
   confirm dialog) and uplift_mmeditor.js (settings editor, profiles,
   templates editing, divergence). This file only assembles the stable
   window.Uplift.modelmgr surface consumed by uplift.js/boot/helper/feed/
   reqsearch. Load order (index.html): ...inspector, mmchips,
   mmtemplates, mmtable, modelmgr(facade), ... */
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
    openInspector: (...a) => window.Uplift.inspector.open(...a),
    get adminModels() { return S.adminModels; },
    get seModel() { return E() ? E().seModel : null; },
    confirmDialog: (...a) => T().confirmDialog(...a),
};
P().init();
})();
