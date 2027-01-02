/* Editor part: spec-driven field sections (renderEditorFields), ANE block
   (renderAne), and chat-template kwargs editor (seSyncKwEntries, renderCtKwargs).
   Part of the model settings editor: uplift_mmeditor.js calls this factory
   once with a bridge (CORE) to its helpers and live state. Code moved from
   uplift_mmeditor.js without behaviour change. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory;
    else (root.UpliftEditorParts = root.UpliftEditorParts || {}).fields = factory;
})(typeof window !== 'undefined' ? window : (typeof self !== 'undefined' ? self : this), function (CORE) {
'use strict';

const API = CORE.API;
const C = CORE.C;
const D = CORE.D;
const MM_GLUE = CORE.MM_GLUE;
const MM_STATE = CORE.MM_STATE;
const SE_INHERIT_KEYS = CORE.SE_INHERIT_KEYS;
const openEditor = (...a) => CORE.openEditor(...a);
const openGrammarPop = (...a) => CORE.openGrammarPop(...a);
const refreshDivergence = (...a) => CORE.refreshDivergence(...a);
const seBind = (...a) => CORE.seBind(...a);
const seCaptureTab = (...a) => CORE.seCaptureTab(...a);
const seEffHint = (...a) => CORE.seEffHint(...a);
const seFam = (...a) => CORE.seFam(...a);
const seGate = (...a) => CORE.seGate(...a);
const seGatedDiv = (...a) => CORE.seGatedDiv(...a);
const seGenDefaultsBtn = (...a) => CORE.seGenDefaultsBtn(...a);
const seIsBaseTab = (...a) => CORE.seIsBaseTab(...a);
const seIsLlmFamily = (...a) => CORE.seIsLlmFamily(...a);
const seLoraAdapters = (...a) => CORE.seLoraAdapters(...a);
const seModelEntry = (...a) => CORE.seModelEntry(...a);
const seNormalizeKwargs = (...a) => CORE.seNormalizeKwargs(...a);
const seOvSnap = (...a) => CORE.seOvSnap(...a);
const seRail = (...a) => CORE.seRail(...a);
const seRailHost = (...a) => CORE.seRailHost(...a);
const seReapplyMarks = (...a) => CORE.seReapplyMarks(...a);
const seRefreshGates = (...a) => CORE.seRefreshGates(...a);
const seRenderTabs = (...a) => CORE.seRenderTabs(...a);
const seSection = (...a) => CORE.seSection(...a);
const seTab = (...a) => CORE.seTab(...a);
const seTypeNote = (...a) => CORE.seTypeNote(...a);
const seUpdateSaveBtn = (...a) => CORE.seUpdateSaveBtn(...a);

function renderEditorFields(container) {
    const S = window.UpliftModelSpec;
    // live form state is read through CORE every time (never a local copy):
    // the core reassigns it on tab switches and applies, and a handler that
    // kept an old reference would write into a dead object
    const m = CORE.seFormModel || {};
    // UX-1 (user 2026-10-03): pull live values into the tab BEFORE reading
    // it back. workVals used to refresh only on tab switch, so every
    // in-place rebuild (kwargs add/remove, profile/template apply) merged
    // from a stale snapshot and the control the user just changed snapped
    // back (DFlash toggle 'does nothing' on a profile tab).
    seCaptureTab();
    // profile tabs edit overrides-on-base; base tab edits the model itself
    const tab = seTab();
    if (tab && tab.id !== 'base' && CORE.seBaseVals) {
        const mergedState = Object.assign({}, CORE.seBaseVals,
            JSON.parse(JSON.stringify(tab.workVals || {})));
        seNormalizeKwargs(mergedState);   // R10-6: raw kwargs shape -> editor entries
        CORE.seValues = mergedState;
        CORE.seOrig = tab.origVals || Object.assign({}, CORE.seBaseVals);
    }
    container.textContent = '';
    let sect = null;
    // R10-5: sections are framed boxes; grid() appends into the open one.
    const section = (title) => { sect = seSection(title);
        container.append(sect); return sect.__body; };
    const grid = () => { const g = document.createElement('div'); g.className = 'pair';
        (sect ? sect.__body : container).append(g); return g; };
    // R10-14: a toggle's child controls go into an indented sub-block so
    // the parent/child relationship reads visually; nestable.
    const sub = (parent) => { const d = document.createElement('div');
        d.className = 'se-sub'; parent.append(d); return d; };

    /* ---- basic ---- */
    if (!seIsBaseTab()) {
        const ban = document.createElement('div'); ban.className = 'se-profile-banner';
        const t = seTab();
        const exp = document.createElement('label'); exp.className = 'se-prof-expose';
        const cb = document.createElement('input'); cb.type = 'checkbox';
        cb.checked = !!t.expose_as_model;
        const lbl = document.createElement('span'); lbl.textContent = ' ' + C.tf('uplift.se.expose_api', 'EXPOSE AS API MODEL') + ' ';
        cb.onchange = () => { t.expose_as_model = cb.checked; seUpdateSaveBtn(); };
        const api = document.createElement('input'); api.type = 'text';
        api.placeholder = 'api_name'; api.value = t.api_name || '';
        api.style.width = '180px';
        api.oninput = () => { t.api_name = api.value.trim(); seUpdateSaveBtn(); };
        exp.append(cb, lbl, api);
        ban.append(exp);
        if (t._new || !t.profileId) {
            const nmIn = document.createElement('input');
            nmIn.type = 'text'; nmIn.className = 'se-newname';
            nmIn.value = t.display_name || t.name || '';
            nmIn.style.width = '200px';
            nmIn.oninput = () => { t.name = nmIn.value.trim(); t.display_name = t.name;
                seUpdateSaveBtn();
                const strip = document.querySelector('.se-tabs');
                if (strip) seRenderTabs(document.querySelector('.modal.editor')); };
            exp.prepend(nmIn);
        }
        const hint = document.createElement('small'); hint.className = 'dim';
        hint.textContent = t.template
            ? C.tf('uplift.se.banner_template', 'Global template copy: applies to this model only when saved as a profile.')
            : C.tf('uplift.se.banner_inherit', 'Empty fields inherit the base model (shown greyed as "value (inherited)").');
        ban.append(hint);
        container.append(ban);
    }
    /* ---- MT-1 type gate: classic renders the identity row + TTL for EVERY
       model type and hides sampling/thinking/acceleration/spec-decode/
       grammar/kwargs plus trust_remote_code behind `llm || vlm`. Mirror the
       mechanism (see helper comment above seModelEntry). ---- */
    const llm = seIsLlmFamily();
    let g;
    // MT-1 follow-up (user 2026-10-10): classic's 'Model Alias' — the value
    // is API-routable (engine_pool resolves model_id_or_alias), so calling
    // it 'Display Name' suggested a cosmetic rename; the earlier rename was
    // reverted. Locales carry classic's own translations verbatim.
    // UP-18 (3): classic isGgufModel — the server 400s a type override on a
    // GGUF (routes.py:2853), so classic hides the Model Type row there.
    const gguf = !!(m && m.model_format === 'gguf');
    // UP-18 (3): classic effectiveExternalEngine — a GGUF runs on an
    // external engine even when its setting picks none (dashboard.js:4358).
    const eeEngines = (m && m.external_engines) || [];
    const extEngActive = () => !!CORE.seValues.external_engine
        || (gguf && eeEngines.length > 0);
    // classic's amber section note (external_engine_section_note): these
    // in-process settings do not apply while an external engine serves the
    // model. UP-18 called it but never defined it, so the editor threw for
    // every model with an external engine (or a GGUF with one installed).
    const eeNote = () => {
        const p = document.createElement('p');
        p.className = 'se-hint se-hint-warn se-ee-note';
        p.textContent = C.tf('modal.model_settings.external_engine_section_note',
            'These settings do not apply while an external engine serves this model.');
        return p;
    };
    const aliasRow = () => seBind('text', 'model_alias', { label: 'Model Alias' });
    // SYNC-1 run 76 (upstream aa74b3ff #6796): classic's modal gained an
    // "Additional Aliases" list right after the Model Alias row. Excluded
    // from profiles like model_alias, always sent, trimmed, empties dropped.
    const aliasesRow = () => {
        const label = document.createElement('label');
        label.className = 'se-row';
        label.dataset.key = 'additional_aliases';
        const name = document.createElement('span');
        name.textContent = C.tf('modal.model_settings.additional_aliases',
            'Additional Aliases');
        const box = document.createElement('span');
        box.className = 'se-slot se-aliases';
        const list = () => CORE.seValues.additional_aliases
            || (CORE.seValues.additional_aliases = []);
        const markDirty = () => {
            const t = seTab(); if (!t) return;
            const orig = (t.origVals || CORE.seOrig).additional_aliases || [];
            if (JSON.stringify(list()) !== JSON.stringify(orig))
                t.dirty.add('additional_aliases');
            else t.dirty.delete('additional_aliases');
        };
        const rebuild = () => {
            box.textContent = '';
            list().forEach((_, idx) => {
                const item = document.createElement('span');
                item.className = 'se-alias-item';
                const inp = document.createElement('input');
                inp.type = 'text';
                inp.value = list()[idx] || '';
                inp.addEventListener('input', () => {
                    list()[idx] = inp.value;
                    markDirty(); seUpdateSaveBtn();
                });
                const rm = document.createElement('button');
                rm.className = 'se-btn'; rm.textContent = '×';
                rm.title = C.tf('modal.model_settings.remove_alias', 'Remove')
                    + ' ' + (idx + 1);
                rm.addEventListener('click', () => {
                    list().splice(idx, 1);
                    rebuild(); markDirty(); seUpdateSaveBtn();
                });
                item.append(inp, rm);
                box.append(item);
            });
            const add = document.createElement('button');
            add.className = 'se-btn';
            add.textContent = C.tf('modal.model_settings.add_alias', 'Add alias');
            add.addEventListener('click', () => {
                list().push('');
                rebuild(); markDirty(); seUpdateSaveBtn();
            });
            box.append(add);
        };
        rebuild();
        const hint = document.createElement('small');
        hint.className = 'se-hint';
        hint.textContent = C.tf('modal.model_settings.additional_aliases_hint',
            'Extra names clients can use in API requests. Exposed profiles use the main alias.');
        label.append(name, box, hint);
        return label;
    };
    const typeRow = () => seBind('select', 'model_type_override', {
        label: 'Model Type',
        // the override IS the type gate: re-shape the form live (classic's
        // reactive x-show equivalent)
        onChange: () => {
            const root = document.getElementById('se-fields');
            if (CORE.seFormModel && CORE.seFormModel._template) {
                seRefreshGates(root || document);   // templates never gate
                return;
            }
            if (!root) return;
            if (!S.llmLike(seModelEntry())) {
                // queued edits to rows the new family hides cannot be
                // reviewed anymore — revert them (silent drops out of a
                // CHANGES rail are what DIV-2 lessons call a lie)
                const t = seTab();
                if (t) {
                    for (const k of [...t.dirty]) {
                        if (!S.TYPE_ONLY_KEYS.has(k)) continue;
                        const orig = (t.id !== 'base' && SE_INHERIT_KEYS.has(k))
                            ? seOvSnap(t)[k] : ((t.origVals || CORE.seOrig)[k]);
                        CORE.seValues[k] = orig === undefined
                            ? (t.id !== 'base' ? undefined : CORE.seOrig[k]) : orig;
                        t.dirty.delete(k);
                        if (t.id !== 'base' && orig === undefined)
                            delete t.overrides[k];
                    }
                    if (seIsBaseTab()) t.workVals = Object.assign({}, CORE.seValues);
                }
            }
            renderEditorFields(root);
        },
        options: [{ value: '', label: C.tf('modal.model_settings.model_type_auto', 'Auto-detect') },
                  ...S.MODEL_TYPE_OPTIONS.map(v => ({ value: v }))] });

    if (!llm) {
        /* Non-LLM engine (embedding / reranker / audio / decision):
           classic's ungated fields only — alias, type, reasoning parser,
           TTL — plus the embedding audio block where the server flags it.
           Title follows the seSection literal convention (uplift.se.section.*
           keys carry no translations, like every other section here). */
        section('Basic Settings');
        g = grid();
        if (seIsBaseTab() || !seTab().template) {
            g.append(aliasRow());
            g.append(aliasesRow());
        }
        if (!gguf) g.append(typeRow());   // UP-18 (3): GGUF hides Model Type
        if (CORE.seValues.reasoning_parser !== undefined || m.reasoning_parsers) {
            const seen = new Set();
            // RUN 81 (upstream 200db5b30): classic renamed the empty-option
            // label key reasoning_parser_none -> reasoning_parser_auto and
            // the text None -> Auto; ride the classic key.
            const rp = [{ value: '', label: C.tf('modal.model_settings.reasoning_parser_auto', 'Auto') }];
            const addp = (value, label) => {
                if (!value || seen.has(value)) return;
                seen.add(value); rp.push({ value, label: label != null ? label : value });
            };
            (CORE.GRAMMAR_PARSERS || []).forEach(p => addp(p.value,
                p.label + (p.models && p.models.length ? ' (' + p.models.join(', ') + ')' : '')));
            (m.reasoning_parsers || []).forEach(v => addp(v));
            addp(CORE.seValues.reasoning_parser || '');
            g.append(seBind('select', 'reasoning_parser', { label: 'Reasoning Parser', options: rp }));
        }
        // UP-54 (upstream 153aaee #4826 + its older embedding twin): classic's
        // ms-basic rows the per-model context window for embedding AND
        // reranker engines between Model Type and TTL — each with its own
        // hint. modelspec's CTX_WINDOW_TYPES carve-out keeps the key alive
        // in the payload for exactly these two families.
        const effT = String(m.model_type_override || m.model_type || '');
        if (effT === 'embedding' || effT === 'reranker')
            g.append(seBind('number', 'max_context_window', {
                label: C.tf('modal.model_settings.max_context_window', 'Context Window'),
                hint: C.tf(effT === 'embedding'
                        ? 'modal.model_settings.embedding_context_window_hint'
                        : 'modal.model_settings.reranker_context_window_hint',
                    effT === 'embedding'
                        ? 'Longer inputs are truncated to this length when a request does not set max_length.'
                        : 'Used when a request does not set max_length. Jina rerankers read documents together up to this many tokens, other rerankers cut each query-document pair to this length.'),
                min: 1, step: 1, effHint: seEffHint('max_context_window') }));
        // SYNC-1 run 88 (upstream 4e9790c35 #6957): classic's two instruction
        // prompts sit right after the embedding context-window row, gated on
        // the embedding type, as font-mono textareas. Empty = the model's own
        // prompt, if it ships one.
        if (effT === 'embedding') {
            const promptRow = (key, labelKey, hintKey, fallback, hint) => {
                const w = seBind('textarea', key, {
                    label: C.tf(labelKey, fallback),
                    hint: C.tf(hintKey, hint) });
                const ta = w.querySelector('textarea');
                if (ta) ta.classList.add('font-mono');
                g.append(w);
            };
            promptRow('embedding_query_prompt',
                'modal.model_settings.embedding_query_prompt',
                'modal.model_settings.embedding_query_prompt_hint',
                'Query Instruction',
                'Put in front of each input of a request with input_type query. Leave empty to use the model\'s own query prompt, if it ships one.');
            promptRow('embedding_document_prompt',
                'modal.model_settings.embedding_document_prompt',
                'modal.model_settings.embedding_document_prompt_hint',
                'Document Instruction',
                'Put in front of each input of a request with input_type document. Leave empty to use the model\'s own document prompt, if it ships one.');
        }
        g.append(seBind('number', 'ttl_seconds', { label: 'TTL (Seconds)',
            min: 0, step: 60, disabled: !!(m && m.pinned),   // UP-18 (6)
            effHint: seEffHint('ttl_seconds') }));
        // Transformers engine for embedding / reranker models (classic's
        // non-LLM switch, upstream #5844): off = native MLX, on = the first
        // compatible external engine (classic firstUsableExternalEngine).
        // A two-option select on the normal write path, so dirty marks and
        // the deferred engine-load store work as for the LLM engine row.
        const nlEngines = m.external_engines || [];
        if (nlEngines.length) {
            const usable = nlEngines.find(e => e.compatible);
            const cur = CORE.seValues.external_engine || '';
            const opts = [{ value: '', label: C.tf('uplift.se.native_engine', 'Native oMLX engine') }];
            if (usable) opts.push({ value: usable.id, label: usable.label });
            else if (cur) opts.push({ value: cur, label: cur });   // keep a stored pick visible
            g.append(seBind('select', 'external_engine', {
                label: (nlEngines[0].label || 'Transformers') + ' \u00b7 '
                    + C.tf('settings.integrations.transformers.experimental', 'Experimental'),
                hint: C.tf('modal.model_settings.transformers_engine_hint',
                    'Run this model with Hugging Face Transformers on PyTorch instead of MLX. Turn on the engine in Settings \u2192 Integrations first.'),
                options: opts }));
            if (!usable) {
                // classic externalEngineReason(): why no engine fits
                const bad = document.createElement('div');
                bad.className = 'se-hint se-hint-warn';
                bad.style.whiteSpace = 'pre-line';
                bad.textContent = nlEngines.map(e => nlEngines.length > 1
                    ? (e.label + ': ' + e.reason) : e.reason).join('\n');
                g.append(bad);
            }
        }
        if (m.embedding_audio_supported) {
            seFam(g, 'embedding_audio_enabled',
                seBind('bool', 'embedding_audio_enabled', { label: C.tf('modal.model_settings.embedding_audio', 'Audio Input'),
                    hint: C.tf('modal.model_settings.embedding_audio_hint', 'Load the audio encoder so /v1/embeddings accepts audio items. Uses more memory even for text-only requests. Applies after the model reloads.') }),
                [seBind('number', 'embedding_audio_max_seconds',
                    { label: C.tf('modal.model_settings.embedding_audio_max_seconds', 'Max Audio Length (s)'), min: 1, step: 1,
                      hint: C.tf('modal.model_settings.embedding_audio_max_seconds_hint', 'Longer audio is cut at this length. Leave empty for 30 s. The model context caps it at about 5 minutes.') })]);
        }
        seTypeNote(container);
        seRefreshGates(container);
        { const h = seRailHost(container);       // SPL-RAIL: one box = no nav
          if (h) { h.body.classList.remove('has-rail'); h.nav.textContent = ''; h.nav.hidden = true; } }
        seReapplyMarks();
        return;
    }

    /* ---- SPL-RAIL (upstream #4415, user 2026-10-11): the form mirrors
       classic's section split — Basic / Generation Defaults /
       Acceleration / Memory Saving / Advanced / Experimental — shown
       as vertical tabs (one box visible; hidden boxes stay RENDERED so
       row lookup, gate refresh and dirty marks never change). Field
       membership follows classic _modal_model_settings.html exactly. ---- */

    /* ---- basic: identity + thinking switch + TTL (classic ms-basic) ---- */
    section('Basic Settings');
    g = grid();
    if (seIsBaseTab() || !seTab().template) {
        g.append(aliasRow());
        g.append(aliasesRow());
    }
    if (!gguf) g.append(typeRow());   // UP-18 (3): GGUF hides Model Type
    /* Classic renders the thinking switch for EVERY non-diffusion LLM/VLM
       (_modal_model_settings.html, ms_llm_non_diffusion) and lets the model's
       own default show through when the user has not set one. Uplift hid the
       row whenever the server reported no default (thinking_default null:
       Llama, Qwen2, SmolLM, gemma3n, ...), so those models had NO way to turn
       thinking on or off from the editor at all (user report 2026-11-02:
       "did we lose that knob?"). The row is always there now; only the
       inherit option claims less when the server says less - it names the
       model default without asserting whether it is on or off. */
    if (!S.isDiffusion(m)) {
        const tv = CORE.seValues.enable_thinking;
        g.append(seBind('select', 'enable_thinking', {
            label: C.tf('uplift.ui.enable_thinking', 'Enable Thinking'), disabled: !!m.thinking_forced,
            hint: C.tf('modal.model_settings.enable_thinking_hint',
                       'Enable reasoning/thinking mode for this model.'),
            options: [{ value: '', label: C.tf('modal.model_settings.enable_thinking_default',
                                               'Using model default') },
                      { value: 'true', label: 'On' }, { value: 'false', label: 'Off' }],
        }));
        // select needs string values; store real bool/null back
        const sel = g.lastChild.querySelector('select');
        sel.value = tv === true ? 'true' : tv === false ? 'false' : '';
        sel.addEventListener('change', () => {
            CORE.seValues.enable_thinking = sel.value === '' ? null : sel.value === 'true'; });
    }
    g.append(seBind('number', 'ttl_seconds', { label: 'TTL (Seconds)',
        min: 0, step: 60, disabled: !!(m && m.pinned),   // UP-18 (6): classic MO:385
        effHint: seEffHint('ttl_seconds'),
        hint: C.tf('modal.model_settings.ttl_seconds_hint', 'Unloads the model automatically after it stays idle this long.') }));
    // SYNC-1 run 91 (upstream 271ff8779 #7312): classic's per-model request
    // limit sits directly under TTL, behind ms_llm_non_diffusion AND
    // !effectiveExternalEngine() (_modal_model_settings.html:437). Empty =
    // the global scheduler limit, which the placeholder claims.
    if (llm && !S.isDiffusion(m) && !extEngActive())
        g.append(seBind('number', 'max_concurrent_requests', {
            label: C.tf('modal.model_settings.max_concurrent_requests', 'Max Concurrent Requests'),
            min: 1, step: 1, effHint: seEffHint('max_concurrent_requests'),
            hint: C.tf('modal.model_settings.max_concurrent_requests_hint',
                'How many requests this model works on at once. The rest wait their turn. Empty = the global limit.') }));

    /* ---- generation defaults: context, length, sampling (classic ms-generation) ---- */
    section('Generation Defaults');
    // UP-20 (3): classic's Load Defaults button on the section header
    // (_modal_model_settings.html:429-433, dashboard.js:3571). Model-scoped
    // only: the template editor has no generation config to read.
    if (CORE.seModel && !m._template) seGenDefaultsBtn(sect);
    g = grid();
    g.append(seBind('number', 'max_context_window', { label: 'Context Window', step: 1,
        effHint: seEffHint('max_context_window'),
        hint: C.tf('modal.model_settings.max_context_window_hint', 'Sets the total context size the model can handle. Longer prompts are rejected.') }));
    g.append(seBind('number', 'max_tokens', { label: 'Max Tokens', min: 1, step: 1,
        effHint: seEffHint('max_tokens'),
        hint: C.tf('modal.model_settings.max_tokens_hint', 'Limits how many tokens the model generates in one turn when the request does not set max_tokens.') }));
    const sampling = [
        ['temperature', 0, 2, 0.05, 'Temperature'], ['top_p', 0, 1, 0.05, 'Top P'],
        ['top_k', 0, null, 1, 'Top K'], ['repetition_penalty', 0.5, 2, 0.01, 'Repetition Penalty'],
        ['min_p', 0, 1, 0.01, 'Min P'], ['presence_penalty', -2, 2, 0.05, 'Presence Penalty']];
    const inheritOn = !seIsBaseTab();
    if (!S.isDiffusion(m)) for (const [k, mn, mx, st, lab] of sampling) {
        if (inheritOn) {
            // EFF-1: an empty inheritable field shows its BASE value as
            // '(inherited)' (richer than any fallback); the fallback hint
            // only reaches base-tab empties via effHint below
            g.append(seBind('inheritable-number', k, { label: lab, min: mn, max: mx, step: st,
                effHint: seEffHint(k) }));
            continue;
        }
        g.append(seBind('number', k, { label: lab, min: mn, max: mx, step: st,
            effHint: seEffHint(k) }));
    }
    g.append(seBind('bool', 'force_sampling',
        { label: C.tf('modal.model_settings.force_sampling', 'Force Sampling'),
          hint: C.tf('modal.model_settings.force_sampling_hint',
              'Uses these Temperature, Top P and Top K values even when a client or agent requests different ones.') }));

    /* ---- acceleration: the whole speculative-decode stack + prefill
       engines (classic ms-acceleration; absorbs the old Speculative
       Decoding and DFlash sections) ---- */
    section('Acceleration');
    if (extEngActive()) sect.__body.append(eeNote());   // UP-18 (3), classic MO:515
    g = grid();
    const models = MM_STATE.adminModels.length ? MM_STATE.adminModels : [];
    const S_ = window.UpliftModelSpec;
    if (!S_.isDiffusion(m)) {
        // round 6 item 4: DFlash keeps its band header INSIDE the
        // Acceleration box (classic moved it here); a fresh grid below a
        // subhead never breaks the pair tracks (UX-5 rule).
            if (CORE.seValues.mtp_enabled !== undefined) {
                // UX-5: one band [toggle | depth] (both keys share reload
                // semantics); no re-render, no reflow
                // MTP-HEAD (user 2026-10-21): a model WITHOUT an MTP head
                // cannot turn Lightning MTP on — classic's modal disables
                // the toggle under exactly (!mtp_compatible && !mtp_enabled),
                // so the hint no longer contradicts a clickable control.
                // A stored enable stays togglable TO OFF (legacy/removed-head
                // escape). The lock fires on the EXPLICIT server verdict
                // (mtp_compatible === false): a row without the field (an
                // older keg that still renders the row) stays clickable —
                // absent data is never treated as a refusal.
                const mtpNoHead = m && !m._template && !m._missing
                    && m.mtp_compatible === false;
                const mtpCompat = !(m && m.mtp_compatible === false);
                // UP-18 (1): classic MO:538 — expert offload locks MTP only
                // when the server says this model cannot pair them.
                const mtpOffloadLock = !!CORE.seValues.moe_expert_offload_enabled
                    && !(m && m.moe_offload_allows_mtp === true);
                // SYNC-1 (upstream 95e0fd6 #4819): classic MO:854 adds the
                // fp16 recast to the MTP lock — the recast owns the
                // activation path this model drafts through.
                const mtpFp16Lock = CORE.seValues.activation_fp16_enabled === true;
                const mtpLock = (mtpNoHead || mtpOffloadLock || mtpFp16Lock)
                    && CORE.seValues.mtp_enabled !== true;
                const mtpWhy = mtpNoHead
                    ? (m.mtp_compatibility_reason || C.tf('uplift.se.mtp_incompatible', 'Not compatible with this model'))
                    : mtpFp16Lock
                        ? C.tf('uplift.se.mtp_fp16_lock', 'Float16 activations are on - Lightning MTP cannot be combined with them.')
                        : C.tf('uplift.se.mtp_moe_lock', 'MoE expert offload is on - this model cannot combine it with Lightning MTP.');
                const mtpRow = seBind('bool', 'mtp_enabled', {
                    label: 'Lightning MTP',
                    disabled: mtpLock,
                    hint: mtpCompat
                        ? C.tf('modal.model_settings.lightning_mtp_hint', 'Drafts several tokens per step with the model\'s built-in MTP head.')
                        : mtpWhy });
                if (mtpLock) {
                    // a disabled input swallows hover tooltips in some
                    // engines — title the WHOLE row, like classic titles
                    // the toggle wrapper
                    mtpRow.title = mtpWhy;
                    const mi = mtpRow.querySelector('input');
                    if (mi) mi.title = mtpWhy;
                    // UP-20 (4): classic's one-click fix when the refusal IS
                    // a missing side-car import — the button appears exactly
                    // when the server reason names the MTPLX side-car (same
                    // condition as classic modal :526); POST import-mtplx,
                    // then reopen the editor so mtp_compatible refreshes.
                    if (mtpNoHead && /MTPLX side-car/.test(m.mtp_compatibility_reason || '')) {
                        const ib = document.createElement('button');
                        ib.type = 'button'; ib.className = 'se-btn act';
                        ib.textContent = C.tf('modal.model_settings.mtplx_import', 'Import MTP side-car');
                        ib.onclick = () => {
                            ib.disabled = true;
                            ib.textContent = C.tf('modal.model_settings.mtplx_importing', 'Importing...');
                            MM_GLUE.postJson(`${API}/admin/api/models/${encodeURIComponent(CORE.seModel)}/import-mtplx`, null)
                                .then(d => {
                                    if (d && d.message) MM_GLUE.toast(d.message);
                                    return openEditor(CORE.seModel, CORE.seWantProfile);
                                })
                                .catch(e => {
                                    MM_GLUE.toast(String((e && e.detail) || D.errText(e)) ||
                                        C.tf('js.error.mtplx_import_failed', 'MTPLX side-car import failed'), 'error');
                                    ib.disabled = false;
                                    ib.textContent = C.tf('modal.model_settings.mtplx_import', 'Import MTP side-car');
                                });
                        };
                        mtpRow.append(ib);
                    }
                }
                seFam(g, 'mtp_enabled', mtpRow,
                    [seBind('select', 'mtp_adaptive_max_depth', {
                        label: C.tf('modal.model_settings.mtp_depth', 'Adaptive max depth'),
                        hint: C.tf('modal.model_settings.mtp_depth_hint',
                            'Automatically adjusts the draft depth up to the selected maximum.'),
                        // SYNC-1 run 32 (upstream ee6b5407 #5541 + template
                        // range(3,9)): '' = the model's own default ceiling,
                        // then 3..8. Classic's own keys, x11 locales.
                        options: [{ value: '',
                                  label: C.tf('modal.model_settings.mtp_depth_adaptive', 'Model default') },
                                  ...[3, 4, 5, 6, 7, 8].map(n => ({ value: String(n),
                                      label: C.tf('modal.model_settings.mtp_depth_option',
                                          '{n} tokens').replace('{n}', String(n))}))]})]);
            }

            const drafterType = (m.config_model_type || '').toLowerCase().replace(/-/g, '_');
            if (CORE.seValues.vlm_mtp_enabled !== undefined &&
                S_.VLM_MTP_DRAFTER_CONFIG_MODEL_TYPES.has(drafterType)) {
                // UP-18 (2): classic MO:692-697 — VLM MTP is locked for a
                // PAROQUANT checkpoint (reason tooltip) and while offload,
                // DFlash or SpecPrefill occupy the spec slot.
                const pq = !!CORE.seValues.is_paroquant;
                const vlmLock = pq || !!CORE.seValues.moe_expert_offload_enabled
                    || !!CORE.seValues.dflash_enabled || !!CORE.seValues.specprefill_enabled;
                const vlmRow = seBind('bool', 'vlm_mtp_enabled', { label: 'VLM MTP',
                    disabled: vlmLock,
                    hint: C.tf('modal.model_settings.vlm_mtp_hint', 'Uses an external drafter from mlx-vlm (Gemma 4 assistant or Qwen MTP) instead of the built-in Lightning MTP drafter.') });
                if (vlmLock) vlmRow.title = pq ? (CORE.seValues.paroquant_reason || C.tf('uplift.se.paroquant', 'Paroquant checkpoint'))
                    : C.tf('uplift.se.vlm_lock', 'Another offload or speculative path is enabled.');
                g.append(vlmRow);
                const sb = seGate(sub(g), 'vlm_mtp_enabled');
                const pool = S_.vlmMtpDrafters(models, m.id).map(
                    x => ({ value: x.id, label: x.display_name || x.id }));
                sb.append(seBind('select', 'vlm_mtp_draft_model', { label: 'Drafter model', options: [
                    { value: '', label: C.tf('uplift.se.pick_assistant', 'Select an assistant or MTP drafter…') }, ...pool], picker: true }));
                sb.append(seBind('number', 'vlm_mtp_draft_block_size',
                    { label: C.tf('uplift.ui.draft_block_size_tokens_per_round_blank_4', 'Draft block size (tokens per round, blank = 4)'), step: 1 }));
            }

        const dfh = document.createElement('div');
        dfh.className = 'se-subhead'; dfh.textContent = 'DFlash';   // i18n-exempt: feature name
        sect.__body.append(dfh);
        g = grid();
            if (CORE.seValues.dflash_enabled !== undefined) {
                // UX-2: the whole knob family is always rendered and greyed
                // while DFlash is off (old reflow popped it into existence,
                // and on a profile tab the toggle snapped back — stale workVals)
                g.append(seBind('bool', 'dflash_enabled',
                    { label: C.tf('modal.model_settings.dflash', 'DFlash'),
                      // classic shows its dflash_hint always and the
                      // incompatibility reason as an extra line; one hint
                      // slot here, so join them
                      hint: C.tf('modal.model_settings.dflash_hint',
                          'Block diffusion speculative decoding with compatible DFlash and DFlash2 checkpoints.')
                          + (m.dflash_compatible === false && m.dflash_compatibility_reason
                             ? ' — ' + m.dflash_compatibility_reason : '') }));
                const sb = seGate(sub(g), 'dflash_enabled');
                // SYNC-1 run 55 (upstream a3ddbb2f #6264): classic's draft
                // pickers show the org-qualified display_name, id as fallback.
                const pool = S_.dflashCandidates(models, m.id).map(
                    x => ({ value: x.id, label: x.display_name || x.id }));
                sb.append(seBind('select', 'dflash_draft_model',
                    { label: C.tf('uplift.ui.draft_model', 'Drafter model'), options: [{ value: '', label: C.tf('uplift.se.pick_drafter', 'Select draft model…') }, ...pool], picker: true }));
                // SYNC-1 run 55 (upstream f7d853bf #6260): classic retired the
                // whole DFlash tuning UI - weight bits, group size, draft
                // window, block size and verify mode are gone from the modal,
                // and the settings-file v3->v4 migration drops stored values
                // (the server still accepts the keys, so the payload and the
                // signature replica keep sending them from state defaults).
                // What remains is one checkbox riding classic's own i18n keys.
                sb.append(seBind('bool', 'dflash_draft_quant_enabled', {
                    label: C.tf('modal.model_settings.dflash_draft_quant', 'Use a quantized draft model for faster decoding'),
                    hint: C.tf('modal.model_settings.dflash_draft_quant_help', 'Loads the draft model as 4-bit. The draft also uses less memory.') }));
            }
    }
    if (CORE.seValues.deepseek_v41_ced_prefill_supported)
        g.append(seBind('bool', 'deepseek_v41_ced_prefill_enabled',
            { label: C.tf('modal.model_settings.deepseek_v41_ced_prefill', 'CED Prefill Acceleration (DeepSeek V4.1)'),
              hint: C.tf('modal.model_settings.deepseek_v41_ced_prefill_hint',
                  'Improves prefill speed by approximately 74–79% in tested configurations. Uses the model’s Causal Encoder–Decoder architecture to reduce decoder prefill computation.') }));
    // SYNC-1 run 48 (upstream e3d241c7 #5921): the Qwen4 Extended Fused
    // Decode row is gone - upstream retired the setting (the wide-proj fused
    // GDN decode is always on), removed it from ModelSettingsRequest and
    // deleted classic's row and i18n keys. Never re-add it.
    if (S.showsA8Prefill(m, CORE.seValues)) {
        // SYNC-1 fire 13 (upstream 18fe1c3 #4946): field family renamed to
        // a8_prefill_* and widened to DeepSeek V4.1 — labels now reuse
        // classic's own modal.model_settings.qwen_oq_a8* keys (translated in
        // all 10 locales through the mounted catalog; the old hardcoded EN
        // never resolved uplift.se.qwen35_oq_a8_enabled, seBind derives the
        // lookup key from the payload key).
        // SYNC-1 fire 18: classic appends a second line when THIS Mac has no
        // INT8 tensor units but a paired Prefill Accelerator Mac does
        // (modal.model_settings.qwen_oq_a8_helper_only, same condition:
        // a8_prefill_supported !== true && prefill_helper_node_id).
        // SYNC-1 run 21 (upstream faafcf15 #5155 + 1ed39eb #5083): the row
        // gains the amber 'May reduce quality' chip (classic
        // qwen_oq_a8_quality_badge, resolves through the mounted catalog),
        // the hint EN text now names MiniMax M3 too, and unset A8 reads as
        // OFF on the server - buildState mirrors the rule.
        // SYNC-1 run 96 (upstream 0cee3a17a #7366): classic EXTENDED this
        // hint (append-only reword - the sweep's prefix blind spot let the
        // stale copy through), so the EN fallback rides the new full text.
        const a8Hint = C.tf('modal.model_settings.qwen_oq_a8_hint',
            'Runs prefill with INT8 activations on supported Qwen, DeepSeek V4.1, MiniMax M3, Muse Glimmer and Mistral Large 5 models. Requires M5 or newer and the native kernels. Output quality may change, and it cannot be combined with ANE prefill. On some models, long prompts also use INT8 attention. Applies after the model reloads.');
        const a8HelperOnly = !!((m && m.a8_prefill_supported !== true)
                                && CORE.seValues.prefill_helper_node_id);
        seFam(g, 'a8_prefill_enabled',
            seBind('bool', 'a8_prefill_enabled',
                { label: C.tf('modal.model_settings.qwen_oq_a8', 'INT8 Activation Prefill'),
                  badge: C.tf('modal.model_settings.qwen_oq_a8_quality_badge',
                      'May reduce quality'),
                  hint: a8HelperOnly
                      ? a8Hint + ' ' + C.tf('modal.model_settings.qwen_oq_a8_helper_only',
                          'This Mac has no INT8 tensor units, so only the layers on the Prefill Accelerator Mac use INT8 activations.')
                      : a8Hint }),
            [seBind('number', 'a8_prefill_min_tokens',
                { label: C.tf('modal.model_settings.qwen_oq_a8_min_tokens', 'Minimum prompt tokens'), min: 1, step: 1 })]);
    }

    /* ---- memory saving (classic ms-memory): offload + KV quantization ---- */
    section('Memory Saving');
    // SYNC-1 run 96 (upstream a158d346c #7457, classic MO:802): the Skip
    // Vision Encoder row moved to the TOP of the section, ABOVE the
    // external-engine note and outside the dimmed block, and its gate became
    // visionEncoderBytes() - the effective external engine's encoder size
    // when one serves the model, else the model's own. Classic also dropped
    // the skip_vision_encoder_supported flag from the gate, so a Splash
    // checkpoint with an encoder shows the row too.
    const visionEncoderBytes = () => {
        const id = CORE.seValues.external_engine || '';
        const eng = id ? eeEngines.find(e => e.id === id) : null;
        return (eng ? eng.vision_encoder_bytes
            : (m && m.vision_encoder_bytes)) || 0;
    };
    if (visionEncoderBytes()) {
        const fmtB = n => C.fmtBytes ? C.fmtBytes(n) : String(n);
        sect.__body.append(seBind('bool', 'skip_vision_encoder', {
            label: C.tf('modal.model_settings.skip_vision_encoder', 'Skip Vision Encoder'),
            hint: C.tf('modal.model_settings.skip_vision_encoder_hint',
                'Image and video input stops working. Frees about {size}.')
                .replace('{size}', fmtB(visionEncoderBytes())) }));
    }
    if (extEngActive()) sect.__body.append(eeNote());   // UP-18 (3), classic MO:803
    g = grid();
    if (m.qwen4_ple_ssd_offload_supported || m.deepseek_v41_engram_ssd_offload_supported
            || m.hy4_engram_ssd_offload_supported
            || CORE.seValues.qwen4_ple_ssd_offload || CORE.seValues.deepseek_v41_engram_ssd_offload
            || CORE.seValues.hy4_engram_ssd_offload) {
        // classic #4415 merged the two per-family rows into ONE 'SSD
        // N-gram Offload' (ssdNgramOffloadKey): the server keeps both
        // keys, a model exposes at most one family — resolve the same way.
        // SYNC-1 run 32 (upstream b43daeb0 #5475, classic dashboard.js:3453):
        // Hy4 Flash Engram joins the ladder last; it has no forced state.
        const isQwen = m.qwen4_ple_ssd_offload_supported || !!CORE.seValues.qwen4_ple_ssd_offload;
        const isDs = !isQwen && (m.deepseek_v41_engram_ssd_offload_supported
            || !!CORE.seValues.deepseek_v41_engram_ssd_offload);
        const k = isQwen ? 'qwen4_ple_ssd_offload'
            : isDs ? 'deepseek_v41_engram_ssd_offload' : 'hy4_engram_ssd_offload';
        const forced = isQwen ? m.qwen4_ple_ssd_offload_forced
            : isDs ? m.deepseek_v41_engram_ssd_offload_forced : false;
        g.append(seBind('bool', k, { label: C.tf('modal.model_settings.ssd_ngram_offload', 'SSD N-gram Offload'),
            hint: forced
                ? C.tf('modal.model_settings.ssd_ngram_offload_forced', 'Required because resident loading exceeds the configured model-memory limit.')
                : C.tf('modal.model_settings.ssd_ngram_offload_hint', 'Keeps the large N-gram table on SSD and reads only the rows it needs. Saves memory, but speed depends on SSD reads. Changing this setting reloads the model.'),
            disabled: !!forced }));
    }
    // SYNC-1 run 96: the Skip Vision Encoder row moved to the top of this
    // section (above the external-engine note) with classic - it is NOT
    // re-added here behind MoE Expert Offload.
    if (m.moe_expert_offload_supported && !S.isDiffusion(m)) {
        // UP-18 (1): classic MO:845 — the OFFLOAD toggle is locked while an
        // incompatible spec path is on (MTP only when the model disallows).
        const offLock = (!!CORE.seValues.mtp_enabled && !(m.moe_offload_allows_mtp === true))
            || !!CORE.seValues.vlm_mtp_enabled || !!CORE.seValues.dflash_enabled
            // SYNC-1 (upstream 95e0fd6 #4819, MO:857): mutual lock with the
            // fp16 recast — the server 400s the pair (validate mirrors it).
            || CORE.seValues.activation_fp16_enabled === true;
        const offRow = seBind('bool', 'moe_expert_offload_enabled', {
            label: 'MoE Expert Offload',
            disabled: offLock,
            hint: C.tf(m.moe_offload_allows_mtp === true
                    ? 'modal.model_settings.moe_expert_offload_speculative_hint_v41'
                    : 'modal.model_settings.moe_expert_offload_speculative_hint',
                m.moe_offload_allows_mtp === true
                    ? 'This model pairs expert offload with Lightning MTP.'
                    : 'Speculative decoding (MTP/DFlash) needs the experts resident.') });
        if (offLock) offRow.title = C.tf('uplift.se.offload_lock', 'Disable the active speculative-decoding path first.');
        // UP-18 (7): classic's 5..95 % ladder (MOE_EXPERT_OFFLOAD_MIN/
        // MAX_PERCENT, dashboard.js:12-13) on the fraction mirror
        const fracRow = seBind('number', 'moe_expert_offload_resident_fraction',
            { label: C.tf('uplift.ui.resident_experts_fraction', 'Resident experts (fraction)'), min: 0.05, max: 0.95, step: 0.05 });
        const offFam = seFam(g, 'moe_expert_offload_enabled', offRow, [fracRow]);
        // UP-55 (upstream d520df3 #4858): classic sizes the residency
        // against this Mac's prompt reserve and offers a one-click apply —
        // GET models/<id>/moe-offload-fit, re-queried only when a flag that
        // changes the estimate moves (mtp / the two ssd offloads).
        {
            const fitP = document.createElement('p');
            fitP.className = 'se-hint';
            fitP.hidden = true;
            offFam.append(fitP);
            const fmtB = n => C.fmtBytes ? C.fmtBytes(n) : String(n);
            const fitTxt = (key, en, fit) => C.tf(key, en)
                .replace('{percent}', fit.max_percent)
                .replace('{size}', fmtB(fit.bytes))
                .replace('{reserve}', fmtB(fit.reserve_bytes));
            let fitUrl = null;
            const loadFit = () => {
                const p = S.buildPayload(CORE.seValues, seModelEntry());
                const q = new URLSearchParams();
                for (const k of ['mtp_enabled', 'qwen4_ple_ssd_offload',
                                 'deepseek_v41_engram_ssd_offload'])
                    q.set(k, String(!!p[k]));
                const url = `${API}/admin/api/models/${encodeURIComponent(m.id)}/moe-offload-fit?${q}`;
                if (url === fitUrl) return;
                fitUrl = url;
                MM_GLUE.fetchJson(url).then(fit => {
                    // a late answer for a superseded request or a closed
                    // editor writes nothing (classic's url-guard, mirrored)
                    if (fitUrl !== url || !fitP.isConnected) return;
                    const st = fit && fit.status;
                    fitP.textContent = '';
                    if (st === 'fit') {
                        const b = document.createElement('button');
                        b.type = 'button'; b.className = 'se-btn act';
                        b.textContent = fitTxt('modal.model_settings.moe_expert_offload_fit',
                            'Fit to memory: {percent}% resident (~{size}) leaves about {reserve} for prompts',
                            fit);
                        // classic writes the percent ladder then re-clamps
                        // through its own handler — we drive the SAME input
                        // event the user would, so dirty/save stay honest
                        b.onclick = () => {
                            const wi = fracRow.querySelector('input');
                            if (!wi) return;
                            wi.value = String(Math.max(0.05,
                                Math.min(0.95, (fit.max_percent || 5) / 100)));
                            wi.dispatchEvent(new Event('input', { bubbles: true }));
                        };
                        fitP.append(b);
                        fitP.hidden = false;
                    } else if (st === 'no_fit') {
                        fitP.textContent = fitTxt('modal.model_settings.moe_expert_offload_no_fit',
                            "Even 5% resident leaves less than {reserve} for prompts under this Mac's memory limit.",
                            fit);
                        fitP.hidden = false;
                    }
                    // 'unknown' / 'resident' stay silent, like classic
                }).catch(() => { /* older keg without the endpoint: silent */ });
            };
            const fitKeys = new Set(['mtp_enabled', 'qwen4_ple_ssd_offload',
                                     'deepseek_v41_engram_ssd_offload']);
            const fitHost = document.getElementById('se-fields') || g;
            if (fitHost.__fitLis) fitHost.removeEventListener('change', fitHost.__fitLis);
            fitHost.__fitLis = ev => {
                const r = ev.target && ev.target.closest && ev.target.closest('[data-key]');
                if (r && fitKeys.has(r.dataset.key)) {
                    clearTimeout(fitHost.__fitTid);
                    fitHost.__fitTid = setTimeout(loadFit, 250);
                }
            };
            fitHost.addEventListener('change', fitHost.__fitLis);
            loadFit();
        }
    }
    if (CORE.seValues.turboquant_kv_enabled !== undefined) {
        // U41: no diffusion gate — classic shows TurboQuant for every model
        // (parity, user: "turboquant toggle is missing in model settings")
        // U41: classic's fixed ladder, not a 0.25-step free number
        // (user: bits can't be quarters)
        // UX-5 (user): ONE band [toggle | scheme | bits] — grouped, on the
        // shared column tracks, bits greyed + disabled until the toggle is on
        // SYNC-1 (upstream 7ffa8d4 #4659): classic renamed the family to
        // 'KV cache compression' and added a Format select; affine4/affine8
        // pin bits to 4/8 (the server 400s on any other pair). data-gate
        // only speaks bool, so the scheme->bits pin is wired by hand below.
        const tqSchemeRow = seBind('select', 'turboquant_kv_scheme', {
            label: 'Format',
            options: ['turboquant', 'affine4', 'affine8'].map(v => ({
                value: v, label: v === 'turboquant' ? 'TurboQuant'
                    : (v === 'affine4' ? 'Affine4 (4-bit)' : 'Affine8 (8-bit)') })) });
        const tqBitsRow = seBind('select', 'turboquant_kv_bits',
            { label: C.tf('uplift.ui.bits_per_channel', 'Bits per channel'),
              options: [2, 2.5, 3, 3.5, 4, 6, 8].map(v => ({ value: String(v), label: C.tf('uplift.se.n_bit', '{n}-bit', { n: v }) })) });
        const tqBoolRow = seBind('bool', 'turboquant_kv_enabled', { label: C.tf('modal.model_settings.turboquant_kv', 'TurboQuant KV Cache'),
            // UP-18 (2): classic MO:881-886 — a PAROQUANT checkpoint
            // cannot carry a quantized KV cache (reason tooltip); VLM
            // MTP also owns the memory/spec slot.
            disabled: !!CORE.seValues.is_paroquant || !!CORE.seValues.vlm_mtp_enabled,
            hint: C.tf('modal.model_settings.turboquant_kv_hint',
                'Compress KV cache using vector quantization. Lower bits = more compression, higher bits = better quality. Supports 2 to 8 bits.') });
        if (CORE.seValues.is_paroquant || CORE.seValues.vlm_mtp_enabled)
            tqBoolRow.title = CORE.seValues.is_paroquant
                ? (CORE.seValues.paroquant_reason || C.tf('uplift.se.paroquant', 'Paroquant checkpoint'))
                : C.tf('uplift.se.vlm_kv_lock', 'VLM MTP cannot be combined with KV cache compression.');
        const tqFam = seFam(g, 'turboquant_kv_enabled', tqBoolRow,
            [tqSchemeRow, tqBitsRow]);
        const tqBitsCtl = tqBitsRow.querySelector('select');
        const kvSchemeSync = () => {
            const s = CORE.seValues.turboquant_kv_scheme || 'turboquant';
            const pin = s === 'affine4' ? 4 : s === 'affine8' ? 8 : null;
            // UX-Z (user 2026-10-20): an affine format IS its bit depth —
            // classic hides the ladder under affine (x-show scheme ===
            // 'turboquant'); a greyed but visible Bits row read as a second
            // setting ('Affine8 turns into two settings').
            tqBitsRow.hidden = pin !== null;
            if (pin !== null && Number(CORE.seValues.turboquant_kv_bits) !== pin) {
                tqBitsCtl.value = String(pin);
                tqBitsCtl.dispatchEvent(new Event('change'));   // normal write path (dirty + save state)
            }
            // re-assert AFTER the dispatch: the bits change runs
            // seRefreshGates, which re-enables every active-gate control
            tqBitsCtl.disabled = pin !== null || CORE.seValues.turboquant_kv_enabled !== true;
        };
        // bubble listener on the band: covers scheme changes, master
        // re-enables and bits edits alike (seRefreshGates from unrelated
        // fields re-enables bits; the next edit or save re-pins it)
        tqFam.addEventListener('change', kvSchemeSync);
        kvSchemeSync();   // an already-affine stored state renders pinned
    }

    /* ---- advanced (classic ms-advanced): security, reasoning, limits,
       grammar, parser, chat-template kwargs ---- */
    section('Advanced Settings');
    if (extEngActive()) sect.__body.append(eeNote());   // UP-18 (3), classic MO:1230
    g = grid();
    g.append(seBind('bool', 'trust_remote_code', { label: C.tf('modal.model_settings.trust_remote_code', 'Trust Remote Code'),
        hint: C.tf('modal.model_settings.trust_remote_code_hint', 'Lets the model repo run arbitrary Python at load. Only enable for trusted publishers.') }));
    // SYNC-1 2026-10-13 (upstream external_engine, splash): serve the model
    // from another engine's process. Classic renders it inside the Advanced
    // block, hidden for diffusion and when the model has no candidate
    // engines; the choice is engine-load material (engine_pool signature)
    // -> RUNTIME_SETTING_KEYS routes it through the deferred store, so the
    // classic PUT never sees it and a loaded model is not auto-unloaded.
    const eeList = (m && m.external_engines) || [];
    if (!S.isDiffusion(m) && eeList.length) {
        // SYNC-1 run 46 (upstream 95c0d58f #5844): classic now lists EVERY
        // candidate engine (incompatible ones stay visible, disabled, with
        // their reason in the label), hints through the new
        // external_engine_select_hint key, paints an amber line with the
        // reasons when NOTHING fits (externalEngineReason) and an amber
        // line with the selected compatible engine's note
        // (externalEngineNote).
        const eeOpts = [{ value: '', label: C.tf('uplift.se.native_engine', 'Native oMLX engine') }].concat(
            eeList.map(e => ({ value: e.id,
                label: e.compatible ? e.label : (e.label + ': ' + e.reason) })));
        const eeNoteLine = document.createElement('div');
        eeNoteLine.className = 'se-hint se-hint-warn';
        eeNoteLine.hidden = true;
        // classic downloadEngineDraft: an engine that cannot run this
        // checkpoint may name a repo it can run (draft_repo); offer it
        const eeDraftBtn = document.createElement('button');
        eeDraftBtn.type = 'button'; eeDraftBtn.className = 'se-btn';
        eeDraftBtn.hidden = true;
        eeDraftBtn.onclick = () => {
            const repoId = eeDraftBtn.dataset.repo;
            if (!repoId) return;
            eeDraftBtn.disabled = true;
            D.postJson(`${API}/admin/api/hf/download`, { repo_id: repoId })
                .then(() => D.toast(C.tf('js.success.download_started', 'Download started: {repo_id}')
                    .replace('{repo_id}', repoId)))
                .catch(e => D.toast(C.tf('js.error.start_download_failed', 'Failed to start download')
                    + ': ' + D.errText(e), 'error'))
                .finally(() => { eeDraftBtn.disabled = false; });
        };
        function eeSyncNote() {
            // classic externalEngineNote(): the SELECTED engine's note, and
            // only while it is compatible (MO:1031 + dashboard.js)
            const sel = eeList.find(z => z.id === (CORE.seValues.external_engine || ''));
            const note = sel && sel.compatible ? (sel.note || '') : '';
            eeNoteLine.textContent = note;
            eeNoteLine.hidden = !note;
            // classic externalEngineDraftRepo(): selected engine, else the first
            const eng = sel || eeList[0];
            const repo = eng && !eng.compatible ? (eng.draft_repo || '') : '';
            eeDraftBtn.dataset.repo = repo;
            eeDraftBtn.hidden = !repo;
            eeDraftBtn.textContent = repo ? C.tf('modal.model_settings.external_engine_get_draft',
                'Download {repo_id}').replace('{repo_id}', repo) : '';
        }
        const eeRow = seBind('select', 'external_engine', {
            label: C.tf('modal.model_settings.external_engine_select', 'Engine'),
            // UP-18 (3): a GGUF carries no native engine — an empty pick
            // still runs externally (classic effectiveExternalEngine +
            // external_engine_gguf hint, MO:938)
            hint: gguf
                ? C.tf('modal.model_settings.external_engine_gguf',
                    'GGUF models run on an external engine only.')
                : C.tf('modal.model_settings.external_engine_select_hint',
                    "Splash: incoai's Metal engine with DFlash2 speculative decoding. Transformers (experimental): Hugging Face weights on PyTorch, text and images on supported vision models. Set them up in Settings \u2192 Integrations."),
            options: eeOpts, picker: true,
            onChange: () => {
                // seBind's if/else: an onChange REPLACES the default gate
                // refresh, so keep both halves
                eeSyncNote();
                seRefreshGates(document.getElementById('se-fields') || document);
            } });
        g.append(eeRow);
        const eeSel = eeRow.querySelector('select');
        if (eeSel) for (const el of [...eeSel.options]) {
            const e = eeList.find(z => z.id === el.value);
            if (e && !e.compatible) el.disabled = true;   // classic :disabled
        }
        // classic externalEngineReason(): shown only when no engine is
        // compatible (dashboard.js returns '' as soon as one fits).
        // SYNC-1 run 55 (upstream f7d853bf #6260): the multi-engine reason
        // joins with NEWLINES and the classic <p> gained
        // whitespace-pre-line - one reason per line, so mirror the
        // separator and the wrapping style.
        if (!eeList.some(e => e.compatible)) {
            const bad = document.createElement('div');
            bad.className = 'se-hint se-hint-warn';
            bad.style.whiteSpace = 'pre-line';
            bad.textContent = eeList.map(e => eeList.length > 1
                ? (e.label + ': ' + e.reason) : e.reason).join('\n');
            g.append(bad);
        }
        g.append(eeNoteLine, eeDraftBtn);
        eeSyncNote();
    }
    if (!S.isDiffusion(m)) {
        // NOTE: preserve_thinking has NO widget in the classic modal (it
        // only appears in the diffusion unsupported-field lists) — parity:
        // none here.
            seFam(g, 'enableThinkingBudget',
                seBind('bool', 'enableThinkingBudget', { label: C.tf('modal.model_settings.thinking_budget', 'Thinking Budget'),
                    hint: C.tf('modal.model_settings.thinking_budget_hint',
                        'Limit thinking tokens for reasoning models. Forces end of thinking when exceeded.') }),
                [seBind('number', 'thinking_budget_tokens',
                    { label: C.tf('uplift.ui.thinking_budget_tokens', 'Thinking budget (tokens)'), min: 1, step: 1 })]);

        // cache_reasoning_output: tri-state (null = auto: cache when
        // history preserves think-tags). Upstream #3525; additive,
        // same keys as the API.
            {
                const cv = CORE.seValues.cache_reasoning_output;
                g.append(seBind('select', 'cache_reasoning_output', {
                    label: C.tf('uplift.ui.cache_reasoning_output', 'Cache Reasoning Output'),
                    hint: C.tf('uplift.se.cache_reasoning_hint', 'Cache <think> output for the next turn. Auto = only when history keeps it.'),
                    options: [{ value: '', label: C.tf('uplift.chat.auto', 'Auto') },
                              { value: 'true', label: C.tf('uplift.se.opt_always', 'Always') },
                              { value: 'false', label: C.tf('uplift.se.opt_never', 'Never') }],
                }));
                const sel = g.lastChild.querySelector('select');
                sel.value = cv === true ? 'true' : cv === false ? 'false' : '';
                sel.addEventListener('change', () => {
                    CORE.seValues.cache_reasoning_output =
                        sel.value === '' ? null : sel.value === 'true'; });
            }

    }

    /* ---- SYNC-1 (upstream d59d797 #4855 + 95e0fd6 #4819): GPU Power
       Limit and Float16 Activations join the Advanced column after the
       thinking rows, matching classic's template order (Thinking 1005 →
       GPU 1028 → FP16 1083 → Tool Result 1105). Classic gates the whole
       column on llm/vlm — the uplift non-llm branch never reaches this
       code — and puts NO diffusion gate on these two rows, so they live
       BETWEEN the diffusion-gated blocks. ---- */
    {
        const gpuSup = CORE.seValues.gpu_power_limit_supported === true;
        const gpuOn = CORE.seValues.enableGpuPowerLimit === true;
        const gpuWattsRow = seBind('number', 'gpu_power_limit_w', {
            label: C.tf('uplift.ui.gpu_power_limit_watts', 'Power limit (W)'),
            min: 2, max: 1000, step: 1 });
        const gpuFam = seFam(g, 'enableGpuPowerLimit',
            seBind('bool', 'enableGpuPowerLimit', {
                label: C.tf('modal.model_settings.gpu_power_limit', 'GPU Power Limit'),
                hint: C.tf('modal.model_settings.gpu_power_limit_hint',
                    'Caps GPU power for the whole Mac while this model generates, from 2 to 1000 W. It only helps below the usual draw. For example, an M5 Max uses about 25 W to generate an answer: 10 W saves about 40% energy per token and 5 W about half.'),
                // classic: the switch is clickable only when this Mac can
                // cap — or to turn OFF a limit a newer server stored
                disabled: !gpuSup && !gpuOn,
                // classic's click seeds 10 W when enabling an empty input.
                // NOTE: seBind's listener does onChange OR seRefreshGates —
                // carrying onChange means we must run the gate refresh
                // ourselves or the watts input stays disabled (live-caught
                // on the board, fire 9).
                onChange: vals => {
                    if (vals.enableGpuPowerLimit && !vals.gpu_power_limit_w) {
                        vals.gpu_power_limit_w = 10;
                        const wi = gpuWattsRow.querySelector('input');
                        if (wi) wi.value = '10';
                    }
                    seRefreshGates(document.getElementById('se-fields') || document);
                } }),
            [gpuWattsRow]);
        if (!gpuSup) {
            const warn = document.createElement('p');
            warn.className = 'se-hint';
            warn.textContent = C.tf('modal.model_settings.gpu_power_limit_unsupported',
                "This Mac's GPU does not support a power limit.");
            gpuFam.append(warn);
        }
        // classic's measured-cost guide (MO:1060-1080) — same static table
        const det = document.createElement('details');
        det.className = 'se-sub';
        const sum = document.createElement('summary');
        sum.textContent = C.tf('modal.model_settings.gpu_power_limit_guide_title',
            'Measured on M5 Max (other chips differ)');
        det.append(sum);
        const gt = document.createElement('table');
        const ghead = document.createElement('tr');
        [['Limit', 'gpu_power_limit_guide_limit'],
         ['Answer speed', 'gpu_power_limit_guide_answer'],
         ['Energy per token', 'gpu_power_limit_guide_energy'],
         ['Prompt speed', 'gpu_power_limit_guide_prompt']].forEach(([en, k]) => {
            const th = document.createElement('th');
            th.textContent = C.tf('modal.model_settings.' + k, en);
            ghead.append(th);
        });
        gt.append(ghead);
        [[C.tf('modal.model_settings.gpu_power_limit_guide_none', 'No limit'),
          'GPU 23-27 W', '-', 'GPU 67-76 W'],
        ['30-40 W', '0%', '0%', '-14 ~ -30%'],
        ['20 W', '-3 ~ -4%', '-11 ~ -12%', '-38 ~ -44%'],
        ['15 W', '-6 ~ -7%', '-25 ~ -29%', '-49 ~ -53%'],
        ['10 W', '-14 ~ -18%', '-37 ~ -43%', '-59 ~ -64%'],
        ['5 W', '-36 ~ -48%', '-49 ~ -52%', '-75 ~ -78%'],
        ['2 W', '-67 ~ -78%', '-47 ~ -52%', '-90 ~ -91%'],
        ].forEach(cells => {
            const tr = document.createElement('tr');
            cells.forEach(c => {
                const td = document.createElement('td');
                td.textContent = c;
                tr.append(td);
            });
            gt.append(tr);
        });
        det.append(gt);
        const gnote = document.createElement('p');
        gnote.textContent = C.tf('modal.model_settings.gpu_power_limit_guide_note',
            '30 W or more barely changes answer speed. Below 5 W, energy per token stops falling and answers only get slower. The minimum is 2 W. Other requests and apps also slow down while the limit is active. Benchmarks run without it.');
        det.append(gnote);
        gpuFam.append(det);
    }
    if (CORE.seValues.activation_fp16_supported) {
        // classic MO:1095: offload locks the recast (and the recast locks
        // offload); the row renders only when the server says this GPU
        // generation + checkpoint bf16 leaves can take it
        const fpLock = CORE.seValues.moe_expert_offload_enabled === true;
        const fpRow = seBind('bool', 'activation_fp16_enabled', {
            label: C.tf('modal.model_settings.activation_fp16', 'Float16 Activations'),
            hint: C.tf('modal.model_settings.activation_fp16_hint',
                "Converts the bfloat16 scales, norms and embeddings of this model to float16 at load. M1 and M2 GPUs emulate bfloat16, so prefill and decode run faster. Output can differ slightly from bfloat16. Not available with MoE expert offload."),
            disabled: fpLock && !CORE.seValues.activation_fp16_enabled });
        if (fpLock) {
            fpRow.title = C.tf('uplift.se.fp16_moe_lock', 'MoE expert offload is on - disable it before turning on float16 activations.');
            const fi = fpRow.querySelector('input');
            if (fi) fi.title = fpRow.title;
        }
        g.append(fpRow);
    }
    if (!S.isDiffusion(m)) {
        seFam(g, 'enableToolResultLimit',
            seBind('bool', 'enableToolResultLimit', { label: C.tf('modal.model_settings.limit_tool_result', 'Limit Tool Result Tokens'),
                hint: C.tf('modal.model_settings.limit_tool_result_hint', 'Truncate large tool results (e.g. file reads) to a token limit') }),
            [seBind('number', 'max_tool_result_tokens',
                { label: C.tf('uplift.ui.tool_result_token_limit', 'Tool result token limit'), min: 1, step: 1 })]);
    }
    if (!S.isDiffusion(m)) {
        const ggWrap = seBind('textarea', 'guided_grammar', {
            // FE-7: label key, NOT uplift.ui.guided_grammar — that one is
            // the banner string 'GUIDED GRAMMAR — ' built for the expand
            // head (:1014); as a field label it hung the em-dash off every
            // non-EN locale.
            label: C.tf('modal.model_settings.guided_grammar', 'Guided Grammar'),
            hint: C.tf('uplift.se.grammar_hint', 'EBNF / regex / JSON-schema grammar applied to generation when enabled.') });
        ggWrap.classList.add('se-wide');
        const ggInp = ggWrap.querySelector('textarea');
        // U2: EBNF in a 3-row box is unworkable — EXPAND opens a roomy
        // full-width grammar well. Edits flow back through the textarea's
        // own input event so dirty-marking and tab bookkeeping stay exact.
        const expandB = document.createElement('button');
        expandB.type = 'button'; expandB.className = 'se-btn act';
        expandB.textContent = C.tf('uplift.se.expand', 'EXPAND') + ' \u2922'; expandB.title = C.tf('uplift.ui.edit_the_grammar_in_a_larger_window', 'Edit the grammar in a larger window');
        expandB.onclick = () => openGrammarPop(ggInp, expandB);
        // R10-9: preset examples. Shape is server-pluggable later: keep it
        // a list of {id, display_name, grammar} so a route can replace this.
        const GRAMMAR_PRESETS = [
            { id: 'json-object', display_name: C.tf('uplift.se.grammar_json', 'JSON object envelope'), grammar:
                'root   ::= "{" ws "\\"name\\"" ws ":" ws string ws "," ws "score" ws ":" ws number ws "}"\n'
              + 'string ::= "\\"" [^"\\\\]* "\\"\\" | "\\\\" any "\\\\" any\n'
              + 'number ::= "-"? [0-9]+ ("." [0-9]+)?\nws       ::= " "*' },
            { id: 'regex-date', display_name: C.tf('uplift.se.grammar_date', 'Regex: ISO date'), grammar:
                'root ::= [0-9] [0-9] [0-9] [0-9] "-" [0-1] [0-9] "-" [0-3] [0-9]' },
            { id: 'ebnf-calc', display_name: C.tf('uplift.se.grammar_math', 'EBNF: math expression'), grammar:
                'root     ::= expr\nexpr     ::= term (("+" / "-") term)*\nterm     ::= atom (("*" / "/") atom)*\natom     ::= [0-9]+ / "(" expr ")"' },
        ];
        const presetSel = document.createElement('select');
        presetSel.title = C.tf('uplift.ui.insert_an_example_grammar', 'Insert an example grammar');
        const ph = document.createElement('option');
        ph.value = ''; ph.textContent = C.tf('uplift.se.insert_example', 'Insert example…');
        presetSel.append(ph, ...GRAMMAR_PRESETS.map(p => {
            const o = document.createElement('option');
            o.value = p.id; o.textContent = p.display_name; return o; }));
        presetSel.onchange = () => {
            const p = GRAMMAR_PRESETS.find(x => x.id === presetSel.value);
            presetSel.value = '';
            if (!p) return;
            // go through the widgets' own events so dirty-marking and tab
            // override bookkeeping happen exactly like manual editing
            if (ggInp.disabled) {
                const en = document.querySelector(
                    '#se-fields [data-key="guided_grammar_enabled"] input[type=checkbox]');
                if (en && !en.checked) en.click();   // flips CORE.seValues + enables textarea
            }
            ggInp.value = p.grammar;
            ggInp.dispatchEvent(new Event('input', { bubbles: true }));
        };
        // R10-14: grammar toggle + textarea + preset dropdown form one
        // framed unit; the box is always present, visibly disabled when off
        const gsb = sub(g);
        gsb.classList.add('se-sub-keep');
        gsb.append(seBind('bool', 'guided_grammar_enabled',
            { label: C.tf('modal.model_settings.guided_grammar', 'Guided Grammar'),
              hint: C.tf('modal.model_settings.guided_grammar_hint',
                  'Apply an EBNF grammar by default for this model.')
            // UX-5: no manual enable dance anymore — the well below is a
            // gated box and the default seRefreshGates() path handles it
            }));
        // UX-6 (user 2026-10-03): the example dropdown and EXPAND sat in the
        // textarea's own flex ROW — three side-by-side items squeezed the
        // EBNF well to a third of its box and nothing lined up. Now: textarea
        // full width on its own line, example + EXPAND in an action row
        // BELOW it (UX-6c: example at the left edge, EXPAND at the right
        // edge — under the textarea's bottom-right corner).
        const ggActions = document.createElement('div');
        ggActions.className = 'grammar-actions';
        ggActions.append(presetSel, expandB);
        ggWrap.querySelector('.se-ctl').append(ggActions);
        // UX-5 (user): the whole grammar well (textarea + presets + EXPAND)
        // greys AND disables until the toggle is on; the toggle itself
        // stays live — the gate box wraps only the children
        const ggGate = seGate(seGatedDiv('se-grammar'), 'guided_grammar_enabled');
        ggGate.append(ggWrap);
        gsb.append(ggGate);
    }
    if (!S.isDiffusion(m)) {
        // assistant-prefill build patch: the reply starts with this text on
        // every chat request. Verbatim (no trim). The row leaves when the
        // live server's schema does not know the key (older keg).
        const apWrap = seBind('textarea', 'assistant_prefill', {
            label: C.tf('modal.model_settings.assistant_prefill', 'Assistant Prefill'),
            hint: C.tf('modal.model_settings.assistant_prefill_hint',
                'Text the reply starts with on every chat request. The model continues from it, and the response does not repeat it. Leave empty to turn it off.') });
        apWrap.classList.add('se-wide');
        g.append(apWrap);
        Promise.resolve(MM_GLUE.modelSettingsFields()).then(fields => {
            if (fields && !fields.has('assistant_prefill')) apWrap.remove();
        }).catch(() => {});
    }

    if (!S.isDiffusion(m))
            if (CORE.seValues.reasoning_parser !== undefined || m.reasoning_parsers) {
                // R10-7: classic fills this list from /admin/api/grammar/parsers
                // (xgrammar builtin registry); model-reported list is usually empty.
                const seen = new Set();
                // RUN 81 (upstream 200db5b30): classic renamed the empty-option
                // label key reasoning_parser_none -> reasoning_parser_auto and
                // the text None -> Auto; ride the classic key.
                const rp = [{ value: '', label: C.tf('modal.model_settings.reasoning_parser_auto', 'Auto') }];
                const add = (value, label) => {
                    if (!value || seen.has(value)) return;
                    seen.add(value); rp.push({ value, label: label != null ? label : value });
                };
                (CORE.GRAMMAR_PARSERS || []).forEach(p => add(p.value,
                    p.label + (p.models && p.models.length ? ' (' + p.models.join(', ') + ')' : '')));
                (m.reasoning_parsers || []).forEach(v => add(v));
                add(CORE.seValues.reasoning_parser || '');
                g.append(seBind('select', 'reasoning_parser', { label: 'Reasoning Parser', options: rp }));
            }

    /* chat-template kwargs: classic ms-advanced — join the open box */
    if (!S.isDiffusion(m)) {
        const kwh = document.createElement('div');
        kwh.className = 'se-subhead'; kwh.textContent = C.tf('modal.model_settings.chat_template_kwargs', 'Chat Template Kwargs');
        sect.__body.append(kwh);
        renderCtKwargs(sect.__body);

        /* ---- SYNC-1 run 29 (upstream f50cd819 #5449): LoRA adapter picker,
           rendered directly after the kwargs block and hidden only for
           diffusion models, exactly where classic puts it
           (_modal_model_settings.html:1365). The adapter is applied at engine
           load and never served on its own, so the row is RELOAD material
           (modelspec RUNTIME_SETTING_KEYS). An option the server cannot apply
           stays visible but disabled, and the saved pick keeps its reason line
           so the user can always see and clear what is stored. ---- */
        {
            const adapters = seLoraAdapters();
            const cur = CORE.seValues.lora_adapter || '';
            // classic loraAdapterOptions: a saved path outside the model
            // folders still shows as selected.
            const listed = cur && !adapters.some(a => a.path === cur)
                ? [{ id: cur, path: cur, problem: null }] : [];
            const opts = listed.concat(adapters);
            // classic loraAdapterLabel: name · r<rank> · <size>. SYNC-1 run
            // 50 (upstream f4c04f42 #6033): a refused adapter (disabled
            // below) reads 'name · Unsupported' instead.
            const loraOff = a => !!a.problem && a.path !== cur;
            const loraLabel = a => loraOff(a)
                ? [a.id, C.tf('modal.model_settings.lora_adapter_unsupported', 'Unsupported')].join(' · ')
                : [a.id]
                    .concat(a.rank ? ['r' + a.rank] : [])
                    .concat(a.size_formatted ? [a.size_formatted] : []).join(' · ');
            const loraGrid = grid();
            const loraRow = seBind('select', 'lora_adapter', {
                label: C.tf('modal.model_settings.lora_adapter', 'LoRA Adapter'),
                hint: C.tf('modal.model_settings.lora_adapter_hint',
                    'Apply a LoRA adapter from the model folders on top of these weights. Applies after the model reloads.'),
                options: [{ value: '',
                    label: C.tf('modal.model_settings.lora_adapter_none', 'None') }]
                    .concat(opts.map(a => ({ value: a.path, label: loraLabel(a) }))),
            });
            loraGrid.append(loraRow);
            const loraSel = loraRow.querySelector('select');
            if (loraSel) for (const el of [...loraSel.options]) {
                const a = opts.find(z => String(z.path) === el.value);
                if (a && loraOff(a)) el.disabled = true;
            }
            // classic reads the info/problem lines from the LOADED list only,
            // so a path that is not on disk stays a bare selected option.
            const chosen = cur ? (adapters.find(a => a.path === cur) || null) : null;
            if (chosen && chosen.base_model) {
                const info = document.createElement('div');
                info.className = 'se-hint';
                info.textContent = C.tf('modal.model_settings.lora_adapter_info',
                    'Trained on {base} · {targets}')
                    .replace('{base}', chosen.base_model || '')
                    .replace('{targets}', (chosen.targets || []).join(', '));
                loraGrid.append(info);
            }
            if (chosen && chosen.problem) {
                const bad = document.createElement('div');
                bad.className = 'se-hint se-hint-warn';
                bad.textContent = String(chosen.problem);
                loraGrid.append(bad);
            }
            if (!adapters.length && !cur) {
                const none = document.createElement('div');
                none.className = 'se-hint';
                none.textContent = C.tf('modal.model_settings.lora_adapter_empty',
                    'No LoRA adapters found. Put an adapter folder (with adapter_config.json) in a model folder.');
                loraGrid.append(none);
            }
            sect.__body.append(loraGrid);
        }
    }

    /* ---- experimental (classic ms-experimental): ANE + index cache + SpecPrefill ---- */
    section('Experimental Features');
    g = grid();
    // UP-18 (4): classic MO:1538 — the Index Cache row exists only for the
    // DSA families (deepseek_v32 / glm_moe_dsa); its frequency rides the
    // 2..16 ladder and clears on disable (buildPayload sends 0).
    if (!S.isDiffusion(m) &&
            S.DSA_MODEL_TYPES.has(S.normType(m && m.config_model_type)))
            seFam(g, 'enableIndexCache',
                (() => {
                    const icBool = seBind('bool', 'enableIndexCache', { label: C.tf('modal.model_settings.index_cache', 'Index Cache'),
                        disabled: !!CORE.seValues.is_paroquant,   // UP-18 (2), MO:1546-1551
                        hint: C.tf('modal.model_settings.index_cache_hint', 'Skip redundant indexer computation in DSA layers (DeepSeek V3/GLM-5).') });
                    if (CORE.seValues.is_paroquant)
                        icBool.title = CORE.seValues.paroquant_reason || C.tf('uplift.se.paroquant', 'Paroquant checkpoint');
                    return icBool;
                })(),
                [seBind('number', 'index_cache_freq',
                    { label: C.tf('modal.model_settings.index_cache_freq', 'Frequency (every Nth layer keeps indexer)'), min: 2, max: 16, step: 1 })]);
    /* SYNC-1 run 38 (upstream 6ff0b269 #5640): LoopCD contrastive decoding.
       Classic renders the block for ONE config type only
       (_modal_model_settings.html:1758: config_model_type === 'inkling2_loop')
       and shows the second switch only while the master is on - the same
       always-rendered-and-gated shape uplift's seFam bands use (UX-2).
       Labels and hints reuse classic's own i18n keys through the mounted
       catalog, so all 12 classic locales translate them with zero uplift
       locale edits (run-13 doctrine). Classic also paints an arXiv link
       beside the hint; the se-hint element is text-only, so the link is the
       one classic affordance this side does not carry. */
    if (!S.isDiffusion(m) &&
            S.normType(m && m.config_model_type) === 'inkling2_loop')
        seFam(g, 'loopcd_enabled',
            seBind('bool', 'loopcd_enabled', {
                label: C.tf('modal.model_settings.loopcd', 'LoopCD'),
                hint: C.tf('modal.model_settings.loopcd_hint',
                    'Contrasts the last loop pass with the first when choosing each token. Can improve answers, but runs the final layers twice, so it is slower and uses more memory.') }),
            [seBind('bool', 'loopcd_skip_thinking', {
                label: C.tf('modal.model_settings.loopcd_skip_thinking',
                    'Exclude thinking blocks'),
                hint: C.tf('modal.model_settings.loopcd_skip_thinking_hint',
                    'Leaves thinking and block or tool-call markers as is and applies LoopCD only to the answer and tool-call contents. The LoopCD authors recommend this for coding agents.') })]);
    // ANE prompt processing lives in the same section as classic
    const gAne = document.createElement('div');
    gAne.className = 'pair'; sect.__body.append(gAne);
    if (m.ane_prefill_backend && !S.isDiffusion(m)) renderAne(container, gAne);
    if (!S_.isDiffusion(m)) {
        const sph = document.createElement('div');
        sph.className = 'se-subhead'; sph.textContent = 'SpecPrefill';   // i18n-exempt: feature name
        sect.__body.append(sph);
        g = grid();
            if (CORE.seValues.specprefill_enabled !== undefined) {
                const pool = S_.specprefillCandidates(models, m.id).map(
                    x => ({ value: x.id, label: x.display_name || x.id }));
                // UX-5 (user): ONE band, four cells, TWO balanced lines —
                // [toggle | draft model] then [keep rate | threshold]
                // UP-18 (2): classic MO:1576-1581 — SpecPrefill is off
                // limits for PAROQUANT checkpoints; VLM MTP takes the slot.
                const spBool = seBind('bool', 'specprefill_enabled', { label: 'SpecPrefill',
                    disabled: !!CORE.seValues.is_paroquant || !!CORE.seValues.vlm_mtp_enabled });
                if (CORE.seValues.is_paroquant || CORE.seValues.vlm_mtp_enabled)
                    spBool.title = CORE.seValues.is_paroquant
                        ? (CORE.seValues.paroquant_reason || C.tf('uplift.se.paroquant', 'Paroquant checkpoint'))
                        : C.tf('uplift.se.vlm_sp_lock', 'VLM MTP cannot be combined with SpecPrefill.');
                const spDraft = seBind('select', 'specprefill_draft_model',
                    { label: C.tf('uplift.ui.draft_model', 'Drafter model'), options: [{ value: '', label: C.tf('uplift.se.pick_drafter', 'Select draft model…') }, ...pool], picker: true });
                const spKeep = seBind('select', 'specprefill_keep_pct', { label: C.tf('modal.model_settings.specprefill_keep_rate', 'Keep Rate'), options: [
                    { value: '0.1', label: C.tf('modal.model_settings.specprefill_keep_rate_10', '10% — Aggressive (~5-7x, some quality loss)') },
                    { value: '0.2', label: C.tf('modal.model_settings.specprefill_keep_rate_20', '20% — Balanced (~3x, recommended)') },
                    { value: '0.25', label: C.tf('modal.model_settings.specprefill_keep_rate_25', '25% — Conservative+ (~2.5x)') },
                    { value: '0.3', label: C.tf('modal.model_settings.specprefill_keep_rate_30', '30% — Conservative (~2.2x)') },
                    { value: '0.4', label: C.tf('modal.model_settings.specprefill_keep_rate_40', '40% — Mild (~1.8x)') },
                    { value: '0.5', label: C.tf('modal.model_settings.specprefill_keep_rate_50', '50% — Minimal (~1.5x)') }], picker: true });
                const spThr = seBind('number', 'specprefill_threshold',
                    { label: C.tf('modal.model_settings.specprefill_threshold', 'Threshold (tokens)'), min: 1024, max: 131072, step: 1024 });
                // SYNC-1 run 34 (upstream 69abd86f #5562): the native split
                // replaces our specprefill-profile patch — the whole family is
                // a model-specific profile field and every request carries its
                // own values (server _specprefill_kwargs), so nothing here is
                // locked to the base tab. On the BASE tab the master+drafter
                // ATTACH the draft: picking a first one saves live, changing
                // or clearing a loaded one carries the RELOAD badge (the
                // engine_pool signature holds the draft only on models that
                // reject SpecPrefill at load — ANE k2 / TP deployments).
                seFam(g, 'specprefill_enabled', spBool, [spDraft, spKeep, spThr]);
            }
    }

    // MT-1: explain the gate when an override flips an LLM to another family
    seTypeNote(container);
    // UX-2: grey out every gated family whose master switch is off
    seRefreshGates(container);
    seReapplyMarks();
    seRail(container);   // SPL-RAIL: rebuild section nav after the boxes
}

/* ANE prompt processing (classic modal renders a Qwen variant and, for
   ane_prefill_backend === 'k2', a K2 variant with different labels). */
function renderAne(container, g) {
    const k2 = (CORE.seFormModel && CORE.seFormModel.ane_prefill_backend) === 'k2';
    // SYNC-1 run 59 (upstream 8599069c #6414): refs for the causal-pipeline
    // force/lock sync below (null on k2, where the rows are not rendered).
    let seDualRow = null, seQGateRow = null, seGdnRow = null, seCpuRow = null;
    // UX-2: the whole ANE family is always rendered, greyed until its
    // master switch flips — no re-render, controls keep their places
    // SYNC-1 run 61 (upstream 1cccd00a #6434): classic merged the qwen and
    // k2 sections under one label ('ANE Acceleration') and moved it plus the
    // causal pair onto catalog keys; the rows ride classic's keys so every
    // locale translates through the mounted catalog.
    const aneMasterRow = seBind('bool', 'qwen35_ane_prefill_enabled', {
        label: C.tf('modal.model_settings.qwen_ane', 'ANE Acceleration'),
        hint: C.tf('modal.model_settings.qwen_ane_hint',
            'Use the Apple Neural Engine to process long prompts.') });
    g.append(aneMasterRow);
    const sbA = seGate(seGatedDiv('se-sub'), 'qwen35_ane_prefill_enabled');
    g.append(sbA);
    sbA.append(seBind('number', 'qwen35_ane_prefill_sequence_length',
        { label: C.tf('uplift.ui.prompt_block', 'Prompt block'), min: 1024, step: 64 }));
    if (!k2) sbA.append(seBind('number', 'qwen35_ane_prefill_tail_padding_min_tokens',
        { label: C.tf('uplift.ui.pad_tails_from', 'Pad tails from'), min: 0, step: 1 }));
    sbA.append(seBind('number', 'qwen35_ane_prefill_fraction',
        { label: C.tf('uplift.ui.mlp_on_ane', 'MLP on ANE'), min: 0, max: 1, step: 0.01 }));
    sbA.append(seBind('number', 'qwen35_ane_prefill_shared_fraction',
        { label: C.tf('uplift.ui.shared_mlp_on_ane', 'Shared MLP on ANE'), min: 0, max: 1, step: 0.01 }));
    if (!k2) {
        sbA.append(seBind('number', 'qwen35_ane_prefill_max_layers',
            { label: C.tf('uplift.ui.mlp_layer_limit', 'MLP layer limit'), min: 1, step: 1 }));
        seDualRow = seBind('bool', 'qwen35_ane_prefill_dual_ane',
            { label: C.tf('uplift.ui.use_both_anes', 'Use both ANEs'), hint: C.tf('uplift.se.dual_ane_hint', 'Pin one resident program to each physical ANE instance.') });
        sbA.append(seDualRow);
        // SYNC-1 run 59 (upstream 8599069c #6414): classic's causal 2-chunk
        // pipeline switch. Turning it on forces dual ANE + GDN on and CPU
        // sharing + fused MLP off (classic's click handler); turning it off
        // drops the attn pair. SYNC-1 run 61 (upstream 1cccd00a #6434):
        // classic moved both rows onto catalog keys - the labels ride them.
        sbA.append(seBind('bool', 'qwen35_ane_prefill_causal_pipeline', {
            label: C.tf('modal.model_settings.qwen_ane_pipeline',
                'Process two blocks together'),
            hint: C.tf('modal.model_settings.qwen_ane_pipeline_hint',
                'Uses both ANEs and GDN. CPU sharing and fused down projection are disabled.'),
            onChange: () => seAneCausalSync() }));
        const qgBox = seGate(seGatedDiv('se-sub'), 'qwen35_ane_prefill_causal_pipeline');
        seQGateRow = seBind('bool', 'qwen35_ane_prefill_attn_q_gate', {
            label: C.tf('modal.model_settings.qwen_ane_gate',
                'Run attention Q-gate on ANE'),
            hint: C.tf('modal.model_settings.qwen_ane_gate_hint',
                'Move the attention gate calculation to the ANE.') });
        qgBox.append(seQGateRow);
        sbA.append(qgBox);
    }
    seGdnRow = seBind('bool', 'qwen35_ane_prefill_gdn',
        { label: C.tf('uplift.ui.accelerate_gdn', 'Accelerate GDN'), hint: C.tf('uplift.se.gdn_hint', 'Also split eligible GDN input projections across the ANEs and GPU.') });
    sbA.append(seGdnRow);
    const gdnBox = seGate(seGatedDiv('se-sub'), 'qwen35_ane_prefill_gdn');
    gdnBox.append(
        seBind('number', 'qwen35_ane_prefill_gdn_fraction',
            { label: C.tf('uplift.ui.gdn_on_ane_fraction', 'GDN on ANE (fraction)'), min: 0, max: 1, step: 0.01 }),
        seBind('number', 'qwen35_ane_prefill_gdn_max_layers',
            { label: C.tf('uplift.ui.gdn_layer_limit', 'GDN layer limit'), min: 0, step: 1 }));
    sbA.append(gdnBox);
    seCpuRow = seBind('bool', 'qwen35_ane_prefill_cpu_enabled',
        { label: C.tf('modal.model_settings.qwen_ane_cpu', 'Share MLP work with CPU'),
          hint: C.tf('modal.model_settings.qwen_ane_cpu_hint',
              'Requires a separate Qwen q4 checkpoint clone with floating tensors converted to FP16. Retune the MLP ANE share when enabled.') });
    sbA.append(seCpuRow);
    const sbC = seGate(seGatedDiv('se-sub'), 'qwen35_ane_prefill_cpu_enabled');
    sbC.append(seBind('number', 'qwen35_ane_prefill_cpu_fraction',
        { label: C.tf('uplift.ui.mlp_on_cpu_fraction', 'MLP on CPU (fraction)'), min: 0, max: 1, step: 0.001 }));
    sbC.append(seBind('number', 'qwen35_ane_prefill_cpu_down_fraction',
        { label: C.tf('uplift.ui.down_projection_on_cpu_fraction_0_disabled', 'Down projection on CPU (fraction, 0 = disabled)'), min: 0, max: 1, step: 0.001 }));
    sbC.append(seBind('number', 'qwen35_ane_prefill_cpu_gdn_fraction',
        { label: C.tf('uplift.ui.gdn_on_cpu_fraction', 'GDN on CPU (fraction)'), min: 0, max: 1, step: 0.001 }));
    sbC.append(seBind('number', 'qwen35_ane_prefill_cpu_threads',
        { label: C.tf('uplift.ui.cpu_workers_0_automatic', 'CPU workers (0 = automatic)'), min: 0, step: 1 }));
    sbC.append(seBind('bool', 'qwen35_ane_prefill_cpu_shared_resource',
        { label: C.tf('uplift.ui.performance_aware_scheduling', 'Performance-aware scheduling'),
          hint: C.tf('modal.model_settings.qwen_ane_cpu_scheduler_hint', 'Uses Apple\'s shared-resource scheduler hint and falls back automatically when unsupported. Eight workers is the measured starting point.') }));
    sbA.append(sbC);
    // SYNC-1 run 59 (upstream 8599069c #6414): classic's causal-pipeline
    // force + lock. ON arms dual ANE and GDN, clears CPU sharing and the
    // fused MLP (fused_down has no uplift row; the key still rides the save
    // payload); OFF drops the attn pair. dual_ane and cpu_enabled then read
    // disabled + dimmed, exactly like classic's :disabled/opacity-40 rows.
    // SYNC-1 run 61 (upstream 1cccd00a #6434): classic added :disabled to
    // the GDN switch too - the lock list grows to match.
    function seAneCausalLock(on) {
        for (const row of [seDualRow, seCpuRow]) {
            if (!row) continue;
            const inp = row.querySelector('input');
            if (inp) inp.disabled = on;
            row.classList.toggle('se-off', on);
        }
        // classic's gdn row reads :disabled only, no dim (the fraction knobs
        // under it stay editable while causal forces GDN on)
        if (seGdnRow) {
            const gi = seGdnRow.querySelector('input');
            if (gi) gi.disabled = on;
        }
    }
    function seAneCausalSync() {
        const on = CORE.seValues.qwen35_ane_prefill_causal_pipeline === true;
        const setBool = (row, val) => {
            const inp = row && row.querySelector('input');
            if (!inp || inp.checked === val) return;
            inp.checked = val;
            inp.dispatchEvent(new Event('change'));  // normal write path (dirty + gates)
        };
        const setPlain = (key, val) => {
            // rowless key: buildPayload reads CORE.seValues, so the tab override
            // map plus the value write is the whole write path
            CORE.seValues[key] = val;
            const t = seTab();
            if (t && t.id !== 'base') {
                if (val === undefined) delete t.overrides[key];
                else t.overrides[key] = val;
            }
        };
        if (on) {
            setBool(seDualRow, true); setBool(seGdnRow, true);
            setBool(seCpuRow, false);
            setPlain('qwen35_ane_prefill_fused_down', false);
        } else {
            setBool(seQGateRow, false);
            setPlain('qwen35_ane_prefill_attn_mlp_fraction', null);
        }
        seAneCausalLock(on);
        seRefreshGates(document.getElementById('se-fields') || document);
        seAneCausalLock(on);   // re-assert AFTER the refresh (tqBits precedent)
    }
    // seRefreshGates from unrelated edits re-enables gated inputs; the band
    // listener re-pins the lock on every change inside the ANE family (the
    // same accepted approximation as the turboquant bits pin).
    sbA.addEventListener('change',
        () => seAneCausalLock(CORE.seValues.qwen35_ane_prefill_causal_pipeline === true));
    seAneCausalLock(CORE.seValues.qwen35_ane_prefill_causal_pipeline === true);
    // SYNC-1 run 61 (upstream 1cccd00a #6434): classic made the A8 INT8
    // prefill switch and the ANE master mutually exclusive in the UI. The
    // server has rejected the pair since #5155 (model_settings raises when
    // both are True) and clears a8 on load, so stored settings never carry
    // it; the lock stops the operator from queuing it. Classic's extra
    // master disable while a TUNE runs lives on the bench page here, so it
    // has no editor mirror. The build runs while the panel is still
    // DETACHED from the document, so the a8 row must come from the
    // container argument - a document.querySelector finds nothing here
    // (live-probe lesson, run 61).
    const a8Row = container.querySelector('[data-key="a8_prefill_enabled"]');
    function seAneA8Lock() {
        const mi = aneMasterRow.querySelector('input');
        if (mi) mi.disabled = CORE.seValues.a8_prefill_enabled === true;
        const ai = a8Row && a8Row.querySelector('input');
        if (ai) ai.disabled = CORE.seValues.qwen35_ane_prefill_enabled === true;
    }
    aneMasterRow.addEventListener('change', seAneA8Lock);
    if (a8Row) a8Row.addEventListener('change', seAneA8Lock);
    seAneA8Lock();
    refreshDivergence();   // the fields wipe removed the banner — re-attach
}

/* chat_template_kwargs editor: value kinds per classic modal */
/* R10-6: renderCtKwargs mutates entry objects; push the list back to the
   active tab's workVals so re-renders (conditional toggles, tab switches)
   show the edits instead of rebuilding from a stale clone. */
function seSyncKwEntries() {
    const t = seTab();
    if (!t) return;
    t.workVals = t.workVals || {};
    t.workVals.ctKwargEntries = CORE.seValues.ctKwargEntries;
    // entries are now the single source of truth for this tab
    delete t.workVals.chat_template_kwargs;
    delete t.workVals.forced_ct_kwargs;
}

function renderCtKwargs(container) {   // R10-5: container is the section body
    // BUG-1: the re-render callbacks below must target the EDITOR ROOT, not
    // this section body — renderEditorFields() wipes its container and
    // rebuilds every section inside it, so passing the body nested all
    // following sections inside the Chat Template Kwargs box.
    const editorRoot = container.closest('#se-fields') || container;
    const S = window.UpliftModelSpec;
    const hint = document.createElement('div');
    hint.className = 'se-hint';
    hint.textContent = C.tf('uplift.ui.parameters_passed_to_chat_template_force_api_req', 'Parameters passed to chat template. Force: API requests cannot override this value.');
    container.append(hint);
    const g = document.createElement('div');
    g.className = 'pair'; container.append(g);
    const entries = CORE.seValues.ctKwargEntries || [];
    entries.forEach((e, idx) => {
        // BUG-FORCE (user 2026-10-14): forced entries used to render as a
        // dead read-only row — no way to edit the value, un-force, or even
        // remove it. Every entry is now a regular editable row with a
        // 'force' checkbox; buildPayload already splits e.force into
        // forced_ct_kwargs.
        const row = document.createElement('div');
        row.className = 'se-row se-kwarg';
        // BUG-1: typed entries (reasoning_effort, enable_thinking) have no
        // editable key — an empty text box read as a broken field. Show the
        // key as a read-only label instead; only 'custom' gets an editable one.
        const typed = e.type !== 'custom';
        let key;
        if (typed) {
            key = document.createElement('span');
            key.className = 'se-kwarg-key';
            key.textContent = e.type;
        } else {
            key = document.createElement('input');
            key.type = 'text'; key.value = e.key || ''; key.placeholder = C.tf('uplift.se.kwarg_key', 'key');
            key.addEventListener('input', () => { e.key = key.value; seUpdateSaveBtn(); });
        }
        let val;
        if (e.type === 'enable_thinking') {
            val = document.createElement('select');
            ['true', 'false'].forEach(v => { const o = document.createElement('option'); o.value = v; val.append(o); });
            val.value = String(e.value);
            val.addEventListener('change', () => { e.value = val.value; seUpdateSaveBtn(); });
        } else if (e.type === 'reasoning_effort') {
            val = document.createElement('select');
            // R10-10: offer the model-reported effort options; fall back to
            // the standard preset list, current value always selectable
            const opts = ((CORE.seFormModel || {}).reasoning_effort_options || []).length
                ? [...CORE.seFormModel.reasoning_effort_options]
                : ['low', 'medium', 'high', 'xhigh', 'max'];
            if (!e.custom && !opts.includes(e.value)) opts.unshift(e.value);
            opts.concat(['__custom__']).forEach(v => {
                const o = document.createElement('option');
                o.value = v; o.textContent = v === '__custom__' ? C.tf('uplift.bench.ctx_custom', 'Custom…') : v; val.append(o); });
            val.value = e.custom ? '__custom__' : e.value;
            val.addEventListener('change', () => {
                if (val.value === '__custom__') { e.custom = true; } else { e.custom = false; e.value = val.value; }
                seSyncKwEntries();
                renderEditorFields(editorRoot);
            });
            if (e.custom) {
                const cv = document.createElement('input');
                cv.type = 'text'; cv.value = e.customValue || '';
                cv.addEventListener('input', () => { e.customValue = cv.value; seUpdateSaveBtn(); });
                row.append(key, val, cv);
            }
        } else {
            val = document.createElement('input');
            val.type = 'text'; val.placeholder = C.tf('uplift.se.kwarg_value', 'value');
            val.value = String(e.value == null ? '' : e.value);
            val.addEventListener('input', () => { e.value = val.value; seUpdateSaveBtn(); });
        }
        const rm = document.createElement('button');
        rm.className = 'se-btn'; rm.textContent = '×';
        rm.addEventListener('click', () => {
            CORE.seValues.ctKwargEntries.splice(idx, 1);
            renderEditorFields(editorRoot);
        });
        // BUG-FORCE: the force flag is now a first-class editable control.
        const fkLbl = document.createElement('label');
        fkLbl.className = 'se-kwforce';
        const fkBox = document.createElement('input');
        fkBox.type = 'checkbox'; fkBox.checked = !!e.force;
        fkBox.title = C.tf('uplift.ui.kwarg_force_hint',
            'API requests cannot override this value');
        fkBox.addEventListener('change', () => {
            e.force = fkBox.checked;
            seSyncKwEntries();
        });
        const fkTxt = document.createElement('span');
        fkTxt.textContent = C.tf('uplift.ui.kwarg_force', 'force');
        fkTxt.dataset.i18n = 'uplift.ui.kwarg_force'; fkTxt.dataset.en = 'force';
        fkLbl.append(fkBox, fkTxt);
        if (!row.children.length) row.append(key, val);
        row.append(fkLbl, rm);
        g.append(row);
    });
    if (!entries.length) {
        const empty = document.createElement('div');
        empty.className = 'se-hint'; empty.textContent = C.tf('modal.model_settings.no_kwargs', 'No kwargs configured');
        g.append(empty);
    }
    const add = document.createElement('button');
    add.className = 'se-btn'; add.textContent = C.tf('uplift.se.kwarg_add', '+ Add');
    // R10-10: classic's Add menu — offer typed defaults, not just a blank row
    const addMenu = document.createElement('span');
    addMenu.className = 'se-addmenu'; addMenu.hidden = true;
    const mkItem = (label, make, show) => {
        if (!show) return;
        const it = document.createElement('button');
        it.className = 'se-btn'; it.textContent = label;
        it.onclick = () => {
            CORE.seValues.ctKwargEntries.push(make());
            seSyncKwEntries();
            addMenu.hidden = true;
            renderEditorFields(editorRoot);
        };
        addMenu.append(it);
    };
    const m = CORE.seFormModel || {};
    mkItem(C.tf('uplift.se.enable_thinking', 'Enable Thinking'), () => ({ type: 'enable_thinking', value: 'true', force: false }),
        !S.isDiffusion(m) && !m.thinking_forced
        && !entries.some(e => e.type === 'enable_thinking'));
    mkItem(C.tf('uplift.se.reasoning_effort', 'Reasoning Effort'), () => ({ type: 'reasoning_effort',
        value: (m.reasoning_effort_default || 'low'), custom: false, customValue: '', force: false }),
        !S.isDiffusion(m)
        && !entries.some(e => e.type === 'reasoning_effort'
            || (e.type === 'custom' && (e.key || '').trim() === 'reasoning_effort')));
    mkItem(C.tf('uplift.se.kwarg_custom', 'Custom'), () => ({ type: 'custom', key: '', value: '', force: false }), true);
    add.addEventListener('click', () => { addMenu.hidden = !addMenu.hidden; });
    g.append(add, addMenu);
    seSyncKwEntries();   // R10-6: keep the edited list live on the tab
}
/* END_CT_KWARGS */

return {
    renderEditorFields, renderAne, seSyncKwEntries, renderCtKwargs,
};
});
