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
P().init();
})();
