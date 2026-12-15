/* Editor part: spec-driven form controls, gating, vertical section rail,
   model-type family banner, and REQ-DIV inherited-row tagging.
   Part of the model settings editor: uplift_mmeditor.js calls this factory
   once with a bridge (CORE) to its helpers and live state. Code moved from
   uplift_mmeditor.js without behaviour change. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory;
    else (root.UpliftEditorParts = root.UpliftEditorParts || {}).controls = factory;
})(typeof window !== 'undefined' ? window : (typeof self !== 'undefined' ? self : this), function (CORE) {
'use strict';

const C = CORE.C;
const MM_GLUE = CORE.MM_GLUE;
const SE_INHERIT_KEYS = CORE.SE_INHERIT_KEYS;
const seDirtyKeys = (...a) => CORE.seDirtyKeys(...a);
const seEffLive = (...a) => CORE.seEffLive(...a);
const seIsBaseTab = (...a) => CORE.seIsBaseTab(...a);
const seIsRuntimeKey = (...a) => CORE.seIsRuntimeKey(...a);
const seMarkPendingRows = (...a) => CORE.seMarkPendingRows(...a);
const seOvSnap = (...a) => CORE.seOvSnap(...a);
const seTab = (...a) => CORE.seTab(...a);
const seUpdateSaveBtn = (...a) => CORE.seUpdateSaveBtn(...a);

function seBind(kind, key, opts) {
    /* one labeled field bound to seValues[key]; matches classic addRow() but
       writes the modelspec state shape and supports selects/options/text */
    const label = document.createElement('label');
    label.className = 'se-row';
    const name = document.createElement('span');
    // localize by field key; the passed literal is the English fallback
    name.textContent = C.tf('uplift.se.' + key, opts && opts.label ? opts.label : key);
    // SYNC-1 run 21 (upstream faafcf15 #5155): classic marks the
    // numerics-changing A8 row with an amber chip next to the label.
    // opts.badge paints the same element, already-resolved text.
    if (opts && opts.badge) {
        const qb = document.createElement('span');
        qb.className = 'se-qual-badge';
        qb.textContent = opts.badge;
        name.append(' ', qb);
    }
    // FE-6 step 1: DOM shapes come from uplift_widgets.js (golden-pinned
    // by tests/widgets-registry.test.cjs); kind normalization + event name
    // ride back from the builder. Host keeps ALL state rules below.
    const w = window.UpliftWidgets.build(kind, {
        // inheritable kinds read the tab's OVERRIDES map, not seValues —
        // same source v1's three inheritable branches used
        value: kind.startsWith('inheritable-')
            ? (seTab() && seTab().overrides[key])
            : CORE.seValues[key],
        options: opts && opts.options
            ? opts.options.map(o => ({ value: o.value,
                text: C.tf('uplift.se.' + key + '.opt.' + o.value,
                           o.label != null ? o.label : o.value) }))
            : null,
        selected: CORE.seValues[key],
        picker: (opts && opts.picker) ? CORE.seValues[key] : null,
        min: opts && opts.min, max: opts && opts.max, step: opts && opts.step,
        checked: CORE.seValues[key] === true,
        baseVal: CORE.seBaseVals ? CORE.seBaseVals[key] : undefined,
        // mmeditor numbers ALWAYS carry the U3 hint (v1): pass '' to opt
        // into the '(default)' fallback, never leave the rule un-armed
        effHint: (opts && opts.effHint !== undefined) ? opts.effHint : '',
    });
    let input = w.el;
    kind = w.kind;                      // inheritable-* normalize like v1
    if (opts && opts.disabled) input.disabled = true;
    const evt = (kind === 'textarea' || kind === 'text' || kind === 'number') ? 'input' : 'change';
    input.addEventListener(evt, () => {
        const t = seTab();
        if (kind === 'bool') CORE.seValues[key] = input.checked;
        else if (kind === 'number') {
            // inheritable numbers keep "" = inherit (undefined), otherwise value
            if (input.value === '') CORE.seValues[key] = (t && t.id !== 'base') ? undefined : null;
            else CORE.seValues[key] = Number(input.value);
        }
        else if (kind === 'select') {
            // U41: numeric selects (turboquant bits) must store numbers —
            // the runtime signature compares values, not strings. Model ids
            // and '' are not finite numbers and stay strings.
            const nv = Number(input.value);
            CORE.seValues[key] = input.value !== '' && Number.isFinite(nv) ? nv : input.value;
        }
        else CORE.seValues[key] = input.value;
        // inherited-bool tri-state maps '' -> undefined (inherit)
        if (input.tagName === 'SELECT' && input.dataset.inherit === '1')
            CORE.seValues[key] = input.value === '' ? undefined : input.value === 'true';
        // keep the tab override map live so re-renders show typed values
        if (t && t.id !== 'base') {
            if (CORE.seValues[key] === undefined) delete t.overrides[key];
            else t.overrides[key] = CORE.seValues[key];
        }
        // dirty marking against the tab's ORIGINAL baseline (for inheritable
        // profile fields the original is the STORED override, possibly absent)
        const lab2 = input.closest('label.se-row');
        if (lab2) {
            const orig = (t && t.id !== 'base' && SE_INHERIT_KEYS.has(key))
                ? seOvSnap(t)[key]
                : (t && t.origVals ? t.origVals[key] : CORE.seOrig[key]);
            // FE-4: visuals via the shared dirty machine (uplift_dirty.js)
            const changed = window.UpliftDirty.applyRowState({
                orig, cur: CORE.seValues[key], row: lab2,
                isSecret: MM_GLUE.SECRET_KEYS.has(key),
                isRestart: seIsRuntimeKey(key),
                display: MM_GLUE.gsDisplay });
            if (changed) t && t.dirty.add(key); else t && t.dirty.delete(key);
        }
        seEffLive(key, input);   // EFF-1: typed value hides the fallback hint
        seUpdateSaveBtn();
        if (opts && opts.onChange) opts.onChange(CORE.seValues);
        // UX-2: a master toggle flips its gated subtree live — no form
        // re-render, every control keeps its slot
        else seRefreshGates(document.getElementById('se-fields') || document);
    });
    label.dataset.key = key;
    if (input.tagName === 'SELECT' && ['true','false',''].includes(input.value)
        && opts && opts.inherit) input.dataset.inherit = '1';
    const slot = document.createElement('span'); slot.className = 'se-slot';
    const rd = document.createElement('span'); rd.className = 'diff-out'; rd.hidden = true;
    const o = document.createElement('span'); o.className = 'diff-o';
    o.title = C.tf('uplift.ui.click_to_revert', 'Click to revert');
    o.onclick = (ev) => {
        ev.preventDefault();
        const t = seTab(); if (!t) return;
        const origV = (t.id !== 'base' && SE_INHERIT_KEYS.has(key))
            ? seOvSnap(t)[key]
            : ((t.origVals || CORE.seOrig)[key]);
        CORE.seValues[key] = origV === undefined ? (t.id !== 'base' ? undefined : CORE.seOrig[key]) : origV;
        t.dirty.delete(key);
        if (t.id !== 'base') {
            // revert an override back to inherit/original override
            if (origV === undefined) delete t.overrides[key];
            else t.overrides[key] = origV;
        }
        // FE-6 step 3: write the reverted value back into THIS control and
        // clear this row's marks — v1 rebuilt every field (scroll jump, and
        // any other half-typed value re-rendered from stale tab state).
        if (input.type === 'checkbox') input.checked = !!CORE.seValues[key];
        else input.value = CORE.seValues[key] == null ? '' : CORE.seValues[key];
        window.UpliftDirty.applyRowState({
            orig: origV, cur: CORE.seValues[key], row: label,
            isSecret: MM_GLUE.SECRET_KEYS.has(key),
            isRestart: seIsRuntimeKey(key),
            display: MM_GLUE.gsDisplay });
        seEffLive(key, input);   // EFF-1: reverting to empty re-shows the hint
        // UX-2: a revert of a master switch must re-grey its gated family
        seRefreshGates(document.getElementById('se-fields') || document);
        seUpdateSaveBtn();
    };
    // the NEW value is the live input itself; the slot only carries the
    // |original| chip pointing at it, so the input never jumps
    rd.append(o, document.createTextNode('→'));
    // ...except checkboxes: an unchecked box reads as NOTHING, so the user
    // saw 'true → ⍰' on every toggle. Give checkbox rows an explicit
    // new-value chip (filled by UpliftDirty.applyRowState via .diff-n).
    if (input.type === 'checkbox') {
        const n = document.createElement('span'); n.className = 'diff-n';
        rd.append(n);
    }
    slot.append(rd);
    const ctlBox = document.createElement('span'); ctlBox.className = 'se-ctl';
    ctlBox.append(input);
    label.append(name, slot, ctlBox);
    // item 8: every control whose key feeds the engine runtime signature is a
    // reload trigger on a loaded model — badge it at definition, all fields.
    if (key === 'model_type_override' || window.UpliftModelSpec.RUNTIME_SETTING_KEYS.has(key))
        name.append(' ', seReloadBadge([key]));
    else if (key === 'max_context_window' && window.UpliftModelSpec.yarnFamily(CORE.seFormModel))
        // CONDITIONAL: on these families a window past the native one is
        // baked into the rope tables at load. Rendered whenever it CAN apply
        // (never toggled per keystroke — dirty state must not move the form),
        // with the bound spelled out so the badge is true either way.
        name.append(' ', seReloadBadge([key],
            C.tf('uplift.se.ctx.reload_title',
                'A context window above the model default rebuilds the loaded '
                + 'engine (model reload); one at or below it applies live.')));
    else if ((key === 'specprefill_enabled' || key === 'specprefill_draft_model')
            && seIsBaseTab()
            && window.UpliftModelSpec.specprefillReloadPossible(
                CORE.seFormModel, CORE.seOrig || {}))
        // CONDITIONAL (SYNC-1 run 34, #5562): rendered whenever it CAN apply
        // — a stored draft or an ANE-k2 model. Same rule as the ctx badge.
        name.append(' ', seReloadBadge([key], C.tf('uplift.se.specprefill.reload_title',
            'Picking a first drafter applies live; changing or clearing the '
            + 'loaded one releases it only on a model reload.')));
    if (opts && opts.hint) {
        const h = document.createElement('small');
        h.className = 'se-hint';
        h.textContent = C.tf('uplift.se.' + key + '.hint', opts.hint);
        label.append(h);
    }
    return label;
}

/* UX-2 (user 2026-10-03): dependent controls are ALWAYS rendered and
   greyed while their master switch is off — never popped into existence.
   The old pattern re-rendered the whole form on every master toggle: the
   checkbox jumped into a different box ('the section insides change
   places'), a full-width row2 shoved its neighbour to the next line
   (TurboQuant vs 'SSD n-gram offload'), and on a profile tab the
   re-render rebuilt from a stale workVals snapshot, so the toggle snapped
   back (DFlash bug). Mark the host subtree with its master key instead;
   seRefreshGates() enables/disables it in place. */
function seGate(host, key) {
    host.dataset.gate = key;
    return host;
}
/* UX-5 (user 2026-10-03): a master toggle and its dependent knobs are ONE
   family band. The band spans the pair grid and reuses the parent's column
   tracks via subgrid, so the knob sits on the master's line in exactly the
   column every other row aligns to, and auto-flow can never scatter them
   diagonally (UX-4's loose cells did). Tint + accent trunk carry the
   grouping distinction (UX-3 destroyed the child rows and broke the grid;
   do not resurrect either). Knobs keep their own .se-row: own label, hint,
   |original| chip and reload badge; data-gate lets seRefreshGates() grey +
   disable them in place. */
function seFam(grid, masterKey, masterRow, kids) {
    const fam = document.createElement('div');
    fam.className = 'se-fam';
    fam.dataset.fam = masterKey;
    fam.append(masterRow);
    for (const kid of kids) fam.append(seGate(kid, masterKey));
    grid.append(fam);
    return fam;
}

function seGatedDiv(cls) {
    const d = document.createElement('div');
    if (cls) d.className = cls;
    return d;
}
/* Family gating walk: a row is enabled only while every [data-gate] ancestor
   carries a master that reads true. (SPEC-1's profile-lock branch left with
   upstream 69abd86f #5562 — the whole SpecPrefill family is now a normal
   profile field set, editable on alias tabs.) */
function seGateEnabled(host) {
    for (let n = host.closest('[data-gate]'); n;
            n = n.parentElement && n.parentElement.closest('[data-gate]')) {
        if (n.dataset.gate && CORE.seValues[n.dataset.gate] !== true) return false;
    }
    return true;
}
function seRefreshGates(root) {
    root.querySelectorAll('[data-gate]').forEach(host => {
        const on = seGateEnabled(host);
        host.classList.toggle('se-off', !on);
        host.querySelectorAll('input, select, textarea, button').forEach(i => {
            i.disabled = !on;
        });
    });
}

/* UX-2 (user 2026-10-03): row2() retired — the toggle+dependent pair box
   it built reflowed the form when a master switch flipped. Dependent
   controls now live in gated sub-blocks that are always rendered. */

function seReloadBadge(keys, title) {
    // item 8: a settings control that feeds the engine runtime signature
    // reloads a loaded model on change — badge it. `title` overrides the
    // wording for a control whose reload is conditional (context scaling).
    const b = document.createElement('span');
    b.className = 'se-reload-badge';
    b.textContent = '\u27f3 ' + C.tf('models.manager.reload', 'Reload').toUpperCase();
    b.title = title || C.tf('uplift.se.reload_badge.title',
        'Changing this setting rebuilds the loaded engine (model reload).');
    return b;
}

function seSection(title) {
    // R10-5: sections read as framed boxes (same language as the settings
    // page gs-boxes / model list rows): inverted header strip, tinted body.
    // SPL-RAIL (upstream parity #4415, user 2026-10-11): the LLM form shows
    // ONE section at a time as a vertical tab; hidden boxes stay in the DOM
    // (classic parity: every row is always RENDERED, visibility drives the
    // grey-out — so row lookup, gate refresh and dirty marks never change).
    const box = document.createElement('div');
    box.className = 'se-box';
    const h = document.createElement('h5');
    h.className = 'se-section';
    const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
    box.dataset.sect = slug;
    // UP-20 (3): the label lives in its own span so header-side buttons
    // (Load Defaults) can ride the h5 without leaking into the rail nav
    // label (seRailBuild reads .se-section-t).
    const lab = document.createElement('span');
    lab.className = 'se-section-t';
    lab.textContent = C.tf('uplift.se.section.' + slug, title);
    h.append(lab);
    box.__head = h;
    const body = document.createElement('div');
    body.className = 'se-box-body';
    box.append(h, body);
    box.__body = body;
    return box;
}

/* ---- SPL-RAIL: vertical section tabs (classic #4415's rail, uplift form) ----
   The nav is a column of .editor-body (built once by editorNode) — rebuilds
   of #se-fields never touch it, only its items get refilled here. Boxes all
   stay RENDERED; activation toggles [hidden] so row lookup, gate refresh and
   dirty marks never change (classic renders every row and greys; uplift
   additionally pages them behind tabs at the user's request). Badges:
   amber number = queued changes in that section, red ⟳ = one needs reload. */
let seActiveSect = null;
let SE_RAIL_HOST = null;    // cached during construction (panel may be detached)

function seRailHost(container) {
    const fields = container || document.getElementById('se-fields');
    if (!fields) return SE_RAIL_HOST;
    const body = fields.closest('.editor-body');
    if (!body) return null;
    SE_RAIL_HOST = { body: body, nav: body.querySelector('.se-rail'), fields: fields };
    return SE_RAIL_HOST;
}

function seRailBuild(container) {
    const h = seRailHost(container); if (!h) return;
    const boxes = [...container.querySelectorAll('.se-box[data-sect]')];
    if (boxes.length < 2) {
        h.body.classList.remove('has-rail');
        h.nav.textContent = ''; h.nav.hidden = true;
        return;
    }
    h.body.classList.add('has-rail');
    h.nav.hidden = false;
    h.nav.textContent = '';
    h.nav.setAttribute('aria-label', C.tf('uplift.se.rail.label', 'Sections'));
    for (const b of boxes) {
        const slug = b.dataset.sect;
        const title = b.querySelector('.se-section');
        const it = document.createElement('button');
        it.type = 'button';
        it.className = 'se-rail-item';
        it.dataset.sect = slug;
        const t = document.createElement('span');
        t.className = 'se-rail-t';
        // UP-20 (3): prefer the label span (header buttons no longer pollute
        // h5.textContent); fall back to the raw header for any box built
        // without the span.
        const lab = title && title.querySelector
            ? title.querySelector('.se-section-t') : null;
        t.textContent = lab ? lab.textContent : (title ? title.textContent : slug);
        const badge = document.createElement('span');
        badge.className = 'se-rail-badge'; badge.hidden = true;
        it.append(t, badge);
        it.onclick = () => seActivateSection(slug);
        h.nav.append(it);
    }
    const live = boxes.some(b => b.dataset.sect === seActiveSect);
    seActivateSection(live ? seActiveSect : boxes[0].dataset.sect);
}

function seActivateSection(slug) {
    seActiveSect = slug;
    const h = seRailHost(); if (!h) return;
    for (const b of h.fields.querySelectorAll('.se-box[data-sect]'))
        b.hidden = b.dataset.sect !== slug;
    for (const it of h.nav.querySelectorAll('.se-rail-item')) {
        const on = it.dataset.sect === slug;
        it.classList.toggle('active', on);
        it.setAttribute('aria-selected', on ? 'true' : 'false');
    }
    const sc = h.fields.closest('.editor-scroll');
    if (sc) sc.scrollTop = 0;
}

/* Section badges re-derive from state, like every other dirty visual.
   A key whose row is not rendered (gated off this model) simply carries no
   badge — the CHANGES rail stays the full truth. */
function seUpdateRailBadges() {
    const h = seRailHost();
    if (!h || !h.body.classList.contains('has-rail')) return;
    const t = seTab(); if (!t) return;
    const counts = {};
    const flag = {};
    const bucket = (k) => {
        const row = h.fields.querySelector('[data-key="' + k + '"]');
        const box = row && row.closest('.se-box[data-sect]');
        return box ? box.dataset.sect : null;
    };
    for (const k of t.dirty) {
        const s = bucket(k); if (!s) continue;
        counts[s] = (counts[s] || 0) + 1;
        if (seIsRuntimeKey(k)) flag[s] = true;
    }
    // deferred (saved, pending restart) keys: the section awaits the reload
    for (const k of Object.keys(CORE.seDeferred || {})) {
        const s = bucket(k); if (!s) continue;
        flag[s] = true;
        counts[s] = counts[s] || 1;
    }
    for (const it of h.nav.querySelectorAll('.se-rail-item')) {
        const b = it.querySelector('.se-rail-badge');
        const n = counts[it.dataset.sect] || 0;
        const restart = !!flag[it.dataset.sect];
        b.hidden = !n;
        b.classList.toggle('restart', restart);
        b.textContent = n ? (restart ? '\u27F3' : String(n)) : '';
        b.title = restart
            ? C.tf('uplift.se.rail.restart', 'Changes here need a model reload')
            : C.tf('uplift.se.rail.pending', 'Queued changes in this section');
    }
}

function seRail(container) {
    seRailBuild(container);
    seUpdateRailBadges();
}

/* ---- MT-1: model-type family ------------------------------------------
   Classic hides its sampling rows and the whole Advanced column behind
   `!model_type || llm || vlm` (four sites in _modal_model_settings.html).
   The uplift editor mirrors that MECHANISM at section level: an embedding/
   reranker/audio/decision model has no temperature, no thinking, no
   grammar, no spec-decode — those settings make no sense for its engine.
   The gate reads the EFFECTIVE type (a live model_type_override flip
   re-shapes the form; the server picks the engine from the override).
   The gated sections are SKIPPED, not greyed: UX-2's render-always rule
   protects discoverability WITHIN the model's family; classic itself
   removes the nodes for other types (template x-if / whole-column x-show),
   and keeping 60 dead rows would bury the few settings that DO apply. */

/* seModelEntry: the editor's view of the model as the SERVER sees it —
   model_type rewritten by the override, exactly like
   engine_pool.apply_settings_overrides does at discovery. buildState /
   buildPayload / llmLike must all see this, or the form gates on the
   checkpoint type while the engine runs the overridden one. */
function seModelEntry() {
    const m = CORE.seFormModel || {};
    const ov = CORE.seValues && CORE.seValues.model_type_override;
    return (ov && m.model_type !== ov)
        ? Object.assign({}, m, { model_type: ov }) : m;
}
function seIsLlmFamily() {
    // a global template is a type-agnostic settings bundle — never gate it
    if (CORE.seFormModel && CORE.seFormModel._template) return true;
    return window.UpliftModelSpec.llmLike(seModelEntry());
}

/* seTypeNote: banner above the form when the type gate hid fields.
   Honest in both directions — what the user sees is a subset BY DESIGN
   (classic parity), and what a type flip would do to hidden values. */
function seTypeNote(container) {
    const S = window.UpliftModelSpec;
    const m = CORE.seFormModel || {};
    const isTemplate = !!m._template;
    const llm = seIsLlmFamily();
    const overridePending = !!(CORE.seValues && CORE.seValues.model_type_override
        && CORE.seValues.model_type_override !== (m.model_type || ''));
    let note = container.querySelector('.se-typenote');
    if (note) note.remove();
    const showType = isTemplate || !llm || overridePending;
    if (!showType) return;
    note = document.createElement('div');
    // OWN class — never reuse .se-pending: seMarkPendingRows() wipes every
    // .se-pending host when no deferred keys exist (skill rule: a refresh
    // renderer that deletes 'any element with class X' steals shared ones)
    note.className = 'se-typenote';
    const line = document.createElement('div');
    if (isTemplate) {
        // A global template is a bundle of UNIVERSAL settings applied to
        // real models of any type — the template editor never type-gates
        // its form; this strip explains what a template may carry.
        line.textContent = C.tf('uplift.se.typenote.template',
            'Global templates can carry every setting; each model applies only the keys that fit its type.');
    } else if (!llm) {
        const eff = S.normType(CORE.seValues && CORE.seValues.model_type_override
            || m.model_type || '');
        // .replace after tf (house pattern of the pending banner): tf only
        // interpolates a FOUND key — the English fallback needs the manual
        // substitution until en.json carries the key
        line.textContent = C.tf('uplift.se.typenote.hidden',
            'Generation settings (sampling, thinking, grammar, speculative decoding) do not apply to the {type} engine and are hidden here, exactly as in the classic dashboard.')
            .replace('{type}', (eff || 'non-LLM').toUpperCase());
    } else {
        line.textContent = C.tf('uplift.se.typenote.flip',
            'The type override switches this form to the {type} family. The server rebuilds the engine with the override on the next load.')
            .replace('{type}', S.normType(CORE.seValues.model_type_override).toUpperCase());
    }
    note.append(line);
    // sticky warning: the type gate HIDES rows, it cannot clear stored
    // values (the classic PUT merges — omitted fields are not touched),
    // and some load-time keys (trust_remote_code) still take effect for
    // non-LLM engines. Name them so nobody believes the model is clean.
    if (!isTemplate && !llm) {
        const sticky = S.stickyForType(CORE.seBaseRaw).filter(
            k => !seDirtyKeys().includes(k));
        if (sticky.length) {
            const warn = document.createElement('div');
            warn.className = 'se-typenote-sticky';
            warn.textContent = C.tf('uplift.se.typenote.sticky',
                'Changing the type does NOT clear saved settings from hidden sections; they keep their listed effect: {keys}.')
                .replace('{keys}', sticky.join(', '));
            note.append(warn);
        }
    }
    container.prepend(note);
}

/* seReapplyMarks: renderEditorFields rebuilds nodes, losing the dirty
   visuals applyRowState put on them and the amber pending-restart marks.
   Re-derive BOTH from state (never cached): dirty rows from the active
   tab's dirty set against its frozen original, pending rows from
   seDeferred. The old pattern (U3 chip work) hit exactly this trap —
   a re-render (kwargs add/remove, tab switch, type flip) silently
   un-dirtied the CHANGES rail for rows whose value was still changed. */
/* ---- REQ-DIV display: snapshot-equals-base tagging ----------------------
   A profile is a snapshot, but a stored value that EQUALS the base's
   current effective value behaves exactly like inheritance today. Those
   rows carry a dim '(= base)' tag; the moment a base edit (queued or
   saved) breaks the equality the tag lifts and REQUEST DIVERGENCE names
   the row — the user sees the snapshot turn stale instead of discovering
   it at request time. Server-key -> editor-state-key twins for the few
   renamed fields; everything else is name-identical. */
const SE_REQ_TWINS = { thinking_budget_enabled: 'enableThinkingBudget',
                       max_tool_result_tokens: 'enableToolResultLimit',
                       gpu_power_limit_w: 'enableGpuPowerLimit' };
function seReqBaseVals() {
    // base tab's CURRENT state: frozen snapshot + queued (dirty) edits
    const t0 = CORE.seTabs.find(z => z.id === 'base');
    if (!t0) return CORE.seBaseVals;
    const out = Object.assign({}, CORE.seBaseVals, t0.workVals);
    if (CORE.seActiveTab === 'base') Object.assign(out, CORE.seValues);
    return out;
}
function seTagInheritedRows() {
    const fields = document.getElementById('se-fields');
    if (!fields || !CORE.seModel || (CORE.seFormModel && CORE.seFormModel._template)) return;
    const t = seTab(); if (!t || t.id === 'base') return;
    const base = seReqBaseVals();
    const S = window.UpliftModelSpec;
    // stored = the profile's OWN overrides ONLY (never the merged workVals:
    // an inherited key already reads as such via the placeholder; tagging
    // it '(= base)' would claim a stored snapshot that does not exist).
    // Fresh tabs carry server keys (p.settings), captured tabs editor keys.
    const stored = t.overrides || {};
    for (const k of S.REQUEST_DIFF_KEYS) {
        const sk = SE_REQ_TWINS[k] || k;
        const row = fields.querySelector('[data-key="' + sk + '"]');
        if (!row) continue;
        const has = (k in stored) || (sk in stored);
        if (!has) { const old0 = row.querySelector('.se-req-tag');
                    if (old0) old0.remove(); row.classList.remove('se-req-eq');
                    continue; }
        const val = stored[sk] !== undefined ? stored[sk] : stored[k];
        const bval = base[sk] !== undefined ? base[sk] : base[k];
        let eq = S.eqBase(val, bval, k, CORE.seFormModel, CORE.SE_GS);
        // a row the user is actively editing is never 'equal to base'
        if (t.dirty.has(sk) || t.dirty.has(k)) eq = false;
        row.classList.toggle('se-req-eq', eq);
        let tag = row.querySelector('.se-req-tag');
        if (eq && !tag) {
            tag = document.createElement('small');
            tag.className = 'se-req-tag';
            tag.textContent = C.tf('uplift.se.reqdivergence.equal',
                '(= base)');
            tag.title = C.tf('uplift.se.reqdivergence.equal.title',
                'This profile stores its own copy of this value, so it only matches the base right now. Editing the base makes it out of date, and the REQUEST DIVERGENCE banner will flag it.');
            row.querySelector('span:first-child').append(' ', tag);
        } else if (!eq && tag) tag.remove();
    }
}

function seReapplyMarks() {
    const t = seTab(); if (!t) return;
    for (const k of t.dirty) {
        const row = document.querySelector(`#se-fields [data-key="${k}"]`);
        if (!row) continue;
        const orig = (t.id !== 'base' && SE_INHERIT_KEYS.has(k))
            ? seOvSnap(t)[k] : ((t.origVals || CORE.seOrig)[k]);
        window.UpliftDirty.applyRowState({
            orig, cur: CORE.seValues[k], row,
            isSecret: MM_GLUE.SECRET_KEYS.has(k),
            isRestart: seIsRuntimeKey(k),
            display: MM_GLUE.gsDisplay });
    }
    seMarkPendingRows();
    seTagInheritedRows();   // REQ-DIV: (= base) tags from current state
    seUpdateSaveBtn();   // rail + SAVE label refresh after the rebuild
}

function seResetRail() {
    seActiveSect = null;
    SE_RAIL_HOST = null;
}

return {
    seBind, seGate, seFam, seGatedDiv, seGateEnabled, seRefreshGates,
    seReloadBadge, seSection, seRailHost, seRailBuild, seActivateSection,
    seUpdateRailBadges, seRail, seResetRail,
    seModelEntry, seIsLlmFamily, seTypeNote,
    SE_REQ_TWINS, seReqBaseVals, seTagInheritedRows, seReapplyMarks,
};
});
