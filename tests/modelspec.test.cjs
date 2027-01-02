/* Node unit tests for the settings-parity spec: node --test tests/modelspec.test.cjs
   These mirror the invariants of omlx/model_settings.py, omlx/model_profiles.py
   and the classic dashboard.js save path. When upstream schema changes, keep
   this file and scripts/omlx_settings_store.py in sync. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const S = require('../omlx_uplift/static/modelspec.js');

const base = (over = {}) => Object.assign({
    id: 'm1', model_type: 'llm', config_model_type: 'qwen3_5',
}, over);

/* SYNC-1 (upstream 7a4ea39): exactly the 8 fields deleted from
   ModelSettingsRequest (omlx/admin/routes.py, class has extra='forbid').
   None of them may reach the PUT body, the form state or the signature. */
const DEAD_DFLASH_KEYS = [
    'dflash_draft_quant_activation_bits', 'dflash_draft_sink_size',
    'dflash_in_memory_cache', 'dflash_in_memory_cache_max_entries',
    'dflash_in_memory_cache_max_bytes', 'dflash_max_ctx',
    'dflash_ssd_cache', 'dflash_ssd_cache_max_bytes',
];

/* ---- buildState ---- */
test('buildState: sane defaults for a plain LLM', () => {
    const st = S.buildState(base(), {});
    assert.strictEqual(st.model_alias, '');
    // SYNC-1 run 76 (upstream aa74b3ff #6796): alias list defaults empty
    assert.deepStrictEqual(st.additional_aliases, []);
    assert.strictEqual(st.temperature, null);
    assert.strictEqual(st.moe_expert_offload_enabled, false);
    assert.deepStrictEqual(st.ctKwargEntries, []);
    assert.strictEqual(st.is_diffusion_model, false);
});
test('buildState: diffusion model is detected from config_model_type', () => {
    const st = S.buildState(base({ config_model_type: 'diffusion-gemma' }), {});
    assert.strictEqual(st.is_diffusion_model, true);
});
test('buildState: forced PLE offload reads as on+locked', () => {
    const st = S.buildState(base({ qwen4_ple_ssd_offload_forced: true }), {});
    assert.strictEqual(st.qwen4_ple_ssd_offload, true);
    assert.strictEqual(st.qwen4_ple_ssd_offload_forced, true);
});
test('buildState: ct kwargs split into typed entries; presets vs custom', () => {
    const st = S.buildState(base(), {
        chat_template_kwargs: { enable_thinking: true, reasoning_effort: 'high',
                                reasoning_split: true, custom_num: 5 },
        forced_ct_kwargs: ['enable_thinking'],
    });
    const by = {};
    for (const e of st.ctKwargEntries) by[e.type === 'custom' ? e.key : e.type] = e;
    assert.strictEqual(by.enable_thinking.value, 'true');
    assert.strictEqual(by.enable_thinking.force, true);
    assert.strictEqual(by.reasoning_effort.value, 'high');
    assert.strictEqual(by.reasoning_effort.custom, false);
    assert.strictEqual(by.custom_num.type, 'custom');
    assert.strictEqual(by.reasoning_split.value, 'true');
});
test('buildState: diffusion hides unsupported ct kwargs', () => {
    const st = S.buildState(base({ config_model_type: 'diffusion_gemma' }),
        { chat_template_kwargs: { enable_thinking: true, my_key: 1 } });
    assert.strictEqual(st.ctKwargEntries.length, 1);
    assert.strictEqual(st.ctKwargEntries[0].key, 'my_key');
});
test('buildState: MoE offload stays off when hardware unsupported', () => {
    const st = S.buildState(base({ moe_expert_offload_supported: false }),
        { moe_expert_offload_enabled: true });
    assert.strictEqual(st.moe_expert_offload_enabled, false);
});

/* ---- validate (server __post_init__ mirrors) ---- */
const ok = st => S.validate(st);
test('validate: sampling range checks (sweep 1.3a)', () => {
    const st = S.buildState(base(), {});
    assert.deepStrictEqual(ok(st), []);              // nulls inherit, no errors
    st.temperature = 99;
    assert.match(ok(st).join('|'), /Temperature must be between 0 and 2/);
    st.temperature = 1.5; st.top_p = 1.4; st.presence_penalty = -3;
    st.top_k = 2.5;
    const errs = ok(st).join('|');
    assert.match(errs, /Top P/); assert.match(errs, /Presence Penalty/);
    assert.match(errs, /Top K/);
});
test('validate: mtp + dflash conflict', () => {
    const st = S.buildState(base(), { mtp_enabled: true, dflash_enabled: true });
    assert.match(ok(st).join('|'), /Lightning MTP and DFlash/);
});
test('validate: oq A8 vs ANE conflict + min tokens', () => {
    // SYNC-1 fire 18: the check runs only where the row shows (classic
    // validateA8PrefillSettings gates on showsA8Prefill), so the model carries
    // the server's INT8 verdict.
    const m8 = base({ a8_prefill_supported: true });
    const st = S.buildState(m8, { a8_prefill_enabled: true,
        qwen35_ane_prefill_enabled: true, a8_prefill_min_tokens: 0 });
    const errs = S.validate(st, m8);
    assert.strictEqual(errs.length, 2);
});
test('validate: ANE prompt block multiple of 64', () => {
    const st = S.buildState(base(), { qwen35_ane_prefill_enabled: true,
        qwen35_ane_prefill_sequence_length: 1088 });   // 1088 % 64 === 0 but server wants >=1024 AND %64 — classic wants a multiple of 64, so test the real violation: 1056
    assert.deepStrictEqual(ok(st), []);   // 1088 = 17*64, valid
    st.qwen35_ane_prefill_sequence_length = 1056;   // 16.5*64 -> invalid
    assert.match(ok(st).join('|'), /multiple of 64/);
});
test('validate: MoE fraction bounds (UP-18: classic 5..95 percent band)', () => {
    const st = S.buildState(base({ moe_expert_offload_supported: true }),
        { moe_expert_offload_enabled: true, moe_expert_offload_resident_fraction: 1.5 });
    assert.match(ok(st).join('|'), /resident experts must be between 5% and 95%/);
});
test('validate: specprefill keep range', () => {
    const st = S.buildState(base(), { specprefill_enabled: true, specprefill_keep_pct: '0.9' });
    assert.match(ok(st).join('|'), /between 0.1 and 0.5/);
});
// SYNC-1 (upstream d59d797 #4855 + 95e0fd6 #4819): GPU power cap + fp16 recast
test('state: enableGpuPowerLimit mirrors classic helper semantics (stored cap > 0)', () => {
    const st = S.buildState(base({ gpu_power_limit_supported: true }), { gpu_power_limit_w: 10 });
    assert.strictEqual(st.enableGpuPowerLimit, true);
    assert.strictEqual(S.buildState(base(), {}).gpu_power_limit_supported, false);
    const off = S.buildState(base({ activation_fp16_supported: true }), {});
    assert.strictEqual(off.activation_fp16_enabled, false);
    assert.strictEqual(off.activation_fp16_supported, true);
});
test('payload: gpu_power_limit_w carries 0 when off, watts when on; fp16 always', () => {
    const p = S.buildPayload(S.buildState(base(), {}), base());
    assert.strictEqual(p.gpu_power_limit_w, 0);
    assert.strictEqual(p.activation_fp16_enabled, false);
    const on = S.buildPayload(S.buildState(base({ gpu_power_limit_supported: true }),
        { gpu_power_limit_w: 25 }), base());
    assert.strictEqual(on.gpu_power_limit_w, 25);
    assert.strictEqual(on.activation_fp16_enabled, false);
    const fp = S.buildPayload(S.buildState(base({ activation_fp16_supported: true }),
        { activation_fp16_enabled: true }), base({ activation_fp16_supported: true }));
    assert.strictEqual(fp.activation_fp16_enabled, true);
});
test('payload: non-llm type flip strips the Advanced-column keys (SYNC-1)', () => {
    const emb = base({ model_type: 'embedding', config_model_type: 'embedding' });
    const p = S.buildPayload(S.buildState(emb, { gpu_power_limit_w: 30,
        activation_fp16_enabled: true }), emb);
    assert.ok(!('gpu_power_limit_w' in p), 'gpu key survived non-llm strip');
    assert.ok(!('activation_fp16_enabled' in p), 'fp16 key survived non-llm strip');
});
test('validate: offload x recast pair 400s server-side, watts ladder 2..1000', () => {
    const pair = S.buildState(base({ moe_expert_offload_supported: true,
        activation_fp16_supported: true }),
        { moe_expert_offload_enabled: true, activation_fp16_enabled: true });
    assert.match(ok(pair).join('|'), /float16 activation recast/);
    const bad = S.buildState(base({ gpu_power_limit_supported: true }),
        { enableGpuPowerLimit: true, gpu_power_limit_w: 1 });
    assert.match(ok(bad).join('|'), /whole number from 2 to 1000 W/);
    assert.deepStrictEqual(ok(S.buildState(base({ gpu_power_limit_supported: true }),
        { enableGpuPowerLimit: true, gpu_power_limit_w: 10 })), []);
});
test('validate: clean state passes', () => {
    assert.deepStrictEqual(ok(S.buildState(base(), {})), []);
});

/* SYNC-1 run 66 (upstream a41aff67 #6581): Mistral 5 vision-encoder skip -
   stored bool + DTO supported flag in state, conditional send in payload. */
test('buildState: skip_vision_encoder reads stored bool + DTO supported flag', () => {
    const st = S.buildState(base({ skip_vision_encoder_supported: true }),
        { skip_vision_encoder: true });
    assert.strictEqual(st.skip_vision_encoder, true);
    assert.strictEqual(st.skip_vision_encoder_supported, true);
    const off = S.buildState(base(), {});
    assert.strictEqual(off.skip_vision_encoder, false);
    assert.strictEqual(off.skip_vision_encoder_supported, false);
});

test('buildPayload: skip_vision_encoder sent only where an encoder exists', () => {
    // SYNC-1 run 66 (a41aff67 #6581): the DTO flag used to be the gate.
    const sup = base({ skip_vision_encoder_supported: true,
        vision_encoder_bytes: 1024 });
    const on = S.buildPayload(S.buildState(sup, { skip_vision_encoder: true }), sup);
    assert.strictEqual(on.skip_vision_encoder, true);
    const plain = S.buildPayload(S.buildState(base(), {}), base());
    assert.ok(!('skip_vision_encoder' in plain));
    // SYNC-1 run 96 (upstream a158d346c #7457): the gate is now the encoder
    // size, so a model WITHOUT the supported flag but WITH bytes sends it,
    // and a model with the flag but no bytes does not.
    const splash = base({ config_model_type: 'splash',
        vision_encoder_bytes: 2048 });
    const sp = S.buildPayload(S.buildState(splash, {}), splash);
    assert.strictEqual(sp.skip_vision_encoder, false);
    const flagged = base({ skip_vision_encoder_supported: true });
    assert.ok(!('skip_vision_encoder'
        in S.buildPayload(S.buildState(flagged, {}), flagged)));
    // an external engine's encoder size is the gate while it serves the model
    const ee = base({ vision_encoder_bytes: 0, external_engines: [
        { id: 'splash', vision_encoder_bytes: 4096 }] });
    const eeSt = S.buildState(ee, { external_engine: 'splash' });
    assert.ok('skip_vision_encoder'
        in S.buildPayload(eeSt, ee), 'the external engine bytes open the gate');
});

/* ---- buildPayload (classic saveModelSettings conventions) ---- */
test('buildPayload: full key set, null for unset numerics', () => {
    const p = S.buildPayload(S.buildState(base(), {}), base());
    assert.strictEqual(p.model_alias, null);
    // SYNC-1 run 76 (upstream aa74b3ff #6796): always sent, empty list
    assert.deepStrictEqual(p.additional_aliases, []);
    assert.strictEqual(p.temperature, null);
    assert.strictEqual(p.max_tokens, null);
    assert.strictEqual(p.index_cache_freq, 0);           // 0 = disabled convention
    assert.strictEqual(p.thinking_budget_tokens, 0);
    assert.strictEqual(p.max_tool_result_tokens, 0);
    assert.strictEqual(p.turboquant_kv_bits, 4);
    // SYNC-1 (upstream 7a4ea39): the 8 dflash cache/context fields are DELETED
    // from ModelSettingsRequest (extra='forbid') — buildPayload must never
    // emit them, or the whole save 422s.
    for (const dead of DEAD_DFLASH_KEYS)
        assert.ok(!(dead in p), 'dead dflash key in payload: ' + dead);
    // what survives at tip
    for (const live of ['dflash_enabled', 'dflash_draft_model',
                        'dflash_draft_quant_enabled',
                        'dflash_draft_quant_weight_bits',
                        'dflash_draft_quant_group_size',
                        'dflash_draft_window_size', 'dflash_block_size',
                        'dflash_verify_mode'])
        assert.ok(live in p, 'surviving dflash key missing: ' + live);
});
test('buildPayload: affine KV width survives a disabled toggle (KV-400)', () => {
    // User report 2026-12-11 (laptop board): stored {enabled:false, scheme:'affine8',
    // bits:8}; RESTART MODEL PUT the FULL payload and the old disabled-state
    // normalization emitted (affine8, 4) - the server validates the pair on
    // every PUT that carries either key, whatever the switch says, and 400d
    // the whole save with "affine8 requires turboquant_kv_bits=8".
    // Classic clamps the affine width also while off (dashboard.js:3710).
    const mk = (s) => S.buildPayload(S.buildState(base(), s), base());
    assert.strictEqual(mk({ turboquant_kv_enabled: false,
        turboquant_kv_scheme: 'affine8', turboquant_kv_bits: 8 }).turboquant_kv_bits, 8);
    assert.strictEqual(mk({ turboquant_kv_enabled: false,
        turboquant_kv_scheme: 'affine4', turboquant_kv_bits: 4 }).turboquant_kv_bits, 4);
    assert.strictEqual(mk({ turboquant_kv_enabled: true,
        turboquant_kv_scheme: 'affine8', turboquant_kv_bits: 2 }).turboquant_kv_bits, 8);
    // plain turboquant keeps the classic off-convention (4)
    assert.strictEqual(mk({ turboquant_kv_enabled: false,
        turboquant_kv_scheme: 'turboquant', turboquant_kv_bits: 6 }).turboquant_kv_bits, 4);
});
test('buildPayload: dflash ON still omits every dead field', () => {
    // the deletion is schema-side, not UI-side: even with the feature fully
    // configured (and a legacy stored value present in the state) the PUT
    // body must not carry a removed key.
    const st = S.buildState(base(), { dflash_enabled: true,
        dflash_draft_model: 'd1', dflash_draft_quant_enabled: true });
    st.dflash_ssd_cache = true;            // stale state from an old profile
    st.dflash_in_memory_cache_max_gib = 8;
    const p = S.buildPayload(st, base());
    assert.strictEqual(p.dflash_enabled, true);
    assert.strictEqual(p.dflash_verify_mode, 'adaptive');
    assert.strictEqual(p.dflash_draft_quant_weight_bits, 4);
    assert.strictEqual(p.dflash_draft_quant_group_size, 64);
    for (const dead of DEAD_DFLASH_KEYS)
        assert.ok(!(dead in p), 'dead dflash key in payload: ' + dead);
});
test('buildState: legacy dflash cache fields and the ssd DTO flag are gone', () => {
    const st = S.buildState(base(), { dflash_ssd_cache: true,
        dflash_max_ctx: 4096, dflash_in_memory_cache_max_bytes: 8 * S.GiB });
    for (const dead of DEAD_DFLASH_KEYS.concat(['dflash_in_memory_cache_max_gib',
                                                'dflash_ssd_cache_max_gib']))
        assert.ok(!(dead in st), 'dead dflash field still in state: ' + dead);
    assert.ok(!('dflash_ssd_cache_available' in st),
        'tip deleted the dflash_ssd_cache_available DTO field — no reader');
});
test('buildState/buildPayload: dflash_verify_mode enum is adaptive|dflash|off', () => {
    // tip model_settings.py:429; a stored legacy 'ddtree' normalizes to
    // 'adaptive' exactly like the server's own validator (model_settings:495)
    assert.strictEqual(S.buildState(base(),
        { dflash_enabled: true, dflash_verify_mode: 'ddtree' }).dflash_verify_mode,
        'adaptive');
    assert.strictEqual(S.buildState(base(),
        { dflash_enabled: true, dflash_verify_mode: 'off' }).dflash_verify_mode,
        'off');
    const p = S.buildPayload(S.buildState(base(),
        { dflash_enabled: true, dflash_verify_mode: 'ddtree' }), base());
    assert.strictEqual(p.dflash_verify_mode, 'adaptive');
});
test('model editor verify-mode options match the tip enum (no ddtree)', () => {
    const src = require('./static-src.cjs').editorSource();
    assert.ok(!/value:\s*'ddtree'/.test(src), "'ddtree' option must be gone");
    // SYNC-1 run 55 (upstream f7d853bf #6260): the whole tuning block is
    // retired from classic's modal and the uplift editor with it - the row
    // must NOT come back, the payload keeps sending the defaults.
    assert.ok(!/seBind\(\s*'select',\s*'dflash_verify_mode'/.test(src),
        'the retired dflash_verify_mode row must be gone from the editor');
});
test('run 55: model editor keeps one quant row riding classic keys', () => {
    const src = require('./static-src.cjs').editorSource();
    for (const dead of ['dflash_draft_quant_weight_bits',
                        'dflash_draft_quant_group_size',
                        'dflash_draft_window_size', 'dflash_block_size'])
        assert.ok(!new RegExp("seBind\\(\\s*'\\w+',\\s*'" + dead + "'").test(src),
            dead + ': retired row must be gone (classic v3->v4 migration drops it)');
    assert.ok(/C\.tf\('modal\.model_settings\.dflash_draft_quant',/.test(src),
        'quant row reads classic modal.model_settings.dflash_draft_quant');
    assert.ok(/C\.tf\('modal\.model_settings\.dflash_draft_quant_help',/.test(src),
        'quant row reads classic modal.model_settings.dflash_draft_quant_help');
});
test('buildPayload: alias blank -> null', () => {
    const st = S.buildState(base(), {});
    st.model_alias = '   ';
    const p = S.buildPayload(st, base());
    assert.strictEqual(p.model_alias, null);
});
test('buildPayload: additional aliases trim and drop empties', () => {
    const st = S.buildState(base(), { additional_aliases: [' alpha ', '', 'beta'] });
    assert.deepStrictEqual(st.additional_aliases, [' alpha ', '', 'beta']);
    const p = S.buildPayload(st, base());
    assert.deepStrictEqual(p.additional_aliases, ['alpha', 'beta']);
});
test('buildPayload: ct kwargs coerce + forced list tracks force', () => {
    const st = S.buildState(base(), {
        chat_template_kwargs: { enable_thinking: false, reasoning_effort: 'weird',
                                n: '10' },
        forced_ct_kwargs: ['n'],
    });
    const p = S.buildPayload(st, base());
    assert.strictEqual(p.chat_template_kwargs.enable_thinking, false);
    assert.strictEqual(p.chat_template_kwargs.reasoning_effort, 'weird');
    assert.strictEqual(p.chat_template_kwargs.n, 10);     // numeric string coerced
    assert.deepStrictEqual(p.forced_ct_kwargs, ['n']);
});
test('buildPayload: guided grammar cleared when disabled', () => {
    const st = S.buildState(base(), {});
    st.guided_grammar_enabled = false; st.guided_grammar = '{"json":1}';
    const p = S.buildPayload(st, base());
    assert.strictEqual(p.guided_grammar, null);
    assert.strictEqual(p.guided_grammar_enabled, false);
});
test('buildPayload: thinking-forced model sends enable_thinking null', () => {
    const m = base({ thinking_forced: true });
    const st = S.buildState(m, { enable_thinking: false });
    const p = S.buildPayload(st, m);
    assert.strictEqual(p.enable_thinking, null);
});
test('buildPayload: diffusion block zeroes sampling/spec fields', () => {
    const m = base({ config_model_type: 'diffusion_gemma' });
    const st = S.buildState(m, { top_p: 0.9, mtp_enabled: true, dflash_enabled: true,
                                 turboquant_kv_enabled: true });
    const p = S.buildPayload(st, m);
    assert.strictEqual(p.top_p, null);
    assert.strictEqual(p.mtp_enabled, false);
    assert.strictEqual(p.dflash_enabled, false);
    assert.strictEqual(p.turboquant_kv_enabled, false);
});
test('buildPayload: vlm_mtp drafter fields null unless enabled', () => {
    const st = S.buildState(base(), { vlm_mtp_enabled: false, vlm_mtp_draft_model: 'x' });
    const p = S.buildPayload(st, base());
    assert.strictEqual(p.vlm_mtp_draft_model, null);
});

/* ---- draft candidate pools (classic filter+fallback semantics) ---- */
const models = [
    { id: 'Base-32B', model_type: 'llm', config_model_type: 'llama' },
    { id: 'DFlash-drafter', model_type: 'llm', config_model_type: 'muse_glimmer_assistant' },
    { id: 'gemma4-assistant', model_type: 'vlm', config_model_type: 'gemma4_assistant' },
    { id: 'random-mtp-thing', model_type: 'llm', config_model_type: '' },
    { id: 'virtual-p', model_type: 'llm', virtual: true },
];
test('draft pools: dflash matches drafter config types + name pattern', () => {
    const ids = S.dflashCandidates(models, 'Base-32B').map(m => m.id);
    assert.ok(ids.includes('DFlash-drafter'));
    assert.ok(!ids.includes('Base-32B'));
    assert.ok(!ids.some(i => i.startsWith('virtual')), 'virtual models excluded');
});
test('draft pools: vlm mtp uses config types or assistant/mtp name', () => {
    const ids = S.vlmMtpDrafters(models, 'Base-32B').map(m => m.id);
    assert.ok(ids.includes('gemma4-assistant'));
    assert.ok(ids.includes('random-mtp-thing'));
    assert.ok(!ids.includes('DFlash-drafter'));
});
test('draft pools: fallback to base set when filter empty', () => {
    const few = [{ id: 'plain', model_type: 'llm', config_model_type: 'llama' },
                 { id: 'other', model_type: 'llm', config_model_type: 'llama' }];
    const got = S.dflashCandidates(few, 'plain');
    assert.deepStrictEqual(got.map(m => m.id), ['other']);  // fallback = base minus selected
});
test('draft pools: current model excluded', () => {
    const got = S.specprefillCandidates(models, 'Base-32B').map(m => m.id);
    assert.ok(!got.includes('Base-32B'));
});

/* ---- upstream 62171bdf: adaptive MTP depth semantics ---- */
test('buildState: mtp_adaptive_max_depth is a 3..8 string, default "" (model default)', () => {
    // SYNC-1 run 32 (upstream ee6b5407 #5541): '' = the model's own ceiling;
    // the option list grew to 3..8.
    assert.strictEqual(S.buildState(base(), {}).mtp_adaptive_max_depth, '');
    assert.strictEqual(S.buildState(base(), { mtp_adaptive_max_depth: 5 }).mtp_adaptive_max_depth, '5');
    assert.strictEqual(S.buildState(base(), { mtp_adaptive_max_depth: 8 }).mtp_adaptive_max_depth, '8');
    assert.strictEqual(S.buildState(base(), { mtp_adaptive_max_depth: 99 }).mtp_adaptive_max_depth, '');
});
test('buildState: legacy mtp_num_draft_tokens reads as the same depth', () => {
    // servers older than 62171bdf store the adaptive ceiling under the
    // legacy name (Save failed: extra_forbidden regression, 2026-09-27)
    assert.strictEqual(S.buildState(base(), { mtp_num_draft_tokens: 4 }).mtp_adaptive_max_depth, '4');
    assert.strictEqual(S.buildState(base(), { mtp_adaptive_max_depth: 5,
        mtp_num_draft_tokens: 4 }).mtp_adaptive_max_depth, '5');
    assert.strictEqual(S.buildState(base(), { mtp_num_draft_tokens: 99 }).mtp_adaptive_max_depth, '');
});
test('buildPayload: depth rides mtp_adaptive_max_depth; fixed depth cleared', () => {
    const p = S.buildPayload(S.buildState(base(), { mtp_enabled: true, mtp_adaptive_max_depth: '4' }), base());
    assert.strictEqual(p.mtp_adaptive_max_depth, 4);
    assert.strictEqual(p.mtp_fixed_depth, null);
    const off = S.buildPayload(S.buildState(base(), { mtp_enabled: false, mtp_adaptive_max_depth: '4' }), base());
    assert.strictEqual(off.mtp_adaptive_max_depth, null);
    // SYNC-1 run 32: MTP on with the Model-default option sends null
    const def = S.buildPayload(S.buildState(base(), { mtp_enabled: true }), base());
    assert.strictEqual(def.mtp_adaptive_max_depth, null);
});
/* ---- server payload adaptation (version skew: keg predates 62171bdf) ---- */
test('adaptToServerPayload: old server gets the legacy mtp key back', () => {
    const oldFields = new Set(['mtp_enabled', 'mtp_num_draft_tokens']);
    const out = S.adaptToServerPayload(
        { mtp_enabled: true, mtp_adaptive_max_depth: 4, mtp_fixed_depth: null },
        oldFields);
    assert.strictEqual(out.mtp_num_draft_tokens, 4);
    assert.ok(!('mtp_adaptive_max_depth' in out));
    assert.ok(!('mtp_fixed_depth' in out));
});
test('adaptToServerPayload: new server keeps the modeled keys untouched', () => {
    const newFields = new Set(['mtp_enabled', 'mtp_adaptive_max_depth', 'mtp_fixed_depth']);
    const p = { mtp_enabled: true, mtp_adaptive_max_depth: 4, mtp_fixed_depth: null };
    assert.strictEqual(S.adaptToServerPayload(p, newFields), p);
});
test('adaptToServerPayload: unknown schema sends as modeled', () => {
    const p = { mtp_adaptive_max_depth: 4, mtp_fixed_depth: null };
    assert.strictEqual(S.adaptToServerPayload(p, null), p);
});
/* ---- profile-override adaptation (editor-state shape: select strings) ---- */
test('adaptToServerSettings: old server gets legacy key, string coerced', () => {
    const oldFields = new Set(['mtp_enabled', 'mtp_num_draft_tokens']);
    const out = S.adaptToServerSettings(
        { mtp_enabled: 'true', mtp_adaptive_max_depth: '4', mtp_fixed_depth: null },
        oldFields);
    assert.strictEqual(out.mtp_num_draft_tokens, 4);
    assert.ok(!('mtp_adaptive_max_depth' in out));
    assert.ok(!('mtp_fixed_depth' in out));
});
test('adaptToServerSettings: unset depth stays unset', () => {
    const oldFields = new Set(['mtp_num_draft_tokens']);
    const out = S.adaptToServerSettings({ temperature: '0.7' }, oldFields);
    assert.ok(!('mtp_num_draft_tokens' in out));
    assert.strictEqual(out.temperature, '0.7');
});
test('adaptToServerSettings: new server + unknown schema pass through', () => {
    const newFields = new Set(['mtp_adaptive_max_depth']);
    const s = { mtp_adaptive_max_depth: '4' };
    assert.strictEqual(S.adaptToServerSettings(s, newFields), s);
    assert.strictEqual(S.adaptToServerSettings(s, null), s);
});

/* ---- runtime signature replica (engine_pool._engine_runtime_signature) ---- */
const rt = (over = {}) => S.buildPayload(S.buildState(base(), over), base());
test('runtimeDiff: identical settings do not diverge', () => {
    assert.deepStrictEqual(S.runtimeDiff(rt(), rt()), []);
});
test('runtimeDiff: turboquant bits diverge only while the feature is on', () => {
    const d = S.runtimeDiff(rt({ turboquant_kv_enabled: true, turboquant_kv_bits: 4 }),
                            rt({ turboquant_kv_enabled: true, turboquant_kv_bits: 2 }));
    assert.deepStrictEqual(d.map(r => r.key), ['turboquant_kv_bits']);
    const off = S.runtimeDiff(rt({ turboquant_kv_bits: 4 }), rt({ turboquant_kv_bits: 2 }));
    assert.deepStrictEqual(off, [], 'stale bits with the feature off must not diverge');
});
test('runtimeDiff: mtp depth diverges while mtp is on', () => {
    const d = S.runtimeDiff(rt({ mtp_enabled: true, mtp_adaptive_max_depth: '3' }),
                            rt({ mtp_enabled: true, mtp_adaptive_max_depth: '5' }));
    assert.deepStrictEqual(d.map(r => r.key), ['mtp_adaptive_max_depth']);
});
test('runtimeDiff: a profile enabling a whole feature diverges on its key', () => {
    const d = S.runtimeDiff(rt(), rt({ dflash_enabled: true, dflash_draft_model: 'd' }));
    assert.ok(d.some(r => r.key === 'dflash_enabled'));
});
test('runtimeDiff: sampling-only differences never diverge', () => {
    assert.deepStrictEqual(S.runtimeDiff(rt({ temperature: 0.2 }), rt({ temperature: 1.1 })), []);
});

/* ---- SYNC-1 run 34 (upstream 69abd86f #5562): native SpecPrefill split ----
   The merged upstream commit replaces our specprefill-profile patch: the
   drafter attaches to the LOADED engine in place, every request carries its
   own SpecPrefill values (server _specprefill_kwargs), and the whole family
   is a model-specific profile field. specprefill_auto_enabled is gone; the
   master+drafter pair became a CONDITIONAL reload key measured by
   specprefillQueuedRebuild (the max_context_window pattern). */
test('run34: specprefillEffectiveDraft mirrors the server rule', () => {
    assert.strictEqual(S.specprefillEffectiveDraft({ specprefill_enabled: true,
        specprefill_draft_model: 'd' }), 'd');
    assert.strictEqual(S.specprefillEffectiveDraft({ specprefill_enabled: false,
        specprefill_draft_model: 'd' }), null);
    assert.strictEqual(S.specprefillEffectiveDraft({ specprefill_enabled: true }), null);
    assert.strictEqual(S.specprefillEffectiveDraft(undefined), null);
});
test('run34: no SpecPrefill key is static runtime material anymore', () => {
    for (const k of ['specprefill_enabled', 'specprefill_draft_model',
                     'specprefill_keep_pct', 'specprefill_threshold'])
        assert.ok(!S.RUNTIME_SETTING_KEYS.has(k), k + ' must leave the static set');
});
test('run34: runtimeDiff never flags specprefill on a normal model', () => {
    const a = rt({ specprefill_enabled: true, specprefill_draft_model: 'd' });
    assert.deepStrictEqual(S.runtimeDiff(a, rt(), base()), [],
        'clearing the draft does not rebuild a normal engine');
    const b = rt({ specprefill_enabled: true, specprefill_draft_model: 'other' });
    assert.deepStrictEqual(S.runtimeDiff(a, b, base()), [],
        'a different drafter does not rebuild a normal engine (#5562 shares it)');
});
test('run34: runtimeDiff flags the draft only where load rejects it (ANE k2)', () => {
    const k2 = base({ config_model_type: 'k2_horizon' });
    const mk = (draft) => S.buildPayload(S.buildState(k2, {
        qwen35_ane_prefill_enabled: true,
        specprefill_enabled: true, specprefill_draft_model: draft }), k2);
    const d = S.runtimeDiff(mk('d'), mk('other'), k2);
    assert.deepStrictEqual(d.map(r => r.key), ['specprefill']);
    assert.strictEqual(d[0].base, 'd');
    assert.strictEqual(d[0].other, 'other');
    // ANE off on both sides: the gate is closed, no divergence
    const c = S.buildPayload(S.buildState(k2, { specprefill_enabled: true,
        specprefill_draft_model: 'd' }), k2);
    const e = S.buildPayload(S.buildState(k2, { specprefill_enabled: true,
        specprefill_draft_model: 'other' }), k2);
    assert.deepStrictEqual(S.runtimeDiff(c, e, k2), []);
});
test('run34: queued rebuild - add applies live, change/clear unloads', () => {
    const m = base();
    assert.strictEqual(S.specprefillQueuedRebuild(m, {},
        { specprefill_enabled: true, specprefill_draft_model: 'd' }), false,
        'picking a first drafter attaches in place');
    assert.strictEqual(S.specprefillQueuedRebuild(m,
        { specprefill_enabled: true, specprefill_draft_model: 'd' },
        { specprefill_enabled: true, specprefill_draft_model: 'e' }), true,
        'swapping a loaded draft needs the unload');
    assert.strictEqual(S.specprefillQueuedRebuild(m,
        { specprefill_enabled: true, specprefill_draft_model: 'd' },
        { specprefill_enabled: false, specprefill_draft_model: 'd' }), true,
        'disabling with a loaded draft needs the unload');
    assert.strictEqual(S.specprefillQueuedRebuild(m,
        { specprefill_enabled: false, specprefill_draft_model: 'd' },
        { specprefill_enabled: true, specprefill_draft_model: 'd' }), false,
        'enabling a stored draft path is still an add (nothing was loaded)');
    assert.strictEqual(S.specprefillQueuedRebuild(m,
        { specprefill_enabled: true, specprefill_draft_model: 'd' },
        { specprefill_enabled: true, specprefill_draft_model: 'd',
          specprefill_keep_pct: 0.5 }), false,
        'keep/threshold never rebuild (they ride requests)');
});
test('run34: ANE-k2 models rebuild on ANY draft change', () => {
    const k2 = base({ config_model_type: 'k2_horizon' });
    assert.strictEqual(S.specprefillQueuedRebuild(k2, {},
        { qwen35_ane_prefill_enabled: true, specprefill_enabled: true,
          specprefill_draft_model: 'd' }), true,
        'k2 + ANE: the drafter is engine material even as a first add');
    assert.strictEqual(S.specprefillQueuedRebuild(k2, {},
        { specprefill_enabled: true, specprefill_draft_model: 'd' }), false,
        'without ANE the k2 model follows the normal in-place rule');
});
test('run34: reload badge can apply with a stored draft or an ANE-k2 model', () => {
    assert.strictEqual(S.specprefillReloadPossible(base(),
        { specprefill_enabled: true, specprefill_draft_model: 'd' }), true);
    assert.strictEqual(S.specprefillReloadPossible(base(), {}), false);
    assert.strictEqual(S.specprefillReloadPossible(
        base({ config_model_type: 'k2_horizon' }), {}), true);
});
test('run34: specprefill_auto_enabled is gone from every surface', () => {
    const st = S.buildState(base(), {});
    assert.ok(!('specprefill_auto_enabled' in st));
    assert.ok(!('specprefill_auto_enabled' in S.buildPayload(st, base())));
    assert.ok(!S.TYPE_ONLY_KEYS.has('specprefill_auto_enabled'));
    assert.ok(!S.DIFFUSION_UNSUPPORTED_PROFILE_FIELDS.has('specprefill_auto_enabled'));
});
test('run34: the whole family is diffusion-unsupported and type-stripped', () => {
    for (const k of ['specprefill_enabled', 'specprefill_draft_model',
                     'specprefill_keep_pct', 'specprefill_threshold']) {
        assert.ok(S.DIFFUSION_UNSUPPORTED_PROFILE_FIELDS.has(k), k + ' must be listed');
        assert.ok(S.TYPE_ONLY_KEYS.has(k), k + ' strips on a type flip');
    }
});

/* ---- MT-1: model-type family (classic's llm/vlm gate) ----------------- */
const emb = (over = {}) => Object.assign({
    id: 'e1', model_type: 'embedding', config_model_type: 'qwen3',
}, over);
test('llmLike: llm/vlm/empty are generation families', () => {
    assert.strictEqual(S.llmLike(base()), true);
    assert.strictEqual(S.llmLike(base({ model_type: 'vlm' })), true);
    assert.strictEqual(S.llmLike(base({ model_type: '' })), true);
    assert.strictEqual(S.llmLike(base({ model_type: null })), true);
    assert.strictEqual(S.llmLike({}), true);          // unknown -> classic shows all
});
test('llmLike: non-generation types are hidden from the LLM form', () => {
    for (const t of ['embedding', 'reranker', 'audio_stt', 'audio_tts',
                     'audio_sts', 'decision'])
        assert.strictEqual(S.llmLike(emb({ model_type: t })), false, t);
});
test('llmLike: model_type_override decides — both directions', () => {
    // the server rewrites entry.model_type from the override at discovery,
    // so the editor gate must follow the override, not the checkpoint
    assert.strictEqual(S.llmLike(base({ model_type_override: 'embedding' })), false);
    assert.strictEqual(S.llmLike(emb({ model_type_override: 'llm' })), true);
});
test('buildPayload: non-LLM type strips every type-only key', () => {
    const st = S.buildState(emb(), { temperature: 0.7, mtp_enabled: true,
        trust_remote_code: true, guided_grammar_enabled: true,
        max_context_window: 4096, enable_thinking: true });
    const p = S.buildPayload(st, emb());
    for (const k of S.TYPE_ONLY_KEYS)
        if (k !== 'max_context_window')                 // UP-54 carve-out below
            assert.ok(!(k in p), 'stripped key leaked into payload: ' + k);
    // UP-54 (upstream 153aaee #4826): classic's ms-basic rows the context
    // window for embedding/reranker too — the ONE type-only key that
    // survives for exactly those families (audio/decision strip it, pinned
    // in sync1-fire9-adoption.test.cjs).
    assert.strictEqual(p.max_context_window, 4096);
    // universal keys classic keeps for every type survive
    assert.strictEqual(p.ttl_seconds, null);
    assert.strictEqual(p.model_type_override, null);
});
test('buildPayload: override flip strips, override to llm keeps', () => {
    const st = S.buildState(base(), { temperature: 0.7 });
    const llm = S.buildPayload(st, base());
    assert.strictEqual(llm.temperature, 0.7);
    const flipped = S.buildPayload(Object.assign({}, st,
        { model_type_override: 'embedding' }), base());
    assert.ok(!('temperature' in flipped));
    assert.strictEqual(flipped.model_type_override, 'embedding');
    const backToLlm = S.buildPayload(Object.assign({}, st,
        { model_type_override: 'vlm' }), emb());
    assert.strictEqual(backToLlm.temperature, 0.7);
});
test('buildPayload: reasoning_parser and ttl stay for all types', () => {
    // classic renders Row 1 (alias/type/reasoning parser) and TTL outside
    // the llm/vlm gate — a reranker keeps its parser setting
    const st = S.buildState(emb(), { reasoning_parser: 'qwen', ttl_seconds: 60 });
    const p = S.buildPayload(st, emb());
    assert.strictEqual(p.reasoning_parser, 'qwen');
    assert.strictEqual(p.ttl_seconds, 60);
});
test('buildPayload: embedding audio pair only for supported models', () => {
    const st = S.buildState(emb(), { embedding_audio_enabled: true,
                                     embedding_audio_max_seconds: 45 });
    const p = S.buildPayload(st, emb({ embedding_audio_supported: true }));
    assert.strictEqual(p.embedding_audio_enabled, true);
    assert.strictEqual(p.embedding_audio_max_seconds, 45);
    const p2 = S.buildPayload(st, emb({ model_type_override: 'llm',
                                        embedding_audio_supported: true }));
    assert.strictEqual(p2.embedding_audio_max_seconds, 45); // llm gate must not eat it
    const q = S.buildPayload(st, emb());
    assert.ok(!('embedding_audio_enabled' in q), 'unsupported model: key not sent');
});
// SYNC-1 run 88 (upstream 4e9790c35 #6957): the embedding instruction pair.
// Classic sends it ONLY for the embedding family and folds '' to null so an
// empty box clears a stored prompt.
test('buildPayload: embedding instruction pair only for embedding models', () => {
    const st = S.buildState(emb(), { embedding_query_prompt: 'Query: ',
                                     embedding_document_prompt: '' });
    const p = S.buildPayload(st, emb());
    assert.strictEqual(p.embedding_query_prompt, 'Query: ');
    assert.strictEqual(p.embedding_document_prompt, null, 'empty box clears');
    const q = S.buildPayload(st, emb({ model_type_override: 'reranker' }));
    assert.ok(!('embedding_query_prompt' in q), 'reranker: key not sent');
    const r = S.buildPayload(st, emb({ model_type_override: 'llm' }));
    assert.ok(!('embedding_document_prompt' in r), 'llm: key not sent');
    const blank = S.buildState(emb(), {});
    assert.strictEqual(blank.embedding_query_prompt, '', 'absent stores as empty');
});
test('validate: non-LLM model skips hidden-family rules', () => {
    const st = S.buildState(emb(), { mtp_enabled: true, dflash_enabled: true,
        specprefill_enabled: true, temperature: 99 });
    assert.deepStrictEqual(S.validate(st, emb()), [],
        'stale LLM values must not block a reranker save');
    assert.ok(S.validate(st, base()).length > 0, 'same values DO validate as llm');
});
test('stickyForType: only masters that are ON are named', () => {
    assert.deepStrictEqual(S.stickyForType({ temperature: 1, top_p: 0.9 }), []);
    assert.deepStrictEqual(S.stickyForType({ trust_remote_code: true,
        thinking_budget_tokens: 512 }), ['trust_remote_code']);
    const s = S.stickyForType({ mtp_enabled: true, dflash_enabled: false,
        chat_template_kwargs: { x: 1 } });
    assert.deepStrictEqual(s, ['mtp_enabled', 'chat_template_kwargs']);
});
test('runtimeSignature: embedding audio mirrors engine_pool gating', () => {
    const rtA = (over = {}) => S.buildPayload(
        S.buildState(emb({ embedding_audio_supported: true }), over),
        emb({ embedding_audio_supported: true }));
    const on = rtA({ embedding_audio_enabled: true, embedding_audio_max_seconds: 45 });
    const off = rtA({ embedding_audio_enabled: false, embedding_audio_max_seconds: 10 });
    // length counts only while the tower is loaded
    assert.deepStrictEqual(S.runtimeDiff(off, rtA({ embedding_audio_max_seconds: 99 })), []);
    const d = S.runtimeDiff(on, rtA({ embedding_audio_enabled: true,
                                      embedding_audio_max_seconds: 10 }));
    assert.deepStrictEqual(d.map(r => r.key), ['embedding_audio_max_seconds']);
});

/* SYNC-1 run 59 (upstream 8599069c #6414): causal 2-chunk ANE pipeline trio.
   Classic reads the pair with `|| false` / `?? null`, always sends causal,
   folds the attn pair to null/false while the pipeline is off, and
   engine_pool signs the trio only inside the causal block. */
const aneRt = (over = {}) => S.buildPayload(
    S.buildState(base({ ane_prefill_backend: 'qwen' }), Object.assign({
        qwen35_ane_prefill_enabled: true }, over)),
    base({ ane_prefill_backend: 'qwen' }));
test('run59: buildState defaults the causal trio like classic', () => {
    const st = S.buildState(base(), {});
    assert.strictEqual(st.qwen35_ane_prefill_causal_pipeline, false);
    assert.strictEqual(st.qwen35_ane_prefill_attn_mlp_fraction, null);
    assert.strictEqual(st.qwen35_ane_prefill_attn_q_gate, false);
    const sv = S.buildState(base(), {
        qwen35_ane_prefill_causal_pipeline: true,
        qwen35_ane_prefill_attn_mlp_fraction: 0.96,
        qwen35_ane_prefill_attn_q_gate: true });
    assert.strictEqual(sv.qwen35_ane_prefill_causal_pipeline, true);
    assert.strictEqual(sv.qwen35_ane_prefill_attn_mlp_fraction, 0.96);
    assert.strictEqual(sv.qwen35_ane_prefill_attn_q_gate, true);
});
test('run59: buildPayload folds the attn pair while causal is off', () => {
    const off = aneRt({ qwen35_ane_prefill_causal_pipeline: false,
                        qwen35_ane_prefill_attn_mlp_fraction: 0.96,
                        qwen35_ane_prefill_attn_q_gate: true });
    assert.strictEqual(off.qwen35_ane_prefill_causal_pipeline, false);
    assert.strictEqual(off.qwen35_ane_prefill_attn_mlp_fraction, null);
    assert.strictEqual(off.qwen35_ane_prefill_attn_q_gate, false);
    const on = aneRt({ qwen35_ane_prefill_causal_pipeline: true,
                       qwen35_ane_prefill_attn_mlp_fraction: 0.96,
                       qwen35_ane_prefill_attn_q_gate: true });
    assert.strictEqual(on.qwen35_ane_prefill_causal_pipeline, true);
    assert.strictEqual(on.qwen35_ane_prefill_attn_mlp_fraction, 0.96);
    assert.strictEqual(on.qwen35_ane_prefill_attn_q_gate, true);
});
test('run59: the trio rides the runtime lists and dies with a type flip', () => {
    for (const k of ['qwen35_ane_prefill_causal_pipeline',
                     'qwen35_ane_prefill_attn_mlp_fraction',
                     'qwen35_ane_prefill_attn_q_gate']) {
        assert.ok(S.RUNTIME_SETTING_KEYS.has(k), k + ' signed while causal is on');
        assert.ok(S.TYPE_ONLY_KEYS.has(k), k + ' strips on a type flip');
        assert.ok(S.DIFFUSION_UNSUPPORTED_PROFILE_FIELDS.has(k), k + ' must be listed');
    }
});
test('run59: runtimeDiff gates the attn pair behind the pipeline switch', () => {
    // both sides off: the pair is dead weight, exactly the DIV-1 rule
    assert.deepStrictEqual(
        S.runtimeDiff(aneRt({ qwen35_ane_prefill_attn_mlp_fraction: 0.5 }),
                      aneRt({ qwen35_ane_prefill_attn_mlp_fraction: 0.96 })), []);
    assert.deepStrictEqual(
        S.runtimeDiff(aneRt({ qwen35_ane_prefill_attn_q_gate: true }),
                      aneRt({ qwen35_ane_prefill_attn_q_gate: false })), []);
    // pipeline on both sides: the pair joins the signature
    const d1 = S.runtimeDiff(
        aneRt({ qwen35_ane_prefill_causal_pipeline: true,
                qwen35_ane_prefill_attn_mlp_fraction: 0.5 }),
        aneRt({ qwen35_ane_prefill_causal_pipeline: true,
                qwen35_ane_prefill_attn_mlp_fraction: 0.96 }));
    assert.deepStrictEqual(d1.map(r => r.key), ['qwen35_ane_prefill_attn_mlp_fraction']);
    const d2 = S.runtimeDiff(
        aneRt({ qwen35_ane_prefill_causal_pipeline: true,
                qwen35_ane_prefill_attn_q_gate: false }),
        aneRt({ qwen35_ane_prefill_causal_pipeline: true,
                qwen35_ane_prefill_attn_q_gate: true }));
    assert.deepStrictEqual(d2.map(r => r.key), ['qwen35_ane_prefill_attn_q_gate']);
    // the switch itself always moves the signature when it flips
    const d3 = S.runtimeDiff(aneRt({}), aneRt({ qwen35_ane_prefill_causal_pipeline: true }));
    assert.deepStrictEqual(d3.map(r => r.key), ['qwen35_ane_prefill_causal_pipeline']);
    // attn_mlp unset while causal is on: no entry, no phantom diff
    assert.deepStrictEqual(
        S.runtimeDiff(aneRt({ qwen35_ane_prefill_causal_pipeline: true }),
                      aneRt({ qwen35_ane_prefill_causal_pipeline: true,
                              qwen35_ane_prefill_attn_mlp_fraction: null })), []);
});
test('run59: diffusion payloads pin the trio to defaults', () => {
    const dm = base({ model_type: 'diffusion', config_model_type: 'diffusion_gemma' });
    const p = S.buildPayload(S.buildState(dm, {}), dm);
    assert.strictEqual(p.qwen35_ane_prefill_causal_pipeline, false);
    assert.strictEqual(p.qwen35_ane_prefill_attn_mlp_fraction, null);
    assert.strictEqual(p.qwen35_ane_prefill_attn_q_gate, false);
    assert.strictEqual(p.qwen35_ane_prefill_fused_down, false);
});

/* SYNC-1 2026-10-13: upstream external_engine (splash). engine_pool lists it
   in _engine_runtime_signature, so the editor must treat it as deferred
   runtime material — never a live classic PUT key (auto-unload doctrine). */
test('external_engine: round-trips state<->payload and diffs as runtime key', () => {
    const on = S.buildPayload(S.buildState(base(), { external_engine: 'splash' }), base());
    assert.strictEqual(on.external_engine, 'splash');
    const off = S.buildPayload(S.buildState(base(), {}), base());
    assert.strictEqual(off.external_engine, null);
    assert.ok(S.RUNTIME_SETTING_KEYS.has('external_engine'),
        'signed by engine_pool — must ride the deferred store + RELOAD badge');
    const d = S.runtimeDiff(off, on);
    assert.deepStrictEqual(d.map(r => r.key), ['external_engine']);
});
test('external_engine: off by default; non-LLM payloads must not carry it', () => {
    assert.strictEqual(S.buildState(base(), {}).external_engine, '');
    // TYPE_ONLY_KEYS: classic renders the row only under its llm/vlm gate,
    // so a non-LLM save must not touch the key. (Diffusion: the mmeditor
    // hides the row and the classic PUT itself forces None server-side.)
    assert.ok(S.RUNTIME_SETTING_KEYS.has('external_engine'));
    const nonLlm = base({ model_type: 'embedding', config_model_type: '' });
    const p = S.buildPayload(S.buildState(nonLlm, {}), nonLlm);
    assert.ok(!('external_engine' in p),
        'buildPayload must strip TYPE_ONLY keys for non-LLM models');
});

/* ============ SYNC-1 run 48: qwen4_gdn_decode_wide_proj RETIRED ==========
   Upstream e3d241c7 (#5921) removed the setting entirely: the extended fused
   GDN decode is always on. The field left ModelSettingsRequest (88 -> 87),
   engine_pool stopped signing it, and classic deleted the modal row plus its
   two i18n keys in all 12 locales. It had moved GS -> per-model at 3c39990;
   now every mirror surface must stay empty, on any keg. */
const qwen4Exp = (over = {}) => base(Object.assign(
    { config_model_type: 'qwen4_exp' }, over));
test('wide_proj: no dead token survives modelspec.js or uplift_mmeditor.js', () => {
    const { EDITOR_FILES } = require('./static-src.cjs');
    for (const f of ['modelspec.js', ...EDITOR_FILES]) {
        const src = require('fs').readFileSync(require('path').join(__dirname, '..',
            'omlx_uplift', 'static', f), 'utf8');
        assert.ok(!/qwen4_gdn_decode_wide_proj/.test(src),
            f + ': the retired field name must not appear anywhere');
    }
});
test('wide_proj: buildState and buildPayload never emit the key', () => {
    const st = S.buildState(qwen4Exp(), { qwen4_gdn_decode_wide_proj: true });
    assert.ok(!('qwen4_gdn_decode_wide_proj' in st));
    assert.ok(!('qwen4_gdn_decode_wide_proj_supported' in st));
    const p = S.buildPayload(st, qwen4Exp());
    assert.ok(!('qwen4_gdn_decode_wide_proj' in p),
        'a qwen4_exp save must not send a key the tip MSR rejects (extra=forbid)');
});
test('wide_proj: out of the key sets and the runtime replica', () => {
    assert.ok(!S.TYPE_ONLY_KEYS.has('qwen4_gdn_decode_wide_proj'));
    assert.ok(!S.RUNTIME_SETTING_KEYS.has('qwen4_gdn_decode_wide_proj'));
    assert.deepStrictEqual(S.stickyForType({ qwen4_gdn_decode_wide_proj: true }), []);
    const a = S.buildPayload(S.buildState(qwen4Exp(), {}), qwen4Exp());
    const b = S.buildPayload(S.buildState(qwen4Exp(),
        { qwen4_gdn_decode_wide_proj: true }), qwen4Exp());
    assert.deepStrictEqual(S.runtimeDiff(a, b), [],
        'the divergence replica no longer signs the dead key');
    assert.deepStrictEqual(S.runtimeDiff(a, a), [], 'identical values do not diverge');
});
test('wide_proj: NOT a global setting either (GS_MAP and the Server tab clean)', () => {
    const GS = require('../omlx_uplift/static/uplift_gspec.js');
    assert.ok(!('qwen4_gdn_decode_wide_proj' in GS.GS_MAP),
        'no request model carries the field - the global save must not send it');
    const gsys = require('fs').readFileSync(require('path').join(__dirname, '..',
        'omlx_uplift', 'static', 'uplift_gsys.js'), 'utf8');
    assert.ok(!/field:\s*'qwen4_gdn_decode_wide_proj'/.test(gsys),
        'the global toggle row must be gone from the Server tab');
});
/* SYNC-1 (7a4ea39): dead dflash fields must not survive on ANY modelspec
   surface — the lists, the state, the payload, the signature. */
test('dflash: no dead field name is left anywhere in modelspec.js', () => {
    const src = require('fs').readFileSync(require('path').join(__dirname, '..',
        'omlx_uplift', 'static', 'modelspec.js'), 'utf8');
    for (const dead of DEAD_DFLASH_KEYS.concat(['dflash_ssd_cache_available'])) {
        const re = new RegExp("'" + dead + "'");
        assert.ok(!re.test(src), 'modelspec.js still names ' + dead);
    }
});
test('dflash: surviving family keeps its payload + signature semantics', () => {
    const st = S.buildState(base(), { dflash_enabled: true, dflash_draft_model: 'd1',
        dflash_draft_window_size: 1024, dflash_block_size: 8, dflash_verify_mode: 'dflash' });
    const p = S.buildPayload(st, base());
    assert.strictEqual(p.dflash_draft_window_size, 1024);
    assert.strictEqual(p.dflash_block_size, 8);
    assert.strictEqual(p.dflash_verify_mode, 'dflash');
    const off = S.buildPayload(S.buildState(base(), { dflash_enabled: false,
        dflash_draft_model: 'd1', dflash_block_size: 8 }), base());
    assert.strictEqual(off.dflash_block_size, null);
    assert.strictEqual(off.dflash_verify_mode, null);
    for (const k of ['dflash_draft_window_size', 'dflash_block_size', 'dflash_verify_mode']) {
        assert.ok(S.RUNTIME_SETTING_KEYS.has(k), k + ' is engine_pool signature material');
        assert.strictEqual(S.sigMasterKey(k), 'dflash_enabled', k + ' gated by dflash');
    }
});

/* ---- SYNC-1 run 55 (upstream f7d853bf #6260): draft-quantization UNSET
   means ON. The server helper is dflash_draft_quant_on() = `is not False`;
   classic's buildState moved to `!== false`, the payload sends null while
   DFlash is off, and the signature signs with the on() semantics. A stale
   `|| false` mirror would pin every untouched model's draft to bf16. ---- */
test('run 55: buildState folds unset dflash_draft_quant_enabled into ON', () => {
    assert.strictEqual(S.buildState(base(), {}).dflash_draft_quant_enabled, true);
    assert.strictEqual(S.buildState(base(), { dflash_draft_model: 'd1' })
        .dflash_draft_quant_enabled, true);
    assert.strictEqual(S.buildState(base(),
        { dflash_draft_quant_enabled: false }).dflash_draft_quant_enabled, false);
});
test('run 55: quant payload rides the DFlash gate (null when off)', () => {
    const off = S.buildPayload(S.buildState(base(), {}), base());
    assert.strictEqual(off.dflash_draft_quant_enabled, null);
    const on = S.buildPayload(S.buildState(base(),
        { dflash_enabled: true, dflash_draft_model: 'd1' }), base());
    assert.strictEqual(on.dflash_draft_quant_enabled, true);   // unset -> ON
    const offExplicit = S.buildPayload(S.buildState(base(),
        { dflash_enabled: true, dflash_draft_model: 'd1',
          dflash_draft_quant_enabled: false }), base());
    assert.strictEqual(offExplicit.dflash_draft_quant_enabled, false);
});
test('run 55: signature diverges between unset and explicit false', () => {
    const a = rt({ dflash_enabled: true, dflash_draft_model: 'd1' });
    const b = rt({ dflash_enabled: true, dflash_draft_model: 'd1',
                   dflash_draft_quant_enabled: false });
    const d = S.runtimeDiff(a, b).map(r => r.key);
    assert.ok(d.includes('dflash_draft_quant_enabled'),
        'unset(ON) vs false must diverge: ' + JSON.stringify(d));
    // the pair the server signs only while quant is on must follow
    assert.ok(d.includes('dflash_draft_quant_weight_bits'), JSON.stringify(d));
    assert.deepStrictEqual(S.runtimeDiff(a, a).map(r => r.key), []);
});



/* ---- UP-18: capability gating + validation depth (classic parity) ---- */
test('UP-18(1): MoE offload x MTP follows the server verdict moe_offload_allows_mtp', () => {
    const mk = (allows) => S.buildState(
        base({ moe_expert_offload_supported: true, moe_offload_allows_mtp: allows }),
        { moe_expert_offload_enabled: true, mtp_enabled: true });
    const stYes = mk(true);
    assert.strictEqual(stYes.moe_offload_allows_mtp, true);
    assert.ok(!S.validate(stYes, base({ moe_offload_allows_mtp: true }))
        .some(e => /Lightning MTP/i.test(e)), 'allowed pairing must not error');
    const stNo = mk(false);
    assert.ok(S.validate(stNo, base()).some(e => /Lightning MTP on this model/i.test(e)),
        'disallowed pairing still errors');
    // VLM MTP / DFlash stay blocked with offload regardless of the flag
    const stVlm = S.buildState(base({ moe_expert_offload_supported: true,
        moe_offload_allows_mtp: true }),
        { moe_expert_offload_enabled: true, vlm_mtp_enabled: true });
    assert.ok(S.validate(stVlm, base()).some(e => /VLM MTP or DFlash/.test(e)));
});
test('UP-18(2): paroquant zeroes KV compression at load and blocks the family in validate', () => {
    const st = S.buildState(base({ is_paroquant: true, paroquant_reason: 'pq packed format' }),
        { turboquant_kv_enabled: true, turboquant_kv_scheme: 'affine4', turboquant_kv_bits: 8 });
    assert.strictEqual(st.turboquant_kv_enabled, false);
    assert.strictEqual(st.turboquant_kv_scheme, 'turboquant');
    assert.strictEqual(st.turboquant_kv_bits, 4);
    st.specprefill_enabled = true;
    const errs = S.validate(st, base({ is_paroquant: true }));
    assert.ok(errs.some(e => e === 'pq packed format'), 'server reason surfaces verbatim: ' + errs);
});
test('UP-18(4): index-cache frequency rides the classic 2..16 ladder', () => {
    const st = S.buildState(base(), { index_cache_freq: 40 });
    assert.ok(S.validate(st, base()).some(e => /between 2 and 16/.test(e)));
    const ok = S.buildState(base(), { index_cache_freq: 4 });
    assert.strictEqual(S.validate(ok, base()).length, 0);
});
test('UP-18(7): resident experts keep the classic 5..95 percent band', () => {
    const st = S.buildState(base({ moe_expert_offload_supported: true }),
        { moe_expert_offload_enabled: true, moe_expert_offload_resident_fraction: 0.02 });
    assert.ok(S.validate(st, base()).some(e => /between 5% and 95%/.test(e)));
});
test('UP-18(5): oQ A8 family includes qwen4_exp; the row honors the server verdict', () => {
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'qwen4_exp' })));
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'qwen3_6_moe' })));
    assert.ok(!S.isA8PrefillModel(base({ config_model_type: 'llama' })));
    assert.ok(!S.showsA8Prefill(base({ config_model_type: 'qwen4_exp' })),
        'family alone does NOT show the row (pre-M5 hardware)');
    assert.ok(S.showsA8Prefill(base({ config_model_type: 'qwen4_exp',
        a8_prefill_supported: true })));
    assert.ok(S.showsA8Prefill(base({ config_model_type: 'qwen3_5',
        settings: { a8_prefill_enabled: true } })), 'a saved-on keeps the row to allow off');
});
test('UP-18(4): DSA_MODEL_TYPES exported exactly like classic', () => {
    assert.deepStrictEqual([...S.DSA_MODEL_TYPES].sort(), ['deepseek_v32', 'glm_moe_dsa']);
});

/* ---- SYNC-1 fire 13 (upstream 18fe1c3 #4946): a8_prefill rename + widening ---- */
test('SYNC-1 f13: family is the classic exact/prefix rule incl. deepseek_v41', () => {
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'deepseek_v41' })),
        'DeepSeek V4.1 joined the routed-expert A8 family');
    assert.ok(!S.isA8PrefillModel(base({ config_model_type: 'deepseek_v4' })),
        'deepseek_v41 is an EXACT match, the prefix admits nothing else');
    assert.ok(!S.isA8PrefillModel(base({ config_model_type: 'qwen4' })),
        'qwen4_exp is an EXACT match (classic comment: unvalidated checkpoints)');
});
test('SYNC-1 f13: buildPayload speaks the new keys only — no qwen35_oq_a8 leak', () => {
    // SYNC-1 fire 18: the row needs the server's INT8 verdict to render, and
    // buildPayload writes the pair only when it does.
    const m8 = base({ a8_prefill_supported: true });
    const p = S.buildPayload(Object.assign(
        S.buildState(m8, { a8_prefill_enabled: true, a8_prefill_min_tokens: 256 }),
        { model_alias: 'x' }), m8);
    assert.strictEqual(p.a8_prefill_enabled, true);
    assert.strictEqual(p.a8_prefill_min_tokens, 256);
    assert.ok(!('qwen35_oq_a8_enabled' in p) && !('qwen35_oq_a8_min_tokens' in p),
        'retired names would 422 at extra=forbid tip');
});
test('SYNC-1 f13: signature + reload keys renamed with the payload', () => {
    const sig = S.runtimeSignature(
        { a8_prefill_enabled: true, a8_prefill_min_tokens: 128 }, base());
    assert.strictEqual(String(sig.a8_prefill_enabled), 'true');
    assert.strictEqual(String(sig.a8_prefill_min_tokens), '128');
    assert.ok(S.RUNTIME_SETTING_KEYS.has('a8_prefill_enabled')
        && S.RUNTIME_SETTING_KEYS.has('a8_prefill_min_tokens'));
    assert.ok(![...S.RUNTIME_SETTING_KEYS].some(k => k.startsWith('qwen35_oq_a8')));
});
test('SYNC-1 f13: validate mirrors the tip A8 messages', () => {
    const m8 = base({ a8_prefill_supported: true });   // fire 18: row gate
    const errs = S.validate(S.buildState(m8,
        { a8_prefill_enabled: true, qwen35_ane_prefill_enabled: true }), m8);
    assert.ok(errs.some(e => /ANE prefill and INT8 activation prefill/.test(e)));
    const errs2 = S.validate(S.buildState(m8,
        { a8_prefill_enabled: true, a8_prefill_min_tokens: 0 }), m8);
    assert.ok(errs2.some(e => e === 'A8 minimum prompt tokens must be a positive integer.'),
        'tip reworded oQ A8 -> A8 (js.error.oq_a8_min_tokens_positive EN value)');
});

/* ---- SYNC-1 fire 18 (upstream f6897ff #5065): Prefill Accelerator + the
   a8/CED tri-state. Both booleans became Optional[bool] = None and classic
   moved them out of its always-sent payload. CED keeps UNSET = ON; SYNC-1
   run 21 (upstream faafcf15 #5155) FLIPPED A8: UNSET now means OFF ("A8
   prefill only when it was saved on: it changes numerics"). ---- */
test('f21 (run 21): unset a8_prefill_enabled reads as OFF, saved true is the only on', () => {
    const m8 = base({ a8_prefill_supported: true });
    assert.strictEqual(S.buildState(m8, {}).a8_prefill_enabled, false,
        'unset = off (model_settings.a8_prefill_on, flipped by #5155)');
    assert.strictEqual(S.buildState(m8, { a8_prefill_enabled: true }).a8_prefill_enabled, true,
        'a saved true is the only thing that turns it on');
    assert.strictEqual(S.buildState(m8, { a8_prefill_enabled: false }).a8_prefill_enabled, false);
    // the old unset-yields-to-ANE rule is GONE: ANE no longer implies A8 on
    assert.strictEqual(S.buildState(m8, { qwen35_ane_prefill_enabled: true }).a8_prefill_enabled, false);
    assert.strictEqual(S.a8PrefillOn({}), false);
    assert.strictEqual(S.a8PrefillOn({ qwen35_ane_prefill_enabled: true }), false);
    assert.strictEqual(S.a8PrefillOn({ a8_prefill_enabled: false, qwen35_ane_prefill_enabled: true }), false);
    assert.strictEqual(S.a8PrefillOn({ a8_prefill_enabled: true }), true);
});
test('f21 (run 21): MiniMax M3/M3.1 join the exact-match A8 family', () => {
    // upstream 1ed39eb #5083 (classic isA8PrefillModel + oq_a8_model_supported)
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'minimax_m3' })));
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'minimax-m3-vl' })),
        'dashes normalize like every other family name');
    assert.ok(!S.isA8PrefillModel(base({ config_model_type: 'minimax_m3_vl2' })),
        'exact matches admit nothing else (unvalidated checkpoints)');
    assert.ok(S.showsA8Prefill(base({ config_model_type: 'minimax_m3',
        a8_prefill_supported: true })),
        'the row renders for MiniMax on INT8 hardware');
    // unset on a supported MiniMax reads off in state, payload and signature
    const mm = base({ config_model_type: 'minimax_m3', a8_prefill_supported: true });
    const st = S.buildState(mm, {});
    assert.strictEqual(st.a8_prefill_enabled, false);
    assert.strictEqual(S.buildPayload(st, mm).a8_prefill_enabled, false,
        'classic sends !!state on a shown row - an untouched model saves off');
    const sig = S.runtimeSignature({ a8_prefill_enabled: false }, base());
    assert.strictEqual(String(sig.a8_prefill_enabled), 'false');
});
test('run 48: qwen4_moe joins the exact-match A8 family', () => {
    // upstream e3d241c7 #5921 (classic dashboard.js:3478-3481 +
    // model_settings._A8_EXACT_MODEL_TYPES)
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'qwen4_moe' })));
    assert.ok(S.isA8PrefillModel(base({ config_model_type: 'Qwen4-MoE' })),
        'dashes/case normalize like every other family name');
    assert.ok(!S.isA8PrefillModel(base({ config_model_type: 'qwen4_moe_text' })),
        'exact matches admit nothing else (unvalidated checkpoints)');
    assert.ok(!S.isA8PrefillModel(base({ config_model_type: 'qwen4' })),
        'the bare family prefix stays out, as before');
});
test('run 96: agnes_moe joins the YaRN families (QWEN4_MOE_MODEL_TYPES split)', () => {
    // upstream c0376fef5 #7449/#7459: QWEN4_EXP_MODEL_TYPES is now
    // QWEN4_MOE_MODEL_TYPES | {qwen4_exp, agnes_pro}, and qwen35_yarn.py
    // builds YARN_MODEL_TYPES from it.
    assert.ok(S.yarnFamily(base({ config_model_type: 'agnes_moe' })));
    assert.ok(S.yarnFamily(base({ config_model_type: 'Agnes-MoE' })));
    assert.strictEqual(S.yarnFactor(base({ config_model_type: 'agnes_moe',
        model_context_length: 4096 }), 8192), 2);
    assert.strictEqual(S.yarnFactor(base({ config_model_type: 'agnes_pro',
        model_context_length: 4096 }), 8192), 2);
    assert.strictEqual(S.yarnFactor(base({ config_model_type: 'llama' }), 8192), null);
});
test('run 96: Glimmer INT8 attention is signature material while A8 is on', () => {
    // upstream 0cee3a17a #7366 (engine_pool.py:1499 +
    // model_settings.glimmer_int8_attention_on)
    const gl = base({ config_model_type: 'muse_glimmer' });
    const sig = (pay, m) => S.runtimeSignature(pay, m);
    assert.strictEqual(String(sig({ a8_prefill_enabled: true }, gl)
        .glimmer_int8_attention), 'true');
    // the fp16 recast, the turboquant KV and a prefill-helper node each take
    // the local BF16 path away, so the derived flag reads false
    for (const k of ['activation_fp16_enabled', 'turboquant_kv_enabled'])
        assert.strictEqual(String(sig({ a8_prefill_enabled: true, [k]: true }, gl)
            .glimmer_int8_attention), 'false', k);
    assert.strictEqual(String(sig({ a8_prefill_enabled: true,
        prefill_helper_node_id: 'n1' }, gl).glimmer_int8_attention), 'false');
    // A8 off, or another family: the key is absent entirely
    assert.ok(!('glimmer_int8_attention'
        in sig({ a8_prefill_enabled: false }, gl)));
    assert.ok(!('glimmer_int8_attention'
        in sig({ a8_prefill_enabled: true }, base())));
});
test('f18: unset deepseek_v41_ced_prefill_enabled reads as ON', () => {
    const v41 = base({ config_model_type: 'deepseek_v41' });
    assert.strictEqual(S.buildState(v41, {}).deepseek_v41_ced_prefill_enabled, true);
    assert.strictEqual(S.buildState(v41, { deepseek_v41_ced_prefill_enabled: false })
        .deepseek_v41_ced_prefill_enabled, false);
    assert.strictEqual(S.cedPrefillOn({}), true);
    assert.strictEqual(S.cedPrefillOn({ deepseek_v41_ced_prefill_enabled: null }), true);
    assert.strictEqual(S.cedPrefillOn({ deepseek_v41_ced_prefill_enabled: false }), false);
});
test('f18: CED + A8 keys leave the payload when their row is hidden', () => {
    // A non-DeepSeek model: classic never renders the CED row, so it never
    // sends the key — the stored value stays UNSET (= on for CED).
    const p = S.buildPayload(S.buildState(base(), {}), base());
    assert.ok(!('deepseek_v41_ced_prefill_enabled' in p),
        'an untouched model must not be saved with CED off');
    // A machine without INT8 units and no helper Mac: the A8 row never
    // renders, so the key stays out (classic: "a hidden setting stays
    // unset"). Run 21: an UNSET A8 now means OFF on the server anyway.
    assert.ok(!('a8_prefill_enabled' in p) && !('a8_prefill_min_tokens' in p),
        'hidden A8 row never sends the key');
    // The row shows for the family on INT8 hardware, and for a paired helper.
    const onInt8 = base({ a8_prefill_supported: true });
    assert.strictEqual(S.buildPayload(S.buildState(onInt8, {}), onInt8)
        .a8_prefill_enabled, false,
        'shown row + unset saves off (f21: unset means OFF since #5155)');
    const withHelper = Object.assign(S.buildState(base(), {}),
        { prefill_helper_node_id: 'node-2' });
    assert.strictEqual('a8_prefill_enabled' in S.buildPayload(withHelper, base()), true,
        'a Prefill Accelerator Mac is INT8 hardware for its own layers');
    const v41 = base({ config_model_type: 'deepseek_v41' });
    assert.strictEqual(S.buildPayload(S.buildState(v41, {}), v41)
        .deepseek_v41_ced_prefill_enabled, true);
});
test('f18: prefill_helper pair round-trips so an Uplift save never clears it', () => {
    const m = base({ prefill_helper_supported: true });
    const st = S.buildState(m, { prefill_helper_node_id: 'node-7',
                                 prefill_helper_layers: 12 });
    assert.strictEqual(st.prefill_helper_node_id, 'node-7');
    assert.strictEqual(st.prefill_helper_layers, '12',
        'classic keeps the select as a STRING in state');
    const p = S.buildPayload(st, m);
    assert.strictEqual(p.prefill_helper_node_id, 'node-7');
    assert.strictEqual(p.prefill_helper_layers, 12, 'payload sends an INT');
    // no helper chosen -> both null, layers never an int on its own
    const off = S.buildPayload(S.buildState(m, { prefill_helper_layers: '8' }), m);
    assert.strictEqual(off.prefill_helper_node_id, null);
    assert.strictEqual(off.prefill_helper_layers, null);
    // an older keg (no fields in the live schema) must not see the keys at all
    const stripped = S.adaptToServerPayload(p, new Set(['a8_prefill_enabled']));
    assert.ok(!('prefill_helper_node_id' in stripped) && !('prefill_helper_layers' in stripped),
        'extra=forbid on a pre-#5065 keg would 422 the save');
    const kept = S.adaptToServerPayload(p, new Set(['prefill_helper_node_id',
        'prefill_helper_layers']));
    assert.strictEqual(kept.prefill_helper_node_id, 'node-7');
});
test('assistant_prefill round-trips verbatim and drops on a keg without it', () => {
    const m = base();
    const seed = '[THINK]Plan first.\n\nNew facts:\n';
    const st = S.buildState(m, { assistant_prefill: seed });
    assert.strictEqual(st.assistant_prefill, seed);
    const p = S.buildPayload(st, m);
    assert.strictEqual(p.assistant_prefill, seed, 'no trim: the newline is part of it');
    assert.strictEqual(S.buildPayload(S.buildState(m, {}), m).assistant_prefill, null,
        'empty clears the stored prefill');
    const stripped = S.adaptToServerPayload(p, new Set(['a8_prefill_enabled']));
    assert.ok(!('assistant_prefill' in stripped),
        'extra=forbid on a keg without the build patch would 422 the save');
    const kept = S.adaptToServerPayload(p, new Set(['assistant_prefill']));
    assert.strictEqual(kept.assistant_prefill, seed);
    assert.ok(S.TYPE_ONLY_KEYS.has('assistant_prefill'));
});
test('f18: prefill_helper is NOT reload material and IS type-strip material', () => {
    // routes.py applies it through engine.configure_prefill_helper() — "Applied
    // without reloading the model", so a RELOAD badge here would be a lie.
    assert.ok(!S.RUNTIME_SETTING_KEYS.has('prefill_helper_node_id')
              && !S.RUNTIME_SETTING_KEYS.has('prefill_helper_layers'));
    assert.ok(!('prefill_helper_node_id' in S.runtimeSignature(
        S.buildPayload(S.buildState(base({ prefill_helper_supported: true }),
            { prefill_helper_node_id: 'n1', prefill_helper_layers: '4' }),
            base({ prefill_helper_supported: true })), base())));
    // classic renders the block in ms-acceleration, behind the llm/vlm gate
    assert.ok(S.TYPE_ONLY_KEYS.has('prefill_helper_node_id')
              && S.TYPE_ONLY_KEYS.has('prefill_helper_layers'));
    const emb = base();
    const p = S.buildPayload(Object.assign(S.buildState(emb, {}),
        { model_type_override: 'embedding',
          prefill_helper_node_id: 'n1', prefill_helper_layers: '4' }), emb);
    assert.ok(!('prefill_helper_node_id' in p) && !('prefill_helper_layers' in p),
        'a flip to a non-LLM engine must not re-apply the accelerator');
});
test('f18: a diffusion save never writes a8_prefill_enabled false', () => {
    const d = base({ config_model_type: 'diffusion_gemma' });
    const p = S.buildPayload(S.buildState(d, {}), d);
    assert.ok(!('a8_prefill_enabled' in p),
        'the old zeroing line would save an OFF the server keeps unset');
});

/* ---- SYNC-1 run 29 (upstream f50cd819 #5449): lora_adapter mirror.
   The field is a plain Optional[str] path (model_settings.py:606) that
   classic sends in the always-sent payload base, clears for a diffusion
   model, and refuses in combination with six settings
   (model_settings._LORA_CONFLICTS). engine_pool adds it to the runtime
   signature UNCONDITIONALLY (engine_pool.py:1495). ---- */
test('lora: buildState reads the stored adapter path', () => {
    assert.strictEqual(S.buildState(base(), {}).lora_adapter, '');
    const st = S.buildState(base(), { lora_adapter: '/models/MyRepo/adapter' });
    assert.strictEqual(st.lora_adapter, '/models/MyRepo/adapter');
});
test('lora: a diffusion model reads and saves no adapter', () => {
    const d = base({ config_model_type: 'diffusion_gemma' });
    // classic:2358 forces '' for diffusion even when a value is stored
    assert.strictEqual(S.buildState(d, { lora_adapter: '/a/b' }).lora_adapter, '');
    const p = S.buildPayload(S.buildState(d, { lora_adapter: '/a/b' }), d);
    assert.strictEqual(p.lora_adapter, null);
});
test('lora: buildPayload sends the path and an empty pick clears it', () => {
    const on = S.buildPayload(S.buildState(base(), { lora_adapter: '/a/b' }), base());
    assert.strictEqual(on.lora_adapter, '/a/b');
    const off = S.buildPayload(S.buildState(base(), {}), base());
    assert.strictEqual(off.lora_adapter, null,
        'classic puts the key in the always-sent base, so None must clear a stored adapter');
});
test('lora: validate mirrors the six server conflicts in server order', () => {
    const conflicts = [
        ['dflash_enabled', 'DFlash'],
        ['vlm_mtp_enabled', 'VLM MTP'],
        ['qwen35_ane_prefill_enabled', 'ANE prefill'],
        ['moe_expert_offload_enabled', 'MoE expert offload'],
        ['prefill_helper_node_id', 'a Prefill Accelerator'],
        ['external_engine', 'an external engine'],
    ];
    for (const [key, label] of conflicts) {
        // buildState only carries an ON switch the server DTO vouches for
        // (modelspec.js:366), so the MoE case needs the support flag.
        const m = base(key === 'moe_expert_offload_enabled'
            ? { moe_expert_offload_supported: true } : {});
        const st = S.buildState(m, { lora_adapter: '/a/b', [key]: key === 'prefill_helper_node_id' ? 'node' : true });
        const errs = S.validate(st, m);
        assert.strictEqual(errs.length, 1, key + ' -> ' + errs.join('|'));
        assert.strictEqual(errs[0], 'A LoRA adapter cannot be combined with ' + label + '.');
    }
    // the server names the FIRST conflict only; no adapter, no conflict
    const both = S.buildState(base(), { lora_adapter: '/a/b',
        dflash_enabled: true, vlm_mtp_enabled: true });
    assert.deepStrictEqual(
        ok(both).filter(e => /LoRA adapter cannot be combined/.test(e)),
        ['A LoRA adapter cannot be combined with DFlash.'],
        'DFlash comes first in _LORA_CONFLICTS, so it is the one named, once');
    const clean = S.buildState(base(), { dflash_enabled: true });
    assert.deepStrictEqual(ok(clean), [], 'a conflicting feature alone stays legal');
});
test('lora: the adapter is engine-load (RELOAD) material, not a live knob', () => {
    assert.ok(S.RUNTIME_SETTING_KEYS.has('lora_adapter'));
    const a = S.runtimeSignature(S.buildPayload(S.buildState(base(), {}), base()), base());
    const b = S.runtimeSignature(
        S.buildPayload(S.buildState(base(), { lora_adapter: '/a/b' }), base()), base());
    assert.notStrictEqual(a.lora_adapter, b.lora_adapter,
        'picking an adapter changes the server runtime signature');
    assert.deepStrictEqual(S.runtimeDiff(b, a, base()).map(r => r.key),
        ['lora_adapter'], 'the CHANGES rail names the adapter row');
});
test('lora: classic hides the row for diffusion only, so a type flip keeps it', () => {
    assert.ok(S.DIFFUSION_UNSUPPORTED_PROFILE_FIELDS.has('lora_adapter'));
    assert.ok(!S.TYPE_ONLY_KEYS.has('lora_adapter'),
        'classic renders the row outside the llm/vlm gate (x-show is !is_diffusion_model)');
    const emb = base({ model_type: 'embedding' });
    const p = S.buildPayload(Object.assign(S.buildState(emb, { lora_adapter: '/a/b' }),
        { model_type_override: 'embedding' }), emb);
    assert.strictEqual(p.lora_adapter, '/a/b');
});


/* SYNC-1 run 91 (upstream 271ff8779 #7312): the per-model request limit.
   Classic reads it with `?? null` into the form and sends it always with
   `|| null`, so an empty box means the global scheduler limit. The row sits
   behind ms_llm_non_diffusion AND !effectiveExternalEngine(), and the server
   does NOT sign the key in _engine_runtime_signature. */
test('run91: buildState/buildPayload carry max_concurrent_requests like classic', () => {
    const st = S.buildState(base(), { max_concurrent_requests: 4 });
    assert.strictEqual(st.max_concurrent_requests, 4);
    assert.strictEqual(S.buildPayload(st, base()).max_concurrent_requests, 4);
    const blank = S.buildState(base(), {});
    assert.strictEqual(blank.max_concurrent_requests, null, 'absent stores as null');
    assert.strictEqual(S.buildPayload(blank, base()).max_concurrent_requests, null,
        'empty box sends null = the global limit');
    const zero = S.buildState(base(), { max_concurrent_requests: 0 });
    assert.strictEqual(S.buildPayload(zero, base()).max_concurrent_requests, null,
        '0 folds to null like classic\'s || null');
});
test('run91: a type flip strips max_concurrent_requests', () => {
    assert.ok(S.TYPE_ONLY_KEYS.has('max_concurrent_requests'),
        'classic hides the row behind ms_llm_non_diffusion');
    const p = S.buildPayload(
        S.buildState(base(), { max_concurrent_requests: 3, model_type_override: 'embedding' }),
        base());
    assert.ok(!('max_concurrent_requests' in p), 'key survived non-llm strip');
});
test('run91: validate rejects a limit below 1 and passes a clean one', () => {
    const bad = S.buildState(base(), { max_concurrent_requests: 0 });
    assert.match(ok(bad).join('|'), /Max Concurrent Requests must be an integer of at least 1\./);
    const good = S.buildState(base(), { max_concurrent_requests: 2 });
    assert.ok(!ok(good).some(e => /Max Concurrent Requests/.test(e)), 'a clean limit passes');
    const empty = S.buildState(base(), {});
    assert.ok(!ok(empty).some(e => /Max Concurrent Requests/.test(e)),
        'an empty box claims nothing');
});
test('run91: the empty box shows the global scheduler limit as its fallback', () => {
    const gs = { scheduler: { max_concurrent_requests: 8 } };
    assert.deepStrictEqual(S.effDefault('max_concurrent_requests', base(), gs),
        { kind: 'global_default', value: 8 });
    assert.strictEqual(S.effDefault('max_concurrent_requests', base(), {}), null,
        'no global limit: claim nothing');
});
test('run91: the server does not sign the limit, so it stays out of the signature', () => {
    assert.ok(!S.RUNTIME_SETTING_KEYS.has('max_concurrent_requests'));
    const a = S.runtimeSignature(
        S.buildPayload(S.buildState(base(), { max_concurrent_requests: 1 }), base()), base());
    const b = S.runtimeSignature(
        S.buildPayload(S.buildState(base(), { max_concurrent_requests: 9 }), base()), base());
    assert.deepStrictEqual(S.runtimeDiff(b, a, base()), [],
        'the limit applies live, so a change must not raise the RELOAD badge');
});
