/* Uplift MODEL OPS pages (PH2-1 stage 9b extraction from uplift.js):
   oQ quantizer form (faithful port of the classic page — candidate filters
   mirror oqSensitivityModelCandidates/oqMtpAssistantCandidates, estimate
   mirrors oqRefreshEstimate incl. the client-side sensitivity memory) and
   the uploader (token -> validate-token shadow flow). Plain script; loads
   AFTER uplift_state.js + uplift_downloader.js, BEFORE uplift.js, which
   late-binds shared helpers via window.Uplift._modelsopsGlue (GW_LIVE is
   a mutable let -> getter). Task lists reach uplift_downloader.js via its
   export, not through uplift.js. Exports window.Uplift.modelsops
   {renderQuantizer, renderUploader}; applyTab consumes them. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const S = window.Uplift.state;
const $ = D.$;
const API = S.API;
const MO = { get tasks() { return window.Uplift.downloader.renderTasks; } };
const QG = {
    fetchJson: D.fetchJson,
    postJson: D.postJson,
    toast: D.toast,
    cell: D.cell,
    emptyMsg: D.emptyMsg,
    get GW_LIVE() { return window.Uplift._modelsopsGlue.GW_LIVE; },
};
/* ---- oQ quantizer: faithful port of the classic page's form.
   All option lists come from the server (/oq/models); the candidate
   filters mirror oqSensitivityModelCandidates / oqMtpAssistantCandidates
   in dashboard.js; estimate mirrors oqRefreshEstimate (300 ms debounce,
   preserve_mtp param) including the client-side sensitivity-model memory
   approximation (size x 1.5 + 5 GB). Labels from models.oq.* in i18n. -- */
const OQ_LEVELS = [2, 2.5, 2.7, 3, 3.5, 4, 5, 6, 8];
// DeepSeek V4.1 is a dedicated calibrated scheme: the SERVER rejects every
// other level (_validate_v41_oq_settings), plus non-bfloat16 dtype. The
// classic form mirrors that policy (oqAvailableLevels/oqApplyModelPolicy) —
// the uplift port must too, or users hit a server error that reads as a bug.
const V41_LEVELS = [2, 2.5, 2.7, 3, 4];
// The server accepts only oQ3, oQ3.5 and oQ4 for Mistral Large 5.
const MISTRAL_LARGE5_LEVELS = [3, 3.5, 4];
const oqLevelsFor = t => {
    if (t === 'deepseek_v41') return V41_LEVELS;
    if (t === 'mistral_large5') return MISTRAL_LARGE5_LEVELS;
    return OQ_LEVELS;
};
// SYNC-1 run 55 (upstream a86dcbe5 #6105): the preserve-table switch is no
// longer DeepSeek-only - Qwen4 checkpoints carry the n-gram PLE table.
// Mirror classic's oqSelectedModelHasNgramTable() set.
// SYNC-1 run 94 (upstream 6f9defff #7385): Agnes 3.1 Pro runs on the
// Qwen4-Exp path and carries a PLE table, so it joins the three types that
// show the keep-ngram-table row (mirror classic oqSelectedModelHasNgramTable).
// SYNC-1 run 96 (upstream c0376fef5 #7449/#7459): Agnes 3.1 Flash runs on
// the Qwen4-MoE path as agnes_moe and carries a PLE table, so it joins the
// set classic's oqSelectedModelHasNgramTable() grew by the same commit.
const NGRAM_TABLE_TYPES = new Set(['deepseek_v41', 'qwen4_exp', 'qwen4_moe',
    'agnes_pro', 'agnes_moe']);
// classic's models.oq.preserve_ngram_help, byte-equal (the row's EN hint,
// swapped for the PLE copy when a Qwen4 model is selected)
const ngramHint = () => C.tf('uplift.mo.keep_ngram_hint', 'Copy the Engram tables in their original FP8 storage instead of quantizing them to 4 bits. The output takes more disk space, but memory use stays the same with SSD N-gram Offload. Output name gets a -ngram suffix.');
function oqMtpFamily(t) {
    if (!t) return null;
    if (t.startsWith('qwen3_6')) return 'qwen3_6';
    if (t.startsWith('qwen3_5')) return 'qwen3_5';
    return null;
}
/* SYNC-1 run 27 (upstream a57ed31 #5317): oQh rotated codes. The server
   marks each candidate row with oqh_supported and an optional level cap
   (DeepSeek V4.1 takes oQh below oQ4 only). Mirror classic's
   oqSelectedModelSupportsOqh exactly. */
function oqhSupported(m, level) {
    if (!m || !m.oqh_supported) return false;
    return m.oqh_max_level == null || level < m.oqh_max_level;
}
function qzField(host, label, ctl, hint, area) {
    const row = document.createElement('label');
    row.className = 'field';
    if (area) row.style.gridArea = area;
    const t = document.createElement('span'); t.textContent = label;
    row.append(t);
    if (ctl) row.append(ctl);
    if (hint) {
        const h = document.createElement('small'); h.textContent = hint;
        row.append(h);
        row._hint = h; row._hintEn = hint;    // gated rows swap this text
    }
    host.append(row);
    return row;
}
/* Checkboxes ride the same 32px control band as selects/inputs so the
   label line, the control line and the hint line of every column land on
   the same y (the naked 18px box under a label was the 'unaligned lines'). */
function qzCheck(host, label, hint, area) {
    const row = qzField(host, label, null, hint, area);
    const wrap = document.createElement('span');
    wrap.className = 'chk32';
    const cb = document.createElement('input'); cb.type = 'checkbox';
    wrap.append(cb);
    row.insertBefore(wrap, row.querySelector('small'));
    row._cb = cb;
    return row;
}
/* Model selection must never reflow the form (user 2026-11-01):
   model-dependent rows keep their fixed grid slot and switch to a dimmed,
   disabled state with the REASON in the hint line — the seGate shape the
   model editor already established, not display:none. */
function qzGate(row, ok, reason) {
    row.classList.toggle('qz-off', !ok);
    for (const c of row.querySelectorAll('select,input,button')) c.disabled = !ok;
    const h = row._hint;
    if (h) {
        h.textContent = ok ? row._hintEn : reason;
        h.classList.toggle('warn-text', !ok);
    }
}
function qzSelect(placeholder) {
    const sel = document.createElement('select');
    const o = document.createElement('option');
    o.value = ''; o.textContent = placeholder;
    sel.append(o);
    return sel;
}

function renderQuantizer() {
    const host = $('qz-form');
    if (!host.dataset.built) {
        host.dataset.built = '1';
        host.innerHTML = '';
        const g = document.createElement('div');
        g.className = 'qz-form';
        host.append(g);

        const st = { all: [], models: [] };
        const selModel = qzSelect(C.tf('uplift.mo.pick_model', 'Select a model...'));
        qzField(g, C.tf('uplift.mo.source_model', 'Source Model'), selModel, C.tf('uplift.mo.full_precision', 'full precision only'), 'src');
        const rowSens = qzField(g, C.tf('uplift.mo.sens_model', 'Sensitivity Model'), null,
            C.tf('uplift.mo.sens_hint', 'Use a quantized version of the source model to analyze layer sensitivity with ~4x less memory.'), 'sens');
        const selSens = qzSelect(C.tf('uplift.mo.sens_none', 'None (use source model)'));
        rowSens.insertBefore(selSens, rowSens.querySelector('small'));
        const selLevel = qzSelect(null);
        selLevel.remove(0);
        for (const l of OQ_LEVELS) {
            const o = document.createElement('option');
            o.value = l; selLevel.append(o);
        }
        selLevel.value = '4';
        qzField(g, C.tf('uplift.mo.level', 'oQ Level'), selLevel, null, 'lvl');
        const start = document.createElement('button');
        start.className = 'se-btn'; start.textContent = C.tf('models.oq.start_button', 'Start');

        // Precision: one select for oQ / oQe / oQh, default oQe (classic
        // oqPrecision). The hint line carries the help of the current pick.
        // The imatrix block below is the only fold left on display:none: it
        // follows the user's own pick, so the form growing there reads as
        // feedback, not as the panel rearranging itself.
        const PREC_HELP = {
            oq: () => C.tf('models.oq.precision_oq_help', 'Standard MLX model.'),
            oqe: () => C.tf('models.oq.precision_oqe_help',
                'Standard MLX model, better rounding. Recommended.'),
            oqh: () => C.tf('models.oq.precision_oqh_help',
                'Most accurate at low bits. Runs only in oMLX.'),
        };
        const selPrec = document.createElement('select');
        for (const [v, label] of [['oq', 'oQ'],
                ['oqe', C.tf('models.oq.precision_oqe', 'oQe (enhanced)')],
                ['oqh', C.tf('models.oq.precision_oqh', 'oQh (high precision)')]]) {
            const o = document.createElement('option');
            o.value = v; o.textContent = label;
            selPrec.append(o);
        }
        selPrec.value = 'oqe';
        const rowPrec = qzField(g, C.tf('models.oq.precision', 'Precision'), selPrec,
            PREC_HELP.oqe(), 'enh');
        rowPrec.classList.add('qz-prec');
        const setPrecHint = () => {
            rowPrec._hintEn = PREC_HELP[selPrec.value]();
            rowPrec._hint.textContent = rowPrec._hintEn;
        };
        const rowEnhOnly = document.createElement('div');
        rowEnhOnly.className = 'qz-enh-only';
        // oQh only: share the trellis search with paired CUDA helpers
        // (classic oqSearchHelpers; the block stays hidden while the
        // endpoint lists none, which is every Mac without a paired helper)
        const rowHelpers = document.createElement('div');
        rowHelpers.className = 'qz-helpers'; rowHelpers.hidden = true;
        const helpersT = document.createElement('span');
        helpersT.textContent = C.tf('models.oq.search_helpers', 'Search on CUDA helpers');
        const helpersH = document.createElement('small');
        helpersH.textContent = C.tf('models.oq.search_helpers_help',
            'Shares the oQh trellis search with paired NVIDIA helpers. The result is the same; it only finishes sooner.');
        const helpersList = document.createElement('div');
        helpersList.className = 'qz-helpers-list';
        rowHelpers.append(helpersT, helpersH, helpersList);
        rowEnhOnly.append(rowHelpers);
        // oQh only: the classic time warning (models.oq.precision_oqh_time_warning)
        const rowOqhWarn = document.createElement('small');
        rowOqhWarn.className = 'warn-text'; rowOqhWarn.hidden = true;
        rowOqhWarn.textContent = C.tf('models.oq.precision_oqh_time_warning',
            'oQh can take hours to days, about 20 hours for Qwen3.8-Flash-Next on an M3 Ultra 512GB. CUDA helpers make it faster.');
        rowEnhOnly.append(rowOqhWarn);
        const helpers = { rows: [], picked: new Set() };
        const cbReuse = document.createElement('input'); cbReuse.type = 'checkbox'; cbReuse.checked = true;
        qzField(rowEnhOnly, C.tf('uplift.mo.im_reuse', 'Reuse imatrix cache'), cbReuse,
            C.tf('uplift.mo.im_reuse_hint', 'Use a compatible cached imatrix when available; otherwise collect a new one.'));
        const inpCache = document.createElement('input');
        inpCache.type = 'text'; inpCache.placeholder = C.tf('uplift.mo.im_auto', 'Automatic');
        qzField(rowEnhOnly, C.tf('uplift.mo.im_path', 'Imatrix cache path'), inpCache);
        const cbStrict = document.createElement('input'); cbStrict.type = 'checkbox';
        qzField(rowEnhOnly, C.tf('uplift.mo.im_strict', 'Strict imatrix coverage'), cbStrict,
            C.tf('models.oq.imatrix_strict_help', 'Fail when a quantized tensor has no matching imatrix entry instead of falling back to standard oQ.'));
        g.append(rowEnhOnly);

        // advanced block: framed panel with an inset header strip (the old
        // bare 1px box read as flat); fixed two-row area grid, gated rows
        // always hold their slot
        const adv = document.createElement('div');
        adv.className = 'qz-adv';
        adv.style.gridArea = 'adv';
        const advT = document.createElement('div');
        advT.className = 'qz-adv-title'; advT.textContent = C.tf('models.oq.advanced_settings', 'Advanced Settings');
        const advBody = document.createElement('div');
        advBody.className = 'qz-adv-body';
        adv.append(advT, advBody);
        const dtypes = document.createElement('div');
        dtypes.className = 'qz-toggle';
        const dtype = { v: 'bfloat16' };
        for (const d of ['bfloat16', 'float16']) {
            const b = document.createElement('button');
            b.type = 'button'; b.textContent = d;
            b.className = d === dtype.v ? 'on' : '';
            b.onclick = () => {
                dtype.v = d;
                for (const x of dtypes.children) x.classList.toggle('on', x.textContent === d);
                // run 39 (0de7c92f #5566): the dtype now prices the estimate
                refreshEst();
            };
            dtypes.append(b);
        }
        const rowDtype = qzField(advBody, C.tf('uplift.mo.dtype', 'Non-quant weight dtype'), dtypes,
            C.tf('models.oq.dtype_help', 'float16 gives ~20% faster prefill on M1/M2 Apple Silicon (native fp16). bfloat16 is safer on M3/M4 and for numerical stability. Output name appends \'-fp16\' when float16 is selected.'), 'dt');
        rowDtype.dataset.k = 'dtype';
        const rowMtp = qzCheck(advBody, C.tf('uplift.mo.keep_mtp', 'Preserve MTP weights'),
            C.tf('models.oq.preserve_mtp_help', 'Keep mtp.* tensors and config fields in the output model so the Lightning MTP toggle works after quantization. Output name gets a -mtp suffix.'), 'mtp');
        const cbMtp = rowMtp._cb;
        // Models with an n-gram/PLE table (classic oqSelectedModelHasNgramTable):
        // keep those tables at source precision (-ngram suffix)
        const rowNgram = qzCheck(advBody, C.tf('uplift.mo.keep_ngram', 'Keep original Engram tables'),
            ngramHint(), 'eng');
        const cbNgram = rowNgram._cb;
        rowNgram._hint.classList.add('h3');   // 3-line copy holds its slot
        const selCombine = qzSelect(C.tf('uplift.mo.none', 'None'));
        const rowCombine = qzField(advBody, C.tf('models.oq.combine_mtp_donor', 'Combine other model\'s MTP head'), selCombine,
            C.tf('models.oq.combine_mtp_donor_help', 'Graft the MTP head from a same-architecture donor checkpoint (e.g. the base model of a fine-tune) into the quantized output. Tokenizer and geometry must match exactly; the output name gets a -mtp suffix.'), 'comb');
        const rowText = qzCheck(advBody, C.tf('uplift.mo.text_only', 'Text Only'),
            C.tf('uplift.mo.text_only_hint', 'Excludes vision encoder weights. Output is a text-only model (~2-3% smaller).'), 'txt');
        const cbText = rowText._cb;
        const setTextHint = warn => {
            rowText._hint.textContent = warn
                ? C.tf('uplift.ui.selected_model_is_a_vlm_vision_tower_will_be_ski', 'Selected model is a VLM - vision tower will be skipped.')
                : rowText._hintEn;
            rowText._hint.classList.toggle('warn-text', !!warn);
        };
        g.append(adv);

        // estimate reads as an instrument well; Start shares the line
        const run = document.createElement('div');
        run.className = 'qz-run'; run.style.gridArea = 'run';
        const est = document.createElement('div');
        est.className = 'qz-est dim'; est.textContent = '\u2014';
        run.append(est, start);
        g.append(run);

        // classic oqLevelLabel: oQ4 / oQ4e / oQ4h
        const levelLabel = l => 'oQ' + l + ({ oq: '', oqe: 'e', oqh: 'h' }[selPrec.value] || '');
        const refreshLevelLabels = () => {
            for (const o of selLevel.options) o.textContent = levelLabel(o.value);
        };

        let estTimer = null;
        let estRev = 0;     // run 39: classic's _oqEstimateRevision guard
        function refreshEst() {
            clearTimeout(estTimer);
            const m = st.models.find(x => x.path === selModel.value);
            // classic nulls the estimate AND the error the moment any export
            // option moves (0de7c92f #5566): a number that still describes the
            // PREVIOUS selection is worse than a dash.
            est.textContent = '\u2014';
            const rev = ++estRev;
            if (!m) return;
            estTimer = setTimeout(() => {
                // SYNC-1 run 39 (upstream 0de7c92f #5566): the estimate endpoint
                // gained text_only, dtype and mtp_assistant_model_path and now
                // prices the export with them. Omitting them made this preview
                // quietly disagree with the Start payload the same form sends.
                const params = new URLSearchParams({
                    model_path: m.path, oq_level: selLevel.value,
                    text_only: cbText.checked ? 'true' : 'false',
                    dtype: dtype.v,
                    preserve_mtp: (m.has_mtp_heads && cbMtp.checked) ? 'true' : 'false',
                    preserve_ngram_table: NGRAM_TABLE_TYPES.has(m.model_type) && cbNgram.checked ? 'true' : 'false',
                    // selCombine only ever holds a candidate the current model
                    // accepts (updateConditional refills it and clears the pick),
                    // and 'None' is value '' - classic's .some() membership test
                    mtp_assistant_model_path: selCombine.value || '',
                });
                QG.fetchJson(`${API}/admin/api/oq/estimate?${params}`).then(e => {
                    if (rev !== estRev) return;   // a newer request already won
                    let mem = e.memory_streaming_formatted || '';
                    const sens = st.all.find(x => x.path === selSens.value);
                    if (sens) {   // client-side approximation, same as classic page
                        const bytes = Math.round(sens.size * 1.5) + 5 * 1024 ** 3;
                        mem = bytes > 1024 ** 3
                            ? (bytes / 1024 ** 3).toFixed(1) + ' GB'
                            : Math.round(bytes / 1024 ** 2) + ' MB';
                    }
                    est.textContent = C.tf('uplift.mo.estimate_line', 'est: {size} \u00b7 {bpw} bpw \u00b7 stream {mem}')
                        .replace('{size}', e.output_size_formatted || C.fmtBytes(e.output_size_bytes))
                        .replace('{bpw}', e.effective_bpw).replace('{mem}', mem);
                }).catch(err => {
                    if (rev !== estRev) return;
                    est.textContent = C.tf('uplift.mo.estimate_error', 'estimate: {msg}').replace('{msg}', D.errText(err));
                });
            }, 300);
        }

        function fill(sel, items, label) {
            const keep = sel.value;
            for (const o of [...sel.options].slice(1)) o.remove();
            for (const m of items) {
                const o = document.createElement('option');
                o.value = m.path; o.textContent = label(m);
                sel.append(o);
            }
            sel.value = [...sel.options].some(o => o.value === keep) ? keep : '';
        }

        function paintHelpers() {
            const show = selPrec.value === 'oqh' && helpers.rows.length > 0;
            rowHelpers.hidden = !show;
            helpersList.innerHTML = '';   // container clear; rows are rebuilt below
            for (const h of helpers.rows) {
                const lab = document.createElement('label');
                lab.className = 'qz-helper' + (h.available ? '' : ' qz-off');
                const cb = document.createElement('input');
                cb.type = 'checkbox'; cb.disabled = !h.available;
                cb.checked = helpers.picked.has(h.node_id);
                cb.onchange = () => {
                    if (cb.checked) helpers.picked.add(h.node_id);
                    else helpers.picked.delete(h.node_id);
                };
                const name = document.createElement('span');
                name.textContent = h.name + (h.gpus
                    ? ' \u00b7 ' + C.tf('models.oq.search_helpers_gpus', 'GPUs: {count}')
                        .replace('{count}', h.gpus)
                    : '');
                lab.append(cb, name);
                if (!h.available && h.reason) {
                    const why = document.createElement('small');
                    why.textContent = h.reason;
                    lab.append(why);
                }
                helpersList.append(lab);
            }
        }
        // classic oqLoadSearchHelpers: refresh the list and drop picks that
        // are gone or no longer available
        function loadHelpers() {
            return QG.fetchJson(`${API}/admin/api/oq/search-helpers`).then(d => {
                helpers.rows = (d && d.helpers) || [];
                for (const id of [...helpers.picked])
                    if (!helpers.rows.some(h => h.node_id === id && h.available))
                        helpers.picked.delete(id);
                paintHelpers();
            }).catch(() => { /* older server without the route: no helpers */ });
        }
        function gatePrecision(m) {
            // classic leaves the oQh option out when the model or level cannot
            // take it and snaps an oQh pick back to oQe; uplift keeps the
            // option in place, disabled, and says why in its label
            const ok = oqhSupported(m, parseFloat(selLevel.value));
            const opt = [...selPrec.options].find(o => o.value === 'oqh');
            opt.disabled = !ok;
            const base = C.tf('models.oq.precision_oqh', 'oQh (high precision)');
            opt.textContent = ok || !m ? base : base + ' - ' + (m.oqh_supported
                ? C.tf('uplift.mo.oqh_level', 'needs a level below oQ{n}', { n: m.oqh_max_level })
                : C.tf('uplift.mo.oqh_no_model', 'not for this model'));
            if (!ok && selPrec.value === 'oqh') {
                selPrec.value = 'oqe';
                onPrecision();
            }
        }

        function updateConditional() {
            const m = st.models.find(x => x.path === selModel.value);
            // sensitivity candidates: quantized, same model_type, not the source
            const sens = m ? st.all.filter(x => x.path !== m.path && x.is_quantized &&
                x.model_type === m.model_type) : [];
            fill(selSens, sens, x => `${x.name} (${x.size_formatted})`);
            qzGate(rowSens, sens.length > 0, m
                ? C.tf('uplift.mo.no_quant_build', 'No quantized build of this model to reuse.')
                : C.tf('uplift.mo.pick_source', 'Select a source model first.'));
            if (!sens.length) selSens.value = '';
            // preserve MTP availability (reason takes the hint line,
            // replacing the old free-floating mtp-na warning). SYNC-1 run 45
            // (upstream a94e4533 #5712): an Inkling 2 checkpoint with a
            // bundled DSpark drafter has no classic MTP heads and the
            // drafter is preserved automatically. Classic hides the row and
            // shows the note; the uplift gate carries the note as its
            // reason and un-checks the switch (payload already sends
            // preserve_mtp=false because has_mtp_heads is false there).
            const hasMtp = !!(m && m.has_mtp_heads);
            const hasDspark = !!(m && m.has_bundled_dspark);
            // SYNC-1 run 55 (upstream d9ee525c #6211): classic now DEFAULTS
            // the preserve-MTP switch to the model's own MTP heads whenever
            // the selection changes (oqApplyMtpDefault, source-path guarded
            // so a manual pick survives later refreshes).
            if (st.mtpDefaultSource !== selModel.value) {
                st.mtpDefaultSource = selModel.value;
                cbMtp.checked = hasMtp;
            }
            qzGate(rowMtp, hasMtp && !hasDspark, !m
                ? C.tf('uplift.mo.pick_source', 'Select a source model first.')
                : (hasDspark
                    ? C.tf('models.oq.bundled_dspark', 'Bundled DSpark drafter')
                      + ' · '
                      + C.tf('models.oq.bundled_dspark_help',
                          'Automatically preserved during quantization.')
                    : C.tf('uplift.mo.no_mtp', 'Source model has no MTP heads.')));
            if (!hasMtp || hasDspark) cbMtp.checked = false;
            // Engram/PLE-tables switch: the three types that carry such a
            // table (mirror classic x-show oqSelectedModelHasNgramTable).
            // SYNC-1 run 55 (upstream a86dcbe5 #6105): non-DeepSeek models
            // ride the Qwen4 PLE copy of the row - classic swaps the label
            // and the help text, uplift swaps them in the same slot.
            const isNgram = !!(m && NGRAM_TABLE_TYPES.has(m.model_type));
            const isV41 = !!(m && m.model_type === 'deepseek_v41');
            rowNgram.querySelector('span').textContent = isNgram && !isV41
                ? C.tf('models.oq.preserve_ngram_qwen4', 'Keep original PLE table')
                : C.tf('uplift.mo.keep_ngram', 'Keep original Engram tables');
            rowNgram._hintEn = isNgram && !isV41
                ? C.tf('models.oq.preserve_ngram_qwen4_help', 'Copy the n-gram PLE table at its original precision instead of quantizing it. The output takes more disk space, but memory use stays the same with SSD N-gram Offload. Output name gets a -ngram suffix.')
                : ngramHint();
            qzGate(rowNgram, isNgram, m
                ? C.tf('uplift.mo.no_ngram', 'This model has no n-gram table to preserve.')
                : C.tf('uplift.mo.pick_source', 'Select a source model first.'));
            if (!isNgram) cbNgram.checked = false;
            // MTP donor / gemma4 assistant candidates (mirror the classic filter)
            let comb = [];
            if (m && m.model_type === 'gemma4') {
                comb = st.all.filter(x => x.model_type === 'gemma4_assistant');
                rowCombine.querySelector('span').textContent = C.tf('models.oq.combine_assistant', 'Combine assistant model as MTP head');
                rowCombine._hintEn =
                    C.tf('models.oq.combine_assistant_help', 'Merge a separate gemma4_assistant checkpoint into the output as a Lightning MTP head. The output name gets a -mtp suffix and the Lightning MTP toggle works on the result.');
            } else if (m && oqMtpFamily(m.model_type) && !(hasMtp && cbMtp.checked)) {
                comb = st.all.filter(x => x.path !== m.path && x.has_mtp_heads &&
                    oqMtpFamily(x.model_type) === oqMtpFamily(m.model_type) &&
                    (!x.hidden_size || !m.hidden_size || x.hidden_size === m.hidden_size));
                rowCombine.querySelector('span').textContent = C.tf('models.oq.combine_mtp_donor', 'Combine other model\'s MTP head');
                rowCombine._hintEn =
                    C.tf('models.oq.combine_mtp_donor_help', 'Graft the MTP head from a same-architecture donor checkpoint (e.g. the base model of a fine-tune) into the quantized output. Tokenizer and geometry must match exactly; the output name gets a -mtp suffix.');
            }
            fill(selCombine, comb, x => `${x.name} (${x.size_formatted})`);
            qzGate(rowCombine, comb.length > 0, m
                ? C.tf('uplift.mo.no_donor', 'No matching donor checkpoints found for this model.')
                : C.tf('uplift.mo.pick_source', 'Select a source model first.'));
            if (!comb.length) selCombine.value = '';
            // V4.1 policy (mirror classic oqApplyModelPolicy +
            // oqAvailableLevels): level list per model type, forced
            // bfloat16 output, text-only off, no sensitivity model at oQ4
            const levels = oqLevelsFor(m && m.model_type);
            if ([...selLevel.options].map(o => o.value).join(',') !==
                    levels.map(String).join(',')) {
                const keep = selLevel.value;
                for (const o of [...selLevel.options]) o.remove();
                for (const l of levels) {
                    const o = document.createElement('option');
                    o.value = l; selLevel.append(o);
                }
                // never assign a value matching no option (browser blanks
                // the select); classic snaps an unsupported pick to oQ4
                selLevel.value = levels.map(String).includes(keep) ? keep : '4';
                refreshLevelLabels();
            }
            if (m && m.model_type === 'deepseek_v41') {
                dtype.v = 'bfloat16';
                for (const x of dtypes.children)
                    x.classList.toggle('on', x.textContent === 'bfloat16');
                cbText.checked = false;
                if (selLevel.value === '4') selSens.value = '';
            }
            // oQh availability depends on the model AND the (possibly just
            // rebuilt) level pick, so gate AFTER the level list above
            gatePrecision(m);
            // VLM text-only warning: hint swap in the reserved line, never
            // an inserted node (insertion is what moved everything below)
            setTextHint(!!(m && m.is_vlm && cbText.checked));
            refreshEst();
        }

        QG.fetchJson(`${API}/admin/api/oq/models`).then(d => {
            st.all = d.all_models || d.models || [];
            st.models = st.all.filter(m => !m.is_quantized);
            fill(selModel, st.models,
                m => `${m.source_repo_id || m.name} (${m.size_formatted})`);
            $('qz-sub').textContent = C.tf('uplift.mo.quantizable_count', '{count} quantizable models').replace('{count}', st.models.length);
            refreshLevelLabels();
            updateConditional();
        }).catch(e => QG.emptyMsg(host, D.errText(e)));

        selModel.onchange = updateConditional;
        selSens.onchange = refreshEst;
        // run 39 (0de7c92f #5566): the MTP donor/assistant now prices the
        // estimate too (mtp_assistant_model_path), so a pick must refresh it
        selCombine.onchange = refreshEst;
        selLevel.onchange = () => {
            // classic re-arms its policy effect on every level change:
            // oQ4 has no use for a sensitivity model on V4.1
            const m = st.models.find(x => x.path === selModel.value);
            if (m && m.model_type === 'deepseek_v41' && selLevel.value === '4')
                selSens.value = '';
            gatePrecision(m);   // oqh_max_level makes availability level-dependent
            refreshLevelLabels();
            refreshEst();
        };
        cbMtp.onchange = () => { updateConditional(); };
        cbNgram.onchange = refreshEst;   // classic arms oqRefreshEstimate on this toggle
        cbText.onchange = updateConditional;
        function onPrecision() {
            rowEnhOnly.hidden = selPrec.value === 'oq';
            rowOqhWarn.hidden = selPrec.value !== 'oqh';
            setPrecHint();
            refreshLevelLabels();     // oQ4 / oQ4e / oQ4h, like the classic page
            paintHelpers();
            if (selPrec.value === 'oqh') loadHelpers();
            refreshEst();
        }
        selPrec.onchange = onPrecision;
        // classic polls the helper list every 15 s while the quantizer is on
        // screen with oQh picked (a helper can pair or drop at any time)
        setInterval(() => {
            if (!document.hidden && host.offsetParent && selPrec.value === 'oqh'
                    && !start.disabled) loadHelpers();
        }, 15000);

        start.onclick = () => {
            const m = st.models.find(x => x.path === selModel.value);
            if (!m) { QG.toast(C.t('uplift.toast.select_a_model')); return; }
            const donor = st.all.find(x => x.path === selCombine.value);
            start.disabled = true;
            const payload = {
                model_path: m.path,
                oq_level: parseFloat(selLevel.value),
                group_size: 64,
                sensitivity_model_path: selSens.value || '',
                text_only: cbText.checked,
                dtype: dtype.v,
                preserve_mtp: m.has_mtp_heads ? cbMtp.checked : false,
                preserve_ngram_table: NGRAM_TABLE_TYPES.has(m.model_type) && cbNgram.checked,
                mtp_assistant_model_path: donor ? donor.path : '',
            };
            // classic startOQQuantization payload shape
            const prec = selPrec.value;
            if (prec !== 'oq') {
                payload.enhanced = true;
                // the gate snaps oQh back to oQe when it closes; re-check
                // anyway so a stale pick can never send hadamard naked
                payload.hadamard = prec === 'oqh' &&
                    oqhSupported(m, parseFloat(selLevel.value));
                payload.imatrix_reuse_cache = cbReuse.checked;
                payload.imatrix_cache_path = inpCache.value.trim();
                payload.imatrix_strict = cbStrict.checked;
            }
            if (payload.hadamard) payload.search_helpers = [...helpers.picked];
            QG.postJson(`${API}/admin/api/oq/start`, payload).then(() => {
                QG.toast(C.tf('uplift.mo.quantize_queued', 'quantization queued: ') + m.name
                    + (QG.GW_LIVE ? '' : ' ' + C.tf('uplift.mode.shadow', '(shadow)')));
                MO.tasks('qz-tasks', 'oq');
            }).catch(e => QG.toast(C.tf('uplift.mo.quantize_fail', 'quantize: ') + D.errText(e)))
              .finally(() => { start.disabled = false; });
        };
    }
    MO.tasks('qz-tasks', 'oq');
}


/* ---- oQ uploader: port of the classic page. The Hugging Face token is
   stored once in Server Settings (upstream #5974): the tab validates the
   STORED token on open (empty body), shows who it authenticates as, and
   links to Server Settings when there is none. The model list comes from
   upload/oq-models; upload opens the same modal fields as the classic page
   (repo name prefilled namespace/name, README source, re-download notice,
   private). -- */
function renderUploader() {
    const host = $('up-form');
    // a revisit re-validates: the token may have been set in Settings since
    if (host.dataset.built) { host._revalidate && host._revalidate(); MO.tasks('up-tasks', 'upload'); return; }
    host.dataset.built = '1';
    host.innerHTML = '';
    const st = { validated: false, ns: '', models: [] };
    const g = document.createElement('div');
    g.className = 'qz-form up-form';
    host.append(g);
    const tokWrap = document.createElement('div');
    tokWrap.className = 'qz-inline';
    const who = document.createElement('span');
    who.className = 'up-who';
    who.textContent = C.tf('uplift.ui.validating', 'Validating…');
    // classic models.uploader.open_settings: the only way to set the token
    const toSettings = document.createElement('button');
    toSettings.type = 'button'; toSettings.className = 'se-btn'; toSettings.hidden = true;
    toSettings.textContent = C.tf('models.uploader.open_settings',
        'Open Settings to set a Hugging Face token');
    toSettings.onclick = () => { location.hash = 'settings/global'; };
    tokWrap.append(who, toSettings);
    const rowTok = qzField(g, C.tf('settings.model.hf_token', 'Hugging Face token'), tokWrap,
        null, 'tok');
    const list = document.createElement('div');
    list.className = 'admin-table qz-list';
    const listT = document.createElement('div');
    listT.className = 'se-hint'; listT.textContent = C.tf('uplift.mo.oq_models', 'oQ models');
    host.append(listT, list);
    const tasksT = document.createElement('h3');
    tasksT.textContent = C.tf('uplift.ui.upload_queue', 'Upload Queue'); tasksT.style.margin = '16px 0 6px';

    function loadModels() {
        QG.fetchJson(`${API}/admin/api/upload/oq-models`).then(d => {
            st.models = d.oq_models || [];
            $('up-sub').textContent = C.tf('uplift.mo.oq_count', '{count} oQ models').replace('{count}', st.models.length);
            list.innerHTML = '';
            if (!st.models.length) { D.emptyMsg(list, C.t('uplift.mo.none_found')); return; }
            for (const m of st.models) {
                const row = document.createElement('div'); row.className = 'urow usage';
                const name = QG.cell(m.name); name.className = 'uname';
                row.append(name, QG.cell(m.size_formatted || C.fmtBytes(m.size || 0)));
                const act = document.createElement('span'); act.className = 'rowacts';
                const b = document.createElement('button');
                b.className = 'se-btn act'; b.textContent = C.tf('models.uploader.upload_button', 'Upload');
                b.disabled = !st.validated;
                b.onclick = () => uploadModal(m);
                act.append(b); row.append(act);
                list.append(row);
            }
        }).catch(e => QG.emptyMsg(list, D.errText(e)));
    }

    // classic validateUploadToken: validate the stored token, empty body
    function validateStored() {
        who.textContent = C.tf('uplift.ui.validating', 'Validating…');
        who.classList.remove('warn-text');
        toSettings.hidden = true;
        QG.postJson(`${API}/admin/api/upload/validate-token`, {})
            .then(d => {
                st.validated = true; st.ns = d.username || 'you';
                who.textContent = C.tf('models.uploader.validated', 'Authenticated as {username}')
                    .replace('{username}', st.ns);
                loadModels();
            })
            .catch(e => {
                st.validated = false;
                who.textContent = D.errText(e);
                who.classList.add('warn-text');
                toSettings.hidden = false;
                loadModels();     // list stays visible, upload buttons stay off
            });
    }
    host._revalidate = validateStored;
    validateStored();

    function uploadModal(m) {
        const overlay = document.createElement('div');
        overlay.className = 'modal-overlay';
        const box = document.createElement('div');
        box.className = 'modal nasa';
        const h = document.createElement('h3'); h.textContent = C.tf('models.uploader.modal_title', 'Upload to HuggingFace');
        const repo = document.createElement('input');
        repo.type = 'text'; repo.value = st.ns + '/' + m.name;
        const readme = qzSelect(C.tf('uplift.mo.readme_auto', 'Auto-generate basic README'));
        const rdSel = document.createElement('div');
        rdSel.append(readme);   // only auto-README is meaningful in the sandbox
        const cbRe = document.createElement('input'); cbRe.type = 'checkbox';
        const cbPr = document.createElement('input'); cbPr.type = 'checkbox';
        const bCancel = document.createElement('button'); bCancel.textContent = C.tf('uplift.layout.cancel', 'Cancel');
        const bGo = document.createElement('button'); bGo.className = 'danger'; bGo.textContent = C.tf('models.uploader.modal_confirm', 'Upload');
        bCancel.onclick = () => overlay.remove();
        bGo.onclick = () => {
            if (!repo.value.trim()) { QG.toast(C.t('uplift.toast.repo_name_required')); return; }
            bGo.disabled = true;
            QG.postJson(`${API}/admin/api/upload/start`, {
                // no token in the body: the server uses the stored one
                model_path: m.path, repo_id: repo.value.trim(),
                readme_source_path: '', auto_readme: true,
                redownload_notice: cbRe.checked, private: cbPr.checked,
            }).then(() => {
                QG.toast(C.tf('uplift.mo.upload_queued', 'upload queued: ') + repo.value.trim()
                    + (QG.GW_LIVE ? '' : ' ' + C.tf('uplift.mode.shadow', '(shadow)')));
                overlay.remove();
                MO.tasks('up-tasks', 'upload');
            }).catch(e => QG.toast(C.tf('uplift.mo.upload_fail', 'upload: ') + D.errText(e)))
              .finally(() => { bGo.disabled = false; });
        };
        const bar = document.createElement('div');
        bar.className = 'row buttons';
        bar.append(document.createElement('span'), bCancel, bGo);
        qzField(box, C.tf('uplift.mo.repo_name', 'Repository Name'), repo);
        qzField(box, C.tf('uplift.mo.readme_source', 'README Source'), rdSel);
        qzField(box, C.tf('uplift.mo.redl', 'Show re-download notice'), cbRe,
            C.tf('uplift.mo.redl_hint', 'Add a notice at the top of README asking previous users to re-download'));
        qzField(box, C.tf('uplift.mo.private', 'Private Repository'), cbPr);
        box.append(h, bar);
        overlay.append(box);
        overlay.onclick = e => { if (e.target === overlay) overlay.remove(); };
        // Escape is handled by the global modal handler (uplift_state.js) —
        // this dialog used to have no Escape path at all (takes no focus)
        document.body.append(overlay);
    }

    MO.tasks('up-tasks', 'upload');
}

window.Uplift = window.Uplift || {};
window.Uplift.modelsops = { renderQuantizer, renderUploader };
})();
