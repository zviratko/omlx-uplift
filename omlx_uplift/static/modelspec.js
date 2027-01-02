/* Uplift model-settings specification — a faithful client reimplementation of
   the classic dashboard's model settings editor (dashboard.js +
   _modal_model_settings.html) and the server schema (model_settings.py,
   model_profiles.py, admin/routes.py update_model_settings).

   Kept UI-free (pure data + validation) so it is unit-testable under Node.
   Field names, option lists, defaults, visibility rules, cross-field
   validation and the exact PUT payload shape mirror the originals; when the
   server schema changes, update this file AND its twin checks in
   tests/uplift.test.cjs. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory();
    else root.UpliftModelSpec = factory();
})(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    /* ---- constants copied from the originals ---- */
    const DIFFUSION_CONFIG_MODEL_TYPES = new Set(['diffusion_gemma']);
    const DIFFUSION_UNSUPPORTED_PROFILE_FIELDS = new Set([
        'top_p', 'top_k', 'min_p', 'repetition_penalty', 'presence_penalty',
        'force_sampling', 'enable_thinking', 'preserve_thinking',
        'cache_reasoning_output',
        'thinking_budget_enabled', 'thinking_budget_tokens', 'reasoning_parser',
        'guided_grammar_enabled', 'guided_grammar', 'max_tool_result_tokens',
        'index_cache_freq', 'turboquant_kv_enabled', 'turboquant_kv_scheme',
        'turboquant_kv_bits',
        'turboquant_skip_last', 'qwen35_ane_prefill_enabled',
        'qwen35_ane_prefill_sequence_length',
        'qwen35_ane_prefill_tail_padding_min_tokens', 'qwen35_ane_prefill_fraction',
        'qwen35_ane_prefill_fused_down',
        // SYNC-1 run 59 (upstream 8599069c #6414): causal 2-chunk ANE pipeline
        // trio, qwen-family material like its fused_down neighbour.
        'qwen35_ane_prefill_causal_pipeline', 'qwen35_ane_prefill_attn_mlp_fraction',
        'qwen35_ane_prefill_attn_q_gate', 'qwen35_ane_prefill_max_layers',
        'qwen35_ane_prefill_dual_ane', 'qwen35_ane_prefill_gdn',
        'qwen35_ane_prefill_gdn_fraction', 'qwen35_ane_prefill_gdn_max_layers',
        'qwen35_ane_prefill_cpu_enabled', 'qwen35_ane_prefill_cpu_fraction',
        'qwen35_ane_prefill_cpu_down_fraction', 'qwen35_ane_prefill_cpu_gdn_fraction',
        'qwen35_ane_prefill_cpu_threads', 'qwen35_ane_prefill_cpu_shared_resource',
        'moe_expert_offload_enabled', 'moe_expert_offload_resident_fraction',
        'a8_prefill_enabled', 'a8_prefill_min_tokens',
        'external_engine',
        // SYNC-1 run 34 (upstream 69abd86f #5562): the native per-alias
        // SpecPrefill split replaces our specprefill-profile patch — classic
        // lists the whole family here (dashboard.js:54-58); spec-decode is
        // inert on the diffusion lane.
        'specprefill_enabled', 'specprefill_draft_model',
        'specprefill_keep_pct', 'specprefill_threshold',
        // SYNC-1 (upstream 7a4ea39): the dflash cache/context knobs are gone
        // from ModelSettingsRequest (extra='forbid'); only these survive.
        'dflash_enabled', 'dflash_draft_model',
        'dflash_draft_quant_enabled', 'dflash_draft_quant_weight_bits',
        'dflash_draft_quant_group_size', 'dflash_draft_window_size',
        'dflash_block_size', 'dflash_verify_mode', 'mtp_enabled', 'mtp_adaptive_max_depth',
        'mtp_fixed_depth', 'qwen35_ane_prefill_shared_fraction',
        'vlm_mtp_enabled', 'vlm_mtp_draft_model', 'vlm_mtp_draft_block_size',
        // SYNC-1 run 29 (upstream f50cd819 #5449): classic lists the adapter
        // with the rest of the diffusion-unsupported family (dashboard.js:73)
        // and the server nulls it in _sanitize_diffusion_settings_dict.
        'lora_adapter',
    ]);
    const DIFFUSION_UNSUPPORTED_CT_KWARGS = new Set([
        'enable_thinking', 'reasoning_effort', 'preserve_thinking',
    ]);
    const REASONING_EFFORT_PRESETS = new Set(['low', 'medium', 'high', 'xhigh', 'max']);
    const MODEL_TYPE_OPTIONS = ['llm', 'vlm', 'embedding', 'reranker',
                                'audio_stt', 'audio_tts', 'audio_sts',
                                'decision'];
    const VLM_MTP_DRAFTER_CONFIG_MODEL_TYPES = new Set([
        'gemma4_assistant', 'gemma4_unified_assistant', 'qwen3_5_mtp',
    ]);
    const SAMPLING_TYPES = new Set(['llm', 'vlm']);
    const GiB = 1024 ** 3;

    /* ---- MT-1: model-type family (parity with classic's four
       `!selectedModel?.model_type || model_type === 'llm' || 'vlm'` gates
       in _modal_model_settings.html). Non-LLM engines (embedding, reranker,
       audio_stt/tts/sts, decision) run a different API surface: sampling,
       thinking, grammar, spec-decode and chat-template kwargs do not exist
       there, so classic hides them. The gate tests the EFFECTIVE type —
       engine_pool.apply_settings_overrides rewrites entry.model_type from
       model_type_override before any engine is chosen — so a live override
       flip in the editor must re-shape the form exactly like a real type. ---- */
    function llmLike(m) {
        const t = normType((m && (m.model_type_override || m.model_type)) || '');
        return t === '' || SAMPLING_TYPES.has(t);
    }
    /* Payload keys classic hides behind the llm/vlm gate — everything in
       its Advanced column plus the ctx/max-tokens/temperature rows. The
       editor must not let a flip save these to a non-LLM model.
       NOT included: model_alias, model_type_override, reasoning_parser and
       ttl_seconds — classic renders those for every type (Row 1 + TTL). */
    const TYPE_ONLY_KEYS = new Set([
        'max_context_window', 'max_tokens', 'temperature', 'top_p', 'top_k',
        'repetition_penalty', 'min_p', 'presence_penalty', 'force_sampling',
        'enable_thinking', 'thinking_budget_enabled',
        'thinking_budget_tokens', 'cache_reasoning_output',
        // SYNC-1 (upstream d59d797 #4855 + 95e0fd6 #4819): GPU power cap and
        // the fp16 recast rows join the classic Advanced column — the whole
        // column sits behind the llm/vlm gate, so the type flip must strip
        // them like its neighbours.
        'gpu_power_limit_w', 'activation_fp16_enabled',
        'guided_grammar_enabled', 'guided_grammar',
        'assistant_prefill',
        'max_tool_result_tokens', 'chat_template_kwargs', 'forced_ct_kwargs',
        'trust_remote_code', 'index_cache_freq', 'turboquant_kv_enabled',
        'turboquant_kv_scheme', 'turboquant_kv_bits', 'moe_expert_offload_enabled',
        'moe_expert_offload_resident_fraction', 'qwen4_ple_ssd_offload',
        'deepseek_v41_ced_prefill_enabled', 'deepseek_v41_engram_ssd_offload',
        // SYNC-1 run 32 (upstream b43daeb0 #5475): Hy4 Flash Engram offload -
        // family material like its DeepSeek twin.
        'hy4_engram_ssd_offload',
        // SYNC-1 run 66 (upstream a41aff67 #6581): Mistral 5 vision-encoder
        // skip - the row sits in the same memory-saving ladder, behind the
        // llm/vlm gate, so a type flip must strip it like its neighbours.
        'skip_vision_encoder',
        'a8_prefill_enabled', 'a8_prefill_min_tokens',
        // SYNC-1 fire 18 (upstream f6897ff #5065): the Prefill Accelerator
        // block lives in classic's ms-acceleration section, behind the same
        // llm/vlm gate as its A8 neighbour.
        'prefill_helper_node_id', 'prefill_helper_layers',
        'external_engine',
        'specprefill_enabled', 'specprefill_draft_model', 'specprefill_keep_pct',
        // SYNC-1 (upstream 7a4ea39): surviving dflash family only.
        // SYNC-1 run 34: the auto-activation field died with the retired
        // specprefill-profile patch — #5562 activates per alias natively.
        'specprefill_threshold',
        'dflash_enabled', 'dflash_draft_model',
        'dflash_draft_quant_enabled', 'dflash_draft_quant_weight_bits',
        'dflash_draft_quant_group_size', 'dflash_draft_window_size',
        'dflash_block_size', 'dflash_verify_mode', 'mtp_enabled',
        'mtp_adaptive_max_depth', 'mtp_fixed_depth', 'vlm_mtp_enabled',
        'vlm_mtp_draft_model', 'vlm_mtp_draft_block_size',
        'qwen35_ane_prefill_enabled', 'qwen35_ane_prefill_sequence_length',
        'qwen35_ane_prefill_tail_padding_min_tokens', 'qwen35_ane_prefill_fraction',
        'qwen35_ane_prefill_shared_fraction', 'qwen35_ane_prefill_fused_down',
        // SYNC-1 run 59 (upstream 8599069c #6414): classic's type-flip reset
        // pins the causal pipeline trio alongside fused_down.
        'qwen35_ane_prefill_causal_pipeline', 'qwen35_ane_prefill_attn_mlp_fraction',
        'qwen35_ane_prefill_attn_q_gate',
        'qwen35_ane_prefill_max_layers', 'qwen35_ane_prefill_dual_ane',
        'qwen35_ane_prefill_gdn', 'qwen35_ane_prefill_gdn_fraction',
        'qwen35_ane_prefill_gdn_max_layers', 'qwen35_ane_prefill_cpu_enabled',
        'qwen35_ane_prefill_cpu_fraction', 'qwen35_ane_prefill_cpu_down_fraction',
        'qwen35_ane_prefill_cpu_gdn_fraction', 'qwen35_ane_prefill_cpu_threads',
        'qwen35_ane_prefill_cpu_shared_resource',
        // SYNC-1 run 38 (upstream 6ff0b269 #5640): the LoopCD block lives in
        // classic's ms-experimental section, which sits behind the same
        // llm/vlm non-diffusion gate as its Index Cache neighbour
        // (_modal_model_settings.html:1418) - so a type flip strips the pair.
        'loopcd_enabled', 'loopcd_skip_thinking',
        // SYNC-1 run 91 (upstream 271ff8779 #7312): the per-model request
        // limit row sits behind classic's ms_llm_non_diffusion gate right
        // under TTL, so a type flip strips it like its neighbours.
        'max_concurrent_requests',
    ]);
    /* UP-54 (upstream 153aaee #4826; the embedding twin predates it):
       classic's ms-basic rows the context window for EMBEDDING and
       RERANKER engines too (outside the llm/vlm gate) — for those two
       families the key is legitimate on the PUT, not a stale LLM remnant. */
    const CTX_WINDOW_TYPES = new Set(['embedding', 'reranker']);
    /* Hidden-family masters whose non-default stored values survive a flip
       to a non-LLM type (the classic PUT merges — omitted fields are not
       cleared). stickyForType lists the ones actually ON; the editor warns. */
    function stickyForType(settings) {
        // stored settings dict (server shape) -> hidden-family masters that
        // are actually ON (a knob alone is noise — its master names the
        // feature). These keys survive a type flip: the PUT merges.
        const s = settings || {};
        const on = v => v === true;
        const out = [];
        if (on(s.trust_remote_code)) out.push('trust_remote_code');
        if (on(s.enable_thinking)) out.push('enable_thinking');
        if (on(s.thinking_budget_enabled)) out.push('thinking_budget_enabled');
        if (on(s.cache_reasoning_output)) out.push('cache_reasoning_output');
        if (on(s.guided_grammar_enabled) || s.guided_grammar) out.push('guided_grammar');
        if (s.assistant_prefill) out.push('assistant_prefill');
        if (on(s.turboquant_kv_enabled)) out.push('turboquant_kv_enabled');
        if (on(s.mtp_enabled)) out.push('mtp_enabled');
        if (on(s.vlm_mtp_enabled)) out.push('vlm_mtp_enabled');
        if (on(s.specprefill_enabled)) out.push('specprefill_enabled');
        if (on(s.dflash_enabled)) out.push('dflash_enabled');
        if (on(s.qwen35_ane_prefill_enabled)) out.push('qwen35_ane_prefill_enabled');
        if (on(s.a8_prefill_enabled)) out.push('a8_prefill_enabled');
        if (on(s.moe_expert_offload_enabled)) out.push('moe_expert_offload_enabled');
        if (on(s.qwen4_ple_ssd_offload)) out.push('qwen4_ple_ssd_offload');
        if (on(s.deepseek_v41_ced_prefill_enabled)) out.push('deepseek_v41_ced_prefill_enabled');
        if (on(s.deepseek_v41_engram_ssd_offload)) out.push('deepseek_v41_engram_ssd_offload');
        if (on(s.hy4_engram_ssd_offload)) out.push('hy4_engram_ssd_offload');
        // SYNC-1 run 38 (upstream 6ff0b269 #5640): the server's LoopCD gate
        // reads the CHECKPOINT's config_model_type, not the family override
        // (admin/routes.py:3629), so an inkling2_loop checkpoint flipped to a
        // non-generation family keeps decoding through LoopCD while the editor
        // hides the row. Name it, exactly like the other sticky masters.
        if (on(s.loopcd_enabled)) out.push('loopcd_enabled');
        if (s.chat_template_kwargs && Object.keys(s.chat_template_kwargs).length)
            out.push('chat_template_kwargs');
        return out;
    }

    const normType = t => String(t || '').toLowerCase().replace(/-/g, '_');
    const isDiffusion = m => DIFFUSION_CONFIG_MODEL_TYPES.has(normType(m && m.config_model_type));
    // UP-18 (5) + SYNC-1 fire 13 (upstream 18fe1c3 #4946) + run 21
    // (upstream 1ed39eb #5083) + run 48 (upstream e3d241c7 #5921) + run 70
    // (upstream 7a8535f7 #6672) + run 81 (upstream a20a43945 #6917): the
    // classic family (dashboard.js isA8PrefillModel) - routed-expert A8
    // lives on the exact-match validated families (qwen4_exp, qwen4_moe,
    // deepseek_v41, minimax_m3, minimax_m3_vl, muse_glimmer,
    // mistral_large5), not only the qwen3_5/6/8 prefixes.
    const isA8PrefillModel = m => {
        const t = normType(m && m.config_model_type);
        return ['qwen4_exp', 'qwen4_moe', 'deepseek_v41', 'minimax_m3',
                'minimax_m3_vl', 'muse_glimmer', 'mistral_large5']
            .includes(t)
            || ['qwen3_5', 'qwen3_6', 'qwen3_8'].some(p => t.startsWith(p));
    };
    /* SYNC-1 fire 18 (upstream f6897ff #5065): a8_prefill_enabled and
       deepseek_v41_ced_prefill_enabled became TRI-STATE (Optional[bool] =
       None). SYNC-1 run 21 (upstream faafcf15 #5155) FLIPPED the A8 rule:
       unset now means OFF ('A8 prefill only when it was saved on: it
       changes numerics'); CED keeps unset = ON. model_settings.py
       a8_prefill_on / ced_prefill_on are the two rules; mirror them
       verbatim or every RELOAD badge and every payload fold reads wrong. */
    const a8PrefillOn = d => !!(d && d.a8_prefill_enabled);
    const cedPrefillOn = d => !d || d.deepseek_v41_ced_prefill_enabled !== false;
    // UP-18 (5) + SYNC-1 fire 18: classic showsA8Prefill — the kernels need
    // native INT8 tensor ops (M5-series or newer, server verdict
    // a8_prefill_supported); a saved "on" keeps the row so it can be turned
    // off; and a paired Prefill Accelerator Mac IS INT8 hardware for the
    // layers it runs, so the row shows for it too (ms.prefill_helper_node_id).
    const showsA8Prefill = (m, ms) => isA8PrefillModel(m)
        && (m && m.a8_prefill_supported === true
            || !!((m && m.settings) && m.settings.a8_prefill_enabled === true)
            || !!((ms && ms.prefill_helper_node_id)
                  || (m && m.settings && m.settings.prefill_helper_node_id)));
    // UP-18 (4): classic DSA_MODEL_TYPES — the Index Cache row exists only
    // for sparse-attention models (DeepSeek V3.2 / GLM DSA).
    const DSA_MODEL_TYPES = new Set(['deepseek_v32', 'glm_moe_dsa']);

    /* ---- form state (mirrors buildModelSettingsState) ---- */
    function coerceKwargValue(v) {
        if (v === 'true') return true;
        if (v === 'false') return false;
        if (String(v).trim() !== '') {
            const n = Number(v);
            if (Number.isFinite(n)) return n;
        }
        return v;
    }

    function buildCtKwargEntries(chatTemplateKwargs, forcedCtKwargs, diffusion) {
        const ctk = chatTemplateKwargs || {};
        const forced = new Set(forcedCtKwargs || []);
        const entries = [];
        for (const [key, value] of Object.entries(ctk)) {
            if (diffusion && DIFFUSION_UNSUPPORTED_CT_KWARGS.has(key)) continue;
            if (key === 'enable_thinking') {
                entries.push({ type: 'enable_thinking', value: String(value), force: forced.has(key) });
            } else if (key === 'reasoning_effort') {
                const asStr = String(value);
                const preset = REASONING_EFFORT_PRESETS.has(asStr);
                entries.push({ type: 'reasoning_effort', value: preset ? asStr : REASONING_EFFORT_PRESETS.values().next().value,
                               custom: !preset, customValue: preset ? '' : asStr, force: forced.has(key) });
            } else {
                entries.push({ type: 'custom', key, value: String(value), force: forced.has(key) });
            }
        }
        return entries;
    }

    /* The identity a kwargs row occupies in the settings dict. Typed kinds
       map to a fixed key; a 'custom' row carries its own. Empty-string key
       (untitled custom row mid-typing) is NOT an identity: it can never
       collide, matching buildPayload which drops it. */
    function kwargIdentity(e) {
        if (!e) return null;
        if (e.type === 'enable_thinking') return 'enable_thinking';
        if (e.type === 'reasoning_effort') return 'reasoning_effort';
        if (e.type === 'custom' && e.key != null && String(e.key).trim() !== '') {
            return String(e.key).trim();
        }
        return null;
    }

    /* CT-1 root cause: the old keep-filter in the editor compared
       `!(e.key in raw)`. Typed entries have no e.key, so `undefined in raw`
       was always false and a base typed row survived the merge on top of
       the identical row rebuilt from the raw payload — two 'reasoning_effort'
       rows. Merge BY IDENTITY instead: raw wins on collision, rows it does
       not mention are kept, untitled custom rows are kept. */
    function mergeRawKwargs(rawKwargs, forced, existing, diffusion) {
        const rebuilt = buildCtKwargEntries(rawKwargs, forced, diffusion);
        const ids = new Set(rebuilt.map(kwargIdentity).filter(Boolean));
        const keep = (existing || []).filter(e => {
            const id = kwargIdentity(e);
            return id === null || !ids.has(id);
        });
        return rebuilt.concat(keep);
    }

    // Lightning MTP depth: one adaptive ceiling. New servers carry it as
    // mtp_adaptive_max_depth (62171bdf); older ones store the same value as
    // mtp_num_draft_tokens. Accept either name, clamp to the modeled set.
    // SYNC-1 run 32 (upstream ee6b5407 #5541): '' means "Model default" -
    // the engine v3 migration drops a stored 3 the same way, and the
    // ceiling list grew to 3..8.
    function mtpDepthOf(s) {
        const raw = s.mtp_adaptive_max_depth != null ? s.mtp_adaptive_max_depth
            : s.mtp_num_draft_tokens;
        return [3, 4, 5, 6, 7, 8].includes(Number(raw)) ? String(Number(raw)) : '';
    }

    function buildState(model, s) {
        s = s || {};
        const diffusion = isDiffusion(model);
        const isOcr = normType(model && model.config_model_type).includes('ocr');
        return {
            model_alias: s.model_alias || '',
            // SYNC-1 run 76 (upstream aa74b3ff #6796): model-independent API
            // aliases, a list right after model_alias in classic's modal.
            additional_aliases: [...(s.additional_aliases || [])],
            model_type_override: s.model_type_override || '',
            // MT-1: EmbeddingGemma-2 audio input (classic modal's own gate:
            // entry.embedding_audio_supported — server computes it from
            // config_model_type == 'embedding_gemma2', routes.py:2228)
            embedding_audio_enabled: s.embedding_audio_enabled === true,
            embedding_audio_max_seconds: s.embedding_audio_max_seconds ?? null,
            // SYNC-1 run 88 (upstream 4e9790c35 #6957): the per-model
            // instruction prompts, classic's own '' = "use the model's own".
            embedding_query_prompt: s.embedding_query_prompt || '',
            embedding_document_prompt: s.embedding_document_prompt || '',
            max_context_window: s.max_context_window || null,
            max_tokens: s.max_tokens || null,
            temperature: isOcr ? 0.0 : (s.temperature ?? null),
            top_p: s.top_p ?? null,
            top_k: s.top_k ?? null,
            repetition_penalty: s.repetition_penalty ?? null,
            min_p: s.min_p ?? null,
            presence_penalty: s.presence_penalty ?? null,
            force_sampling: s.force_sampling || false,
            enable_thinking: s.enable_thinking ?? null,
            thinking_default: model && model.thinking_default != null ? model.thinking_default : null,
            // uplift legacy field (classic modal has no widget; keep round-trip)
            preserve_thinking: s.preserve_thinking ?? null,
            qwen4_ple_ssd_offload: (model && model.qwen4_ple_ssd_offload_forced === true) || s.qwen4_ple_ssd_offload === true,
            qwen4_ple_ssd_offload_supported: !!(model && model.qwen4_ple_ssd_offload_supported === true),
            qwen4_ple_ssd_offload_forced: !!(model && model.qwen4_ple_ssd_offload_forced === true),
            // SYNC-1 fire 18 (upstream f6897ff #5065): unset means ON, only a
            // saved false turns CED off (model_settings.ced_prefill_on).
            deepseek_v41_ced_prefill_enabled: s.deepseek_v41_ced_prefill_enabled !== false,
            deepseek_v41_ced_prefill_supported: normType(model && model.config_model_type) === 'deepseek_v41',
            // SYNC-1 fire 18: Prefill Accelerator (a paired Mac runs the first
            // layers). The classic row feeds its helper list from
            // /admin/api/prefill-helper/candidates; Uplift has no editor row
            // for it yet (UP-67), so the state carries the STORED value and the
            // payload echoes it — a save from this editor must never clear a
            // helper the operator picked on the classic page.
            prefill_helper_supported: !!(model && model.prefill_helper_supported === true),
            prefill_helper_node_id: s.prefill_helper_node_id || '',
            prefill_helper_layers: s.prefill_helper_layers ? String(s.prefill_helper_layers) : '',
            deepseek_v41_engram_ssd_offload: (model && model.deepseek_v41_engram_ssd_offload_forced === true) || s.deepseek_v41_engram_ssd_offload === true,
            deepseek_v41_engram_ssd_offload_requested: s.deepseek_v41_engram_ssd_offload === true,
            deepseek_v41_engram_ssd_offload_supported: !!(model && model.deepseek_v41_engram_ssd_offload_supported === true),
            deepseek_v41_engram_ssd_offload_forced: !!(model && model.deepseek_v41_engram_ssd_offload_forced === true),
            // SYNC-1 run 32 (upstream b43daeb0 #5475, classic dashboard.js:2291):
            // Hy4 Flash Engram offload - supported flag from the server, no
            // forced/requested pair (the memory guard never forces it).
            hy4_engram_ssd_offload: s.hy4_engram_ssd_offload === true,
            hy4_engram_ssd_offload_supported: !!(model && model.hy4_engram_ssd_offload_supported === true),
            // SYNC-1 run 66 (upstream a41aff67 #6581, classic dashboard.js:2352):
            // Mistral 5 vision-encoder skip - plain stored bool, supported
            // verdict rides the model DTO (only mistral_large5 with a
            // text-only size reports it).
            skip_vision_encoder: s.skip_vision_encoder === true,
            skip_vision_encoder_supported: !!(model && model.skip_vision_encoder_supported === true),
            enableThinkingBudget: !!s.thinking_budget_tokens,
            thinking_budget_tokens: s.thinking_budget_tokens || null,
            // SYNC-1 (upstream d59d797 #4855 + 95e0fd6 #4819): classic's
            // enableGpuPowerLimit is a UI helper — on = stored cap > 0
            // (dashboard.js:2174). The supported verdicts ride the model
            // DTO: gpu_power_limit_supported via _model_options (machine
            // capability), activation_fp16_supported per checkpoint + M1/M2
            // GPU (routes.py:2437). Absent on an older keg = both false =
            // rows hidden, keys omitted client-side AND by adaptToServer.
            enableGpuPowerLimit: !!s.gpu_power_limit_w,
            gpu_power_limit_w: s.gpu_power_limit_w || null,
            gpu_power_limit_supported: !!(model && model.gpu_power_limit_supported === true),
            activation_fp16_enabled: s.activation_fp16_enabled === true,
            activation_fp16_supported: !!(model && model.activation_fp16_supported === true),
            guided_grammar_enabled: s.guided_grammar_enabled || false,
            guided_grammar: s.guided_grammar || '',
            assistant_prefill: s.assistant_prefill || '',
            enableToolResultLimit: !!s.max_tool_result_tokens,
            max_tool_result_tokens: s.max_tool_result_tokens || null,
            reasoning_parser: s.reasoning_parser || '',
            cache_reasoning_output: s.cache_reasoning_output ?? null,
            ttl_seconds: s.ttl_seconds ?? null,
            // SYNC-1 run 91 (upstream 271ff8779 #7312): per-model request
            // limit; null = the global scheduler limit (dashboard.js:357).
            max_concurrent_requests: s.max_concurrent_requests ?? null,
            enableIndexCache: !!s.index_cache_freq,
            index_cache_freq: s.index_cache_freq || null,
            // UP-18 (2): classic zeroes the KV-compression family on a
            // PAROQUANT checkpoint at load (dashboard.js:2172-2177) — the
            // packed format cannot carry a quantized KV cache.
            turboquant_kv_enabled: !diffusion && !(model && model.is_paroquant === true)
                && (s.turboquant_kv_enabled || false),
            // SYNC-1 (upstream 7ffa8d4 #4659): KV compression format;
            // server default when the field is absent is 'turboquant'.
            turboquant_kv_scheme: diffusion || (model && model.is_paroquant === true)
                ? 'turboquant' : (s.turboquant_kv_scheme || 'turboquant'),
            turboquant_kv_bits: diffusion || (model && model.is_paroquant === true)
                ? 4 : (s.turboquant_kv_bits || 4),
            moe_expert_offload_enabled: !diffusion && !!(model && model.moe_expert_offload_supported === true) && !!s.moe_expert_offload_enabled,
            moe_expert_offload_resident_fraction: s.moe_expert_offload_resident_fraction ?? 0.25,
            // SYNC-1 run 21 (upstream faafcf15 #5155): unset means OFF now
            // ("A8 prefill only when it was saved on"); classic reads
            // s.a8_prefill_enabled || false. The old unset-yields-to-ANE rule
            // is gone - the server no longer turns A8 on by itself.
            a8_prefill_enabled: s.a8_prefill_enabled || false,
            a8_prefill_min_tokens: s.a8_prefill_min_tokens ?? 128,
            qwen35_ane_prefill_enabled: s.qwen35_ane_prefill_enabled || false,
            qwen35_ane_prefill_sequence_length: s.qwen35_ane_prefill_sequence_length || 2048,
            qwen35_ane_prefill_tail_padding_min_tokens: s.qwen35_ane_prefill_tail_padding_min_tokens ?? 0,
            qwen35_ane_prefill_fraction: s.qwen35_ane_prefill_fraction ?? (model && model.ane_prefill_default_fraction) ?? 0.53,
            qwen35_ane_prefill_fused_down: s.qwen35_ane_prefill_fused_down || false,
            // SYNC-1 run 59 (upstream 8599069c #6414): classic buildState -
            // the pair of bools reads || false, the optional fraction ?? null.
            qwen35_ane_prefill_causal_pipeline: s.qwen35_ane_prefill_causal_pipeline || false,
            qwen35_ane_prefill_attn_mlp_fraction: s.qwen35_ane_prefill_attn_mlp_fraction ?? null,
            qwen35_ane_prefill_attn_q_gate: s.qwen35_ane_prefill_attn_q_gate || false,
            qwen35_ane_prefill_max_layers: s.qwen35_ane_prefill_max_layers || 64,
            qwen35_ane_prefill_dual_ane: s.qwen35_ane_prefill_dual_ane !== false,
            qwen35_ane_prefill_gdn: s.qwen35_ane_prefill_gdn !== false,
            qwen35_ane_prefill_gdn_fraction: s.qwen35_ane_prefill_gdn_fraction ?? 0.5,
            qwen35_ane_prefill_gdn_max_layers: s.qwen35_ane_prefill_gdn_max_layers ?? 48,
            qwen35_ane_prefill_shared_fraction: s.qwen35_ane_prefill_shared_fraction ?? 1,
            qwen35_ane_prefill_cpu_enabled: s.qwen35_ane_prefill_cpu_enabled || false,
            qwen35_ane_prefill_cpu_fraction: s.qwen35_ane_prefill_cpu_fraction ?? 0.135,
            qwen35_ane_prefill_cpu_down_fraction: s.qwen35_ane_prefill_cpu_down_fraction ?? 0,
            qwen35_ane_prefill_cpu_gdn_fraction: s.qwen35_ane_prefill_cpu_gdn_fraction ?? 0,
            qwen35_ane_prefill_cpu_threads: s.qwen35_ane_prefill_cpu_threads ?? 8,
            qwen35_ane_prefill_cpu_shared_resource: s.qwen35_ane_prefill_cpu_shared_resource !== false,
            specprefill_enabled: s.specprefill_enabled || false,
            specprefill_draft_model: s.specprefill_draft_model || '',
            specprefill_keep_pct: s.specprefill_keep_pct ? String(s.specprefill_keep_pct) : '0.2',
            specprefill_threshold: s.specprefill_threshold || null,
            external_engine: s.external_engine || '',
            dflash_enabled: s.dflash_enabled || false,
            dflash_draft_model: s.dflash_draft_model || '',
            // SYNC-1 run 55 (upstream f7d853bf #6260): UNSET now means ON -
            // the server helper is dflash_draft_quant_on() = `is not False`,
            // classic's init moved to `!== false`. Mirroring the old `|| false`
            // here would pin every untouched model's draft to bf16.
            dflash_draft_quant_enabled: s.dflash_draft_quant_enabled !== false,
            dflash_draft_quant_weight_bits: s.dflash_draft_quant_weight_bits || 4,
            dflash_draft_quant_group_size: s.dflash_draft_quant_group_size || 64,
            dflash_draft_window_size: s.dflash_draft_window_size ?? null,
            dflash_block_size: s.dflash_block_size ?? null,
            // SYNC-1 (upstream tip model_settings.py:429/495): the enum is
            // adaptive|dflash|off — a legacy stored 'ddtree' normalizes to
            // 'adaptive' exactly like the server's own validator does.
            dflash_verify_mode: s.dflash_verify_mode === 'ddtree'
                ? 'adaptive' : (s.dflash_verify_mode || 'adaptive'),
            dflash_compatible: !(model && model.dflash_compatible === false),
            dflash_compatibility_reason: (model && model.dflash_compatibility_reason) || '',
            mtp_enabled: s.mtp_enabled || false,
            mtp_compatible: !!(model && model.mtp_compatible === true),
            mtp_compatibility_reason: (model && model.mtp_compatibility_reason) || '',
            is_paroquant: !!(model && model.is_paroquant === true),
            paroquant_reason: (model && model.paroquant_reason) || '',
            // UP-18 (1): server verdict — deepseek_v41/glm5_next/qwen4_exp
            // run MTP heads alongside expert offload (model_settings.py
            // MOE_OFFLOAD_MTP_MODEL_TYPES); classic consumes this flag
            // (dashboard.js:2182) instead of the old blanket block.
            moe_offload_allows_mtp: !!(model && model.moe_offload_allows_mtp === true),
            vlm_mtp_enabled: s.vlm_mtp_enabled || false,
            vlm_mtp_draft_model: s.vlm_mtp_draft_model || '',
            vlm_mtp_draft_block_size: s.vlm_mtp_draft_block_size ?? null,
            // upstream 62171bdf: the fixed-depth select is gone; depth is a
            // single adaptive-max ceiling. 3 = default adaptive.
            // Servers older than 62171bdf store the same value under the
            // legacy name mtp_num_draft_tokens (identical semantics — both
            // docstrings describe one adaptive draft-depth ceiling).
            mtp_adaptive_max_depth: mtpDepthOf(s),
            mtp_fixed_depth: s.mtp_fixed_depth ? String(s.mtp_fixed_depth) : '',
            trust_remote_code: s.trust_remote_code || false,
            // SYNC-1 run 29 (upstream f50cd819 #5449): the adapter folder path
            // applied on top of these weights. '' = none (classic:2358 clears
            // it for a diffusion model, where the row never renders).
            lora_adapter: diffusion ? '' : (s.lora_adapter || ''),
            // SYNC-1 run 38 (upstream 6ff0b269 #5640): LoopCD contrastive
            // decoding (classic dashboard.js:2363-2364, in
            // buildModelSettingsState). Plain bools, unset means OFF; the
            // row itself renders only for config_model_type inkling2_loop.
            loopcd_enabled: s.loopcd_enabled === true,
            loopcd_skip_thinking: s.loopcd_skip_thinking === true,
            ctKwargEntries: buildCtKwargEntries(s.chat_template_kwargs, s.forced_ct_kwargs, diffusion),
            is_diffusion_model: diffusion,
        };
    }

    /* ---- client-side validation (mirrors validateQwenOqA8Settings /
       validateQwenAneSettings + server __post_init__ conflicts) ---- */
    const num = v => Number(v);
    /* `tr` is the host's C.tf(key, english, vars); without it (node tests)
       the English text is used. */
    function validate(ms, model, tr) {
        const T = tr || ((key, en, vars) => en.replace(/\{(\w+)\}/g,
            (m, k) => (vars && vars[k] !== undefined ? String(vars[k]) : m)));
        const errors = [];
        // MT-1: every check below validates a type-gated (LLM/VLM) family.
        // A non-LLM model's stale hidden values must not block an unrelated
        // save (e.g. TTL on an embedding model); buildPayload strips the
        // family from the PUT anyway.
        if (model && !llmLike(Object.assign({}, model,
                { model_type_override: ms.model_type_override })))
            return errors;
        // sweep 1.3a: sampling ranges (classic's input bounds; server has
        // none, so an unvalidated UI happily stores temperature 99)
        const rng = (label, v, lo, hi) => {
            if (v === null || v === undefined || v === '') return;
            const n = num(v);
            if (!Number.isFinite(n) || n < lo || n > hi)
                errors.push(T('uplift.se.err.range', '{field} must be between {lo} and {hi}.', { field: label, lo: lo, hi: hi }));
        };
        rng(T('uplift.se.temperature', 'Temperature'), ms.temperature, 0, 2);
        rng(T('uplift.se.top_p', 'Top P'), ms.top_p, 0, 1);
        rng(T('uplift.se.min_p', 'Min P'), ms.min_p, 0, 1);
        rng(T('uplift.se.repetition_penalty', 'Repetition Penalty'), ms.repetition_penalty, 0.5, 2);
        rng(T('uplift.se.presence_penalty', 'Presence Penalty'), ms.presence_penalty, -2, 2);
        if (ms.top_k !== null && ms.top_k !== undefined && ms.top_k !== '') {
            const n = num(ms.top_k);
            if (!Number.isInteger(n) || n < 0)
                errors.push(T('uplift.se.err.top_k', 'Top K must be an integer of at least 0.'));
        }
        // SYNC-1 fire 18: classic gates the whole A8 check on the row being
        // shown (validateA8PrefillSettings) — a family the row never renders
        // for cannot block a save.
        if (ms.a8_prefill_enabled && showsA8Prefill(model, ms)) {
            if (ms.qwen35_ane_prefill_enabled)
                errors.push(T('uplift.se.err.ane_a8', 'ANE prefill and INT8 activation prefill cannot both be enabled; they accelerate the same projections. Turn one off.'));
            const mt = num(ms.a8_prefill_min_tokens);
            if (!Number.isInteger(mt) || mt < 1) errors.push(T('uplift.se.err.a8_min', 'A8 minimum prompt tokens must be a positive integer.'));
        }
        // SYNC-1 run 91 (upstream 271ff8779 #7312): the server rejects a
        // limit below 1 (ModelSettingsRequest ge=1 + ModelSettings.validate),
        // so mirror the rule client-side like the top_k one.
        if (ms.max_concurrent_requests !== null && ms.max_concurrent_requests !== undefined && ms.max_concurrent_requests !== '') {
            const n = num(ms.max_concurrent_requests);
            if (!Number.isInteger(n) || n < 1)
                errors.push(T('uplift.se.err.max_concurrent_requests', 'Max Concurrent Requests must be an integer of at least 1.'));
        }
        if (ms.mtp_enabled && ms.dflash_enabled)
            errors.push(T('uplift.se.err.mtp_dflash', 'Lightning MTP and DFlash cannot both be enabled; choose one speculative-decoding path.'));
        // MTP-HEAD (user 2026-10-21): the editor locks the toggle when the
        // DTO says the model has no MTP head; this mirror stops a stale/
        // hand-crafted state from ever PUTting it. Only the EXPLICIT false
        // verdict errors (absent field on an older DTO is not a refusal);
        // synthetic entries (global templates, unknown models) carry no
        // server verdict — exempt.
        if (ms.mtp_enabled && model && !model._template && !model._missing
                && model.mtp_compatible === false)
            errors.push(model.mtp_compatibility_reason
                || T('uplift.se.err.mtp_head', 'Lightning MTP is not compatible with this model - it has no built-in MTP head.'));
        if (ms.vlm_mtp_enabled) {
            for (const [label, on] of [['DFlash', ms.dflash_enabled], ['SpecPrefill', ms.specprefill_enabled],
                                       ['Lightning MTP', ms.mtp_enabled], [T('uplift.se.turboquant_kv_enabled', 'KV cache compression'), ms.turboquant_kv_enabled]])
                if (on) errors.push(T('uplift.se.err.vlm_with', 'VLM MTP and {feature} cannot both be enabled; choose one speculative path per model.', { feature: label }));
            if (ms.guided_grammar_enabled || ms.repetition_penalty != null || ms.presence_penalty != null)
                errors.push(T('uplift.se.err.vlm_grammar', 'VLM MTP cannot be combined with guided grammar or repetition/presence penalties (per-request logits processors).'));
        }
        if (ms.moe_expert_offload_enabled && (ms.vlm_mtp_enabled || ms.dflash_enabled))
            errors.push(T('uplift.se.err.moe_spec', 'MoE expert offload cannot be combined with VLM MTP or DFlash; disable speculative decoding first.'));
        // UP-18 (1): Lightning MTP rides MoE offload on models the server
        // vouches for (moe_offload_allows_mtp — deepseek_v41/glm5_next/
        // qwen4_exp). The old blanket block falsely denied those.
        if (ms.moe_expert_offload_enabled && ms.mtp_enabled && !ms.moe_offload_allows_mtp)
            errors.push(T('uplift.se.err.moe_mtp', 'MoE expert offload cannot be combined with Lightning MTP on this model; disable one of them.'));
        // SYNC-1 (upstream 95e0fd6 #4819): offload slots live outside the
        // module tree, so the recast leaves them bf16 — the server refuses
        // the pair outright (model_settings.py validate_moe_expert_offload).
        if (ms.moe_expert_offload_enabled && ms.activation_fp16_enabled)
            errors.push(T('uplift.se.err.moe_fp16', 'MoE expert offload cannot be combined with the float16 activation recast; disable one of them first.'));
        // SYNC-1 (upstream d59d797 #4855): classic's save-time range check
        // (validateGpuPowerLimit) — the server clamps <=0 to None, and the
        // 2..1000 W ladder is the UI contract.
        if (ms.enableGpuPowerLimit) {
            const gw = num(ms.gpu_power_limit_w);
            if (!Number.isInteger(gw) || gw < 2 || gw > 1000)
                errors.push(T('uplift.se.err.gpu_w', 'GPU power limit must be a whole number from 2 to 1000 W.'));
        }
        // UP-18 (2): a PAROQUANT checkpoint cannot carry KV compression,
        // VLM MTP, SpecPrefill or Index Cache (classic disables the rows).
        if (ms.is_paroquant && (ms.turboquant_kv_enabled || ms.vlm_mtp_enabled
                || ms.specprefill_enabled || ms.enableIndexCache))
            errors.push(ms.paroquant_reason
                || T('uplift.se.err.paroquant', 'Paroquant checkpoint: KV compression, VLM MTP, SpecPrefill and Index Cache are unavailable.'));
        // UP-18 (7): classic keeps resident experts in 5..95 % (the API
        // accepts fractions outside; the UI ladder does not ship them)
        const frac = num(ms.moe_expert_offload_resident_fraction);
        if (!(frac >= 0.05 && frac <= 0.95))
            errors.push(T('uplift.se.err.moe_frac', 'MoE resident experts must be between 5% and 95%.'));
        // UP-18 (4): classic's index-cache frequency ladder (min 2, max 16)
        if (ms.enableIndexCache) {
            const f = num(ms.index_cache_freq);
            if (!Number.isInteger(f) || f < 2 || f > 16)
                errors.push(T('uplift.se.err.index_freq', 'Index Cache frequency must be an integer between 2 and 16.'));
        }
        if (ms.qwen35_ane_prefill_enabled) {
            const seq = num(ms.qwen35_ane_prefill_sequence_length);
            if (!Number.isInteger(seq) || seq < 1024) errors.push(T('uplift.se.err.ane_block', 'ANE prompt block must be an integer of at least 1024.'));
            else if (seq % 64 !== 0) errors.push(T('uplift.se.err.ane_block64', 'ANE prompt block must be a multiple of 64.'));
            const tp = num(ms.qwen35_ane_prefill_tail_padding_min_tokens);
            if (!Number.isInteger(tp) || tp < 0) errors.push(T('uplift.se.err.ane_tail', 'ANE tail padding threshold must be an integer of at least 0.'));
            if (ms.qwen35_ane_prefill_gdn) {
                const gf = num(ms.qwen35_ane_prefill_gdn_fraction);
                if (!(gf > 0 && gf <= 1)) errors.push(T('uplift.se.err.ane_gdn', 'ANE GDN fraction must be in (0, 1].'));
            }
        }
        if (ms.specprefill_enabled) {
            const keep = num(ms.specprefill_keep_pct);
            if (!(keep >= 0.1 && keep <= 0.5)) errors.push(T('uplift.se.err.keep_pct', 'SpecPrefill keep percentage must be between 0.1 and 0.5.'));
        }
        // SYNC-1 run 29 (upstream f50cd819 #5449): the adapter runs the
        // targeted projections from the checkpoint weights, so every setting
        // that bypasses that forward is refused server-side
        // (model_settings._LORA_CONFLICTS + routes._validate_model_settings,
        // HTTP 400). The server names the FIRST conflict in its own order and
        // the adapter always wins on a profile merge, so mirror the order too.
        if (ms.lora_adapter) {
            const conflict = [['DFlash', ms.dflash_enabled],
                              ['VLM MTP', ms.vlm_mtp_enabled],
                              [T('uplift.se.err.f_ane', 'ANE prefill'), ms.qwen35_ane_prefill_enabled],
                              [T('uplift.se.err.f_moe', 'MoE expert offload'), ms.moe_expert_offload_enabled],
                              [T('uplift.se.err.f_helper', 'a Prefill Accelerator'), !!ms.prefill_helper_node_id],
                              [T('uplift.se.err.f_engine', 'an external engine'), !!ms.external_engine]]
                .find(pair => pair[1]);
            if (conflict)
                errors.push(T('uplift.se.err.lora', 'A LoRA adapter cannot be combined with {feature}.', { feature: conflict[0] }));
        }
        return errors;
    }

    /* ---- PUT payload (mirrors saveModelSettings exactly, including the
       diffusion block and the 0/null clear conventions) ---- */
    function buildPayload(ms, model) {
        const diffusion = !!ms.is_diffusion_model;
        const chatTemplateKwargs = {};
        const forcedCtKwargs = [];
        for (const e of ms.ctKwargEntries || []) {
            if (e.type === 'enable_thinking') {
                if (diffusion) continue;
                chatTemplateKwargs.enable_thinking = e.value === 'true';
                if (e.force) forcedCtKwargs.push('enable_thinking');
            } else if (e.type === 'reasoning_effort') {
                if (diffusion) continue;
                const raw = e.custom ? e.customValue : e.value;
                const effort = coerceKwargValue(raw);
                if (String(effort).trim() !== '') {
                    chatTemplateKwargs.reasoning_effort = effort;
                    if (e.force) forcedCtKwargs.push('reasoning_effort');
                }
            } else if (e.type === 'custom' && e.key && e.key.trim()) {
                const key = e.key.trim();
                if (diffusion && DIFFUSION_UNSUPPORTED_CT_KWARGS.has(key)) continue;
                chatTemplateKwargs[key] = coerceKwargValue(e.value);
                if (e.force) forcedCtKwargs.push(key);
            }
        }
        const fin = v => Number.isFinite(v) ? v : null;
        const payload = {
            model_alias: (ms.model_alias && ms.model_alias.trim()) || null,
            // SYNC-1 run 76 (upstream aa74b3ff #6796): always sent, trimmed,
            // empties dropped — classic's send shape exactly.
            additional_aliases: (ms.additional_aliases || [])
                .map(alias => (alias || '').trim()).filter(Boolean),
            model_type_override: ms.model_type_override || null,
            max_context_window: ms.max_context_window || null,
            max_tokens: ms.max_tokens || null,
            temperature: fin(ms.temperature),
            top_p: fin(ms.top_p),
            top_k: fin(ms.top_k),
            repetition_penalty: fin(ms.repetition_penalty),
            min_p: fin(ms.min_p),
            presence_penalty: fin(ms.presence_penalty),
            force_sampling: !!ms.force_sampling,
            reasoning_parser: ms.reasoning_parser || null,
            ttl_seconds: ms.ttl_seconds || null,
            // SYNC-1 run 91 (upstream 271ff8779 #7312): always sent, 0/empty
            // folded to null = the global limit (dashboard.js:3698).
            max_concurrent_requests: ms.max_concurrent_requests || null,
            index_cache_freq: ms.enableIndexCache ? (ms.index_cache_freq || 4) : 0,
            enable_thinking: model && model.thinking_forced ? null : ms.enable_thinking,
            qwen4_ple_ssd_offload: !!ms.qwen4_ple_ssd_offload,
            // SYNC-1 fire 18: CED moved out of the always-sent base — classic
            // sends it only where its row renders (deepseek_v41_ced_prefill_
            // supported), so an untouched model keeps the field UNSET (= on)
            // instead of being saved off. See the conditional below.
            deepseek_v41_engram_ssd_offload: ms.deepseek_v41_engram_ssd_offload_forced
                ? !!ms.deepseek_v41_engram_ssd_offload_requested
                : !!ms.deepseek_v41_engram_ssd_offload,
            // SYNC-1 run 32 (upstream b43daeb0 #5475, classic dashboard.js:3639).
            hy4_engram_ssd_offload: !!ms.hy4_engram_ssd_offload,
            thinking_budget_enabled: !!ms.enableThinkingBudget,
            thinking_budget_tokens: ms.enableThinkingBudget ? (ms.thinking_budget_tokens || null) : 0,
            // SYNC-1: classic sends both keys unconditionally
            // (dashboard.js:3241/3250); the server folds <=0/None to no-cap.
            gpu_power_limit_w: ms.enableGpuPowerLimit ? (Number(ms.gpu_power_limit_w) || 0) : 0,
            activation_fp16_enabled: !!ms.activation_fp16_enabled,
            cache_reasoning_output: ms.cache_reasoning_output ?? null,
            guided_grammar_enabled: !!ms.guided_grammar_enabled,
            guided_grammar: ms.guided_grammar_enabled ? (ms.guided_grammar || null) : null,
            // verbatim: leading/trailing whitespace is part of the prefill
            assistant_prefill: ms.assistant_prefill || null,
            max_tool_result_tokens: ms.enableToolResultLimit ? (ms.max_tool_result_tokens || null) : 0,
            chat_template_kwargs: Object.keys(chatTemplateKwargs).length > 0 ? chatTemplateKwargs : null,
            forced_ct_kwargs: forcedCtKwargs.length > 0 ? forcedCtKwargs : null,
            turboquant_kv_enabled: !!ms.turboquant_kv_enabled,
            turboquant_kv_scheme: ms.turboquant_kv_scheme || 'turboquant',
            // Classic (dashboard.js:3710): "Affine formats have fixed widths,
            // also while compression is off." The server validates the
            // scheme/bits pair on every PUT that carries either key, no
            // matter the enable switch, so the full payload (RESTART MODEL,
            // or SAVE on a model that is not loaded) must never emit the
            // disabled-state pair (affine8, 4) - that 400s the whole save.
            turboquant_kv_bits: ms.turboquant_kv_scheme === 'affine8' ? 8
                : ms.turboquant_kv_scheme === 'affine4' ? 4
                : ms.turboquant_kv_enabled ? (parseFloat(ms.turboquant_kv_bits) || 4) : 4,
            moe_expert_offload_enabled: !diffusion && !!(model && model.moe_expert_offload_supported === true) && !!ms.moe_expert_offload_enabled,
            moe_expert_offload_resident_fraction: ms.moe_expert_offload_resident_fraction ?? 0.25,
            // SYNC-1 fire 18 (upstream f6897ff #5065): Prefill Accelerator.
            // Classic sends both keys unconditionally; the editor state
            // carries the stored value, so a save from Uplift preserves a
            // helper chosen on the classic page. dropPostTipKeys keeps the pair
            // off a keg that predates the fields (extra='forbid' would 422).
            prefill_helper_node_id: ms.prefill_helper_node_id || null,
            prefill_helper_layers: ms.prefill_helper_node_id && ms.prefill_helper_layers
                ? parseInt(ms.prefill_helper_layers, 10)
                : null,
            qwen35_ane_prefill_enabled: !!ms.qwen35_ane_prefill_enabled,
            qwen35_ane_prefill_sequence_length: Number(ms.qwen35_ane_prefill_sequence_length) || 2048,
            qwen35_ane_prefill_tail_padding_min_tokens: Number.isFinite(Number(ms.qwen35_ane_prefill_tail_padding_min_tokens))
                ? Number(ms.qwen35_ane_prefill_tail_padding_min_tokens) : 0,
            qwen35_ane_prefill_fraction: Number(ms.qwen35_ane_prefill_fraction),
            qwen35_ane_prefill_shared_fraction: Number(ms.qwen35_ane_prefill_shared_fraction),
            qwen35_ane_prefill_fused_down: !!ms.qwen35_ane_prefill_fused_down,
            // SYNC-1 run 59 (upstream 8599069c #6414): classic's send shape -
            // causal always rides as a bool; the attn pair is folded so a
            // stored value with the pipeline off never reaches the server.
            qwen35_ane_prefill_causal_pipeline: !!ms.qwen35_ane_prefill_causal_pipeline,
            qwen35_ane_prefill_attn_mlp_fraction: (
                ms.qwen35_ane_prefill_causal_pipeline
                && ms.qwen35_ane_prefill_attn_mlp_fraction !== null
                && ms.qwen35_ane_prefill_attn_mlp_fraction !== undefined
            )
                ? Number(ms.qwen35_ane_prefill_attn_mlp_fraction)
                : null,
            qwen35_ane_prefill_attn_q_gate: !!(
                ms.qwen35_ane_prefill_causal_pipeline && ms.qwen35_ane_prefill_attn_q_gate
            ),
            qwen35_ane_prefill_max_layers: Number(ms.qwen35_ane_prefill_max_layers) || 64,
            qwen35_ane_prefill_dual_ane: ms.qwen35_ane_prefill_dual_ane !== false,
            qwen35_ane_prefill_gdn: ms.qwen35_ane_prefill_gdn !== false,
            qwen35_ane_prefill_gdn_fraction: Number(ms.qwen35_ane_prefill_gdn_fraction) || 0.5,
            qwen35_ane_prefill_gdn_max_layers: Number.isFinite(Number(ms.qwen35_ane_prefill_gdn_max_layers))
                ? Number(ms.qwen35_ane_prefill_gdn_max_layers) : 48,
            qwen35_ane_prefill_cpu_enabled: !!ms.qwen35_ane_prefill_cpu_enabled,
            qwen35_ane_prefill_cpu_fraction: Number(ms.qwen35_ane_prefill_cpu_fraction),
            qwen35_ane_prefill_cpu_down_fraction: Number.isFinite(Number(ms.qwen35_ane_prefill_cpu_down_fraction))
                ? Number(ms.qwen35_ane_prefill_cpu_down_fraction) : 0,
            qwen35_ane_prefill_cpu_gdn_fraction: Number.isFinite(Number(ms.qwen35_ane_prefill_cpu_gdn_fraction))
                ? Number(ms.qwen35_ane_prefill_cpu_gdn_fraction) : 0,
            qwen35_ane_prefill_cpu_threads: Number.isFinite(Number(ms.qwen35_ane_prefill_cpu_threads))
                ? Number(ms.qwen35_ane_prefill_cpu_threads) : 8,
            qwen35_ane_prefill_cpu_shared_resource: ms.qwen35_ane_prefill_cpu_shared_resource !== false,
            specprefill_enabled: !!ms.specprefill_enabled,
            specprefill_draft_model: ms.specprefill_draft_model || null,
            specprefill_keep_pct: ms.specprefill_enabled ? (parseFloat(ms.specprefill_keep_pct) || 0.2) : null,
            specprefill_threshold: ms.specprefill_enabled ? (ms.specprefill_threshold || null) : null,
            external_engine: ms.external_engine || null,
            // SYNC-1 (upstream 7a4ea39): the cache/context knobs (activation
            // bits, max_ctx, in-memory cache + entries + bytes, ssd cache +
            // bytes, sink size) are deleted from ModelSettingsRequest — they
            // must never appear in the PUT body (extra='forbid' 422s).
            dflash_enabled: !!ms.dflash_enabled,
            dflash_draft_model: ms.dflash_draft_model || null,
            // SYNC-1 run 55 (upstream f7d853bf #6260): classic sends the
            // toggle only while DFlash is ON (null when off), and the state
            // init already folded unset into true.
            dflash_draft_quant_enabled: ms.dflash_enabled ? !!ms.dflash_draft_quant_enabled : null,
            dflash_draft_quant_weight_bits: ms.dflash_enabled && ms.dflash_draft_quant_enabled
                ? parseInt(ms.dflash_draft_quant_weight_bits) : null,
            dflash_draft_quant_group_size: ms.dflash_enabled && ms.dflash_draft_quant_enabled
                ? parseInt(ms.dflash_draft_quant_group_size) : null,
            dflash_draft_window_size: ms.dflash_enabled && ms.dflash_draft_window_size
                ? parseInt(ms.dflash_draft_window_size) : null,
            dflash_block_size: ms.dflash_enabled && ms.dflash_block_size
                ? parseInt(ms.dflash_block_size) : null,
            dflash_verify_mode: ms.dflash_enabled
                ? (ms.dflash_verify_mode === 'ddtree' ? 'adaptive'
                   : (ms.dflash_verify_mode || 'adaptive')) : null,
            mtp_enabled: !!ms.mtp_enabled,
            // upstream 62171bdf: depth rides mtp_adaptive_max_depth only;
            // the legacy fixed depth is cleared on every save.
            // SYNC-1 run 32 (upstream ee6b5407 #5541, classic dashboard.js:3726):
            // empty select -> null -> the model's own default ceiling.
            mtp_adaptive_max_depth: ms.mtp_enabled && ms.mtp_adaptive_max_depth
                ? parseInt(ms.mtp_adaptive_max_depth, 10) : null,
            mtp_fixed_depth: null,
            vlm_mtp_enabled: !!ms.vlm_mtp_enabled,
            vlm_mtp_draft_model: ms.vlm_mtp_enabled ? (ms.vlm_mtp_draft_model || null) : null,
            vlm_mtp_draft_block_size: ms.vlm_mtp_enabled && ms.vlm_mtp_draft_block_size
                ? parseInt(ms.vlm_mtp_draft_block_size) : null,
            // SYNC-1 run 29 (upstream f50cd819 #5449): classic sends the
            // adapter in the always-sent base (dashboard.js:3734), so an
            // empty pick is an explicit null that CLEARS a stored adapter.
            lora_adapter: ms.lora_adapter || null,
            // SYNC-1 run 38 (upstream 6ff0b269 #5640): classic puts the
            // LoopCD pair in the ALWAYS-SENT base (dashboard.js:3744-3745,
            // right after the adapter), not in a row-visibility conditional.
            // The server does the type gate itself: a sent loopcd_enabled
            // sticks only while config_model_type is inkling2_loop
            // (admin/routes.py:3627-3632), so an off-family model cannot be
            // polluted by it and clearing it here is a real clear.
            loopcd_enabled: !!ms.loopcd_enabled,
            loopcd_skip_thinking: !!ms.loopcd_skip_thinking,
            trust_remote_code: !!ms.trust_remote_code,
        };
        // MT-1: classic sends the embedding-audio pair ONLY for models the
        // server flags embedding_audio_supported (PUT writes any key it
        // receives, so an unconditional pair would pollute other engines)
        if (model && model.embedding_audio_supported) {
            const sec = Number(ms.embedding_audio_max_seconds);
            payload.embedding_audio_enabled = !!ms.embedding_audio_enabled;
            payload.embedding_audio_max_seconds = sec > 0 ? sec : null;
        }
        // SYNC-1 run 88 (upstream 4e9790c35 #6957, classic dashboard.js
        // buildModelSettingsPayload): the instruction pair rides the
        // embedding type gate, always sent for that family, '' folded to
        // null so an empty box CLEARS a stored prompt.
        if (model && normType(String((model.model_type_override ||
                model.model_type) || '')) === 'embedding') {
            payload.embedding_query_prompt = ms.embedding_query_prompt || null;
            payload.embedding_document_prompt = ms.embedding_document_prompt || null;
        }
        // SYNC-1 run 66 (upstream a41aff67 #6581, classic dashboard.js:3791):
        // the vision-encoder skip is sent ONLY where an encoder exists.
        // SYNC-1 run 96 (upstream a158d346c #7457): classic swapped the gate
        // from selectedModel.skip_vision_encoder_supported to
        // visionEncoderBytes() - the effective external engine's encoder size
        // when one serves the model, else the model's own - so a Splash
        // checkpoint with an encoder sends the key too.
        const veBytes = (() => {
            const id = (ms && ms.external_engine) || '';
            const eng = id ? ((model && model.external_engines) || [])
                .find(e => e.id === id) : null;
            return (eng ? eng.vision_encoder_bytes
                : (model && model.vision_encoder_bytes)) || 0;
        })();
        if (veBytes) {
            payload.skip_vision_encoder = !!ms.skip_vision_encoder;
        }
        // SYNC-1 fire 18 (upstream f6897ff #5065) + run 21 (faafcf15 #5155):
        // these keys leave the payload when their row is hidden, exactly like
        // classic (dashboard.js buildModelSettingsPayload). CED's point is
        // still "unset means on"; A8 now defaults off, but a hidden row must
        // still not materialize a stored value classic never renders.
        if (ms.deepseek_v41_ced_prefill_supported) {
            payload.deepseek_v41_ced_prefill_enabled = !!ms.deepseek_v41_ced_prefill_enabled;
        }
        if (showsA8Prefill(model, ms)) {
            payload.a8_prefill_enabled = !!ms.a8_prefill_enabled;
            payload.a8_prefill_min_tokens = Number(ms.a8_prefill_min_tokens) || 128;
        }
        // MT-1: a non-LLM effective type must not carry LLM-family values.
        // Reached via a model_type_override flip: the editor hid those rows,
        // but buildPayload would otherwise write the stale LLM values back
        // (PUTs merge — a flipped-away family must never be re-applied).
        // llmLike prefers model_type_override, so pass the EDITOR state in.
        const effective = model
            ? Object.assign({}, model, { model_type_override: ms.model_type_override })
            : { model_type_override: ms.model_type_override };
        if (!llmLike(effective)) {
            // UP-54: classic keeps max_context_window editable for the
            // embedding/reranker engines (their own ms-basic row) — the
            // strip only speaks for the truly llm/vlm-only fields.
            const effType = normType(String((effective &&
                (effective.model_type_override || effective.model_type)) || ''));
            for (const k of Object.keys(payload))
                if (TYPE_ONLY_KEYS.has(k) &&
                    !(k === 'max_context_window' && CTX_WINDOW_TYPES.has(effType)))
                    delete payload[k];
        }
        if (diffusion) {
            Object.assign(payload, {
                top_p: null, top_k: null, repetition_penalty: null, min_p: null,
                presence_penalty: null, force_sampling: false, reasoning_parser: null,
                index_cache_freq: 0, enable_thinking: null,
                thinking_budget_enabled: false, thinking_budget_tokens: 0,
                cache_reasoning_output: null,
                guided_grammar_enabled: false, guided_grammar: null,
                max_tool_result_tokens: 0, turboquant_kv_enabled: false,
                turboquant_kv_scheme: 'turboquant',
                turboquant_kv_bits: 4, qwen35_ane_prefill_enabled: false,
                qwen35_ane_prefill_sequence_length: 2048,
                qwen35_ane_prefill_tail_padding_min_tokens: 0,
                qwen35_ane_prefill_fraction: 0.53,
                // SYNC-1 run 59 (upstream 8599069c #6414): classic's type-flip
                // reset pins the fused_down neighbour and the causal trio.
                qwen35_ane_prefill_fused_down: false,
                qwen35_ane_prefill_causal_pipeline: false,
                qwen35_ane_prefill_attn_mlp_fraction: null,
                qwen35_ane_prefill_attn_q_gate: false,
                qwen35_ane_prefill_max_layers: 64,
                qwen35_ane_prefill_dual_ane: true, qwen35_ane_prefill_gdn: true,
                qwen35_ane_prefill_gdn_fraction: 0.5,
                qwen35_ane_prefill_cpu_enabled: false, qwen35_ane_prefill_cpu_fraction: 0.135,
                qwen35_ane_prefill_cpu_down_fraction: 0, qwen35_ane_prefill_cpu_gdn_fraction: 0,
                qwen35_ane_prefill_cpu_threads: 8, qwen35_ane_prefill_cpu_shared_resource: true,
                specprefill_enabled: false, specprefill_draft_model: null,
                specprefill_keep_pct: null, specprefill_threshold: null,
                external_engine: '',
                dflash_enabled: false, mtp_enabled: false,
                mtp_adaptive_max_depth: null, mtp_fixed_depth: null,
                vlm_mtp_enabled: false, vlm_mtp_draft_model: null,
                // SYNC-1 run 29 (upstream f50cd819 #5449): classic nulls the
                // adapter for a diffusion model (dashboard.js:3799); the
                // server does the same in _sanitize_diffusion_settings_dict.
                lora_adapter: null,
                moe_expert_offload_enabled: false,
                // SYNC-1 fire 18: a8_prefill_enabled is NO LONGER zeroed here.
                // It left the always-sent base and is written only when
                // showsA8Prefill passes (a diffusion config type never joins the
                // A8 family), so classic's hidden row stays UNSET - the same
                // OFF that unset now means on the server (run 21, #5155).
            });
        }
        return payload;
    }

    /* ---- YaRN context scaling (omlx/patches/qwen35_yarn.py) -------------
       A max_context_window ABOVE the checkpoint's native one is not a
       request-time limit on these families: the factor is baked into the
       rope tables when the engine is built, so engine_pool carries it in the
       runtime signature and the server unloads the model to re-apply it.
       Exact family match, same as upstream (no prefix rules). ---- */
    /* SYNC-1 run 94 (upstream 6f9defff #7385): QWEN4_EXP_MODEL_TYPES gained
       agnes_pro, and qwen35_yarn.py builds YARN_MODEL_TYPES from it, so the
       family set here grows with it. SYNC-1 run 96 (upstream c0376fef5
       #7449/#7459): the set split into QWEN4_MOE_MODEL_TYPES (qwen4_moe +
       agnes_moe) and QWEN4_EXP_MODEL_TYPES = that union {qwen4_exp,
       agnes_pro}, so agnes_moe joins the YaRN families too. */
    const YARN_MODEL_TYPES = new Set(['qwen3_5', 'qwen3_5_moe', 'qwen4_exp',
        'qwen4_moe', 'agnes_pro', 'agnes_moe']);
    const yarnFamily = m => YARN_MODEL_TYPES.has(normType(m && m.config_model_type));
    function yarnFactor(model, window) {
        if (!yarnFamily(model)) return null;
        const native = Number(model && model.model_context_length);
        const w = Number(window);
        if (!Number.isFinite(native) || native <= 0 || !Number.isFinite(w) || w <= 0)
            return null;
        return w > native ? w / native : null;
    }
    /* Does moving this model's context window rebuild the loaded engine?
       Only when the scaling factor itself moves: 8k -> 16k under a 32k native
       window changes nothing, 32k -> 64k on a YaRN family rebuilds it. */
    function ctxRebuilds(model, oldWindow, newWindow) {
        if (!yarnFamily(model)) return false;
        return yarnFactor(model, oldWindow) !== yarnFactor(model, newWindow);
    }

    /* SYNC-1 run 34 (upstream 69abd86f #5562): the effective SpecPrefill
       draft — the server's specprefill_draft() rule (model_settings.py):
       the drafter path while the switch is on, nothing while it is off. */
    function specprefillEffectiveDraft(p) {
        return p && p.specprefill_enabled ? (p.specprefill_draft_model || null) : null;
    }
    /* Whether a queued BASE-tab change would unload the loaded engine.
       Picking a first drafter attaches in place (no reload); changing or
       clearing one the settings carry releases only on an unload (admin
       routes requires_reload: 'Only an unload releases a SpecPrefill draft
       that is no longer used'). On ANE-k2 models the drafter is engine
       material for ANY change — those reject it at load, so the signature
       carries it (engine_pool:1400-1402). Tensor-parallel deployments are
       the gate's other arm and invisible to the editor — the same accepted
       approximation as a8/rank_a8. */
    function specprefillQueuedRebuild(model, origPayload, nextPayload) {
        const a = specprefillEffectiveDraft(origPayload);
        const b = specprefillEffectiveDraft(nextPayload);
        if (a === b) return false;
        const gated = !!(nextPayload && nextPayload.qwen35_ane_prefill_enabled)
            && normType(model && model.config_model_type) === 'k2_horizon';
        return gated || !!a;
    }
    /* Whether the RELOAD badge can ever apply to this model's SpecPrefill
       rows: a stored draft (change/clear unloads) or an ANE-k2 model (any
       draft change is engine material there). Mirrors the 'render whenever
       it CAN apply' rule of the context-window badge. */
    function specprefillReloadPossible(model, origPayload) {
        return !!specprefillEffectiveDraft(origPayload) ||
            normType(model && model.config_model_type) === 'k2_horizon';
    }

    /* ---- runtime-signature replica (engine_pool._engine_runtime_signature)
       A setting change reloads a loaded engine exactly when the signature of
       the effective settings differs (or model_type_override flips). Used by
       the editor for the RELOAD field badges and the RUNTIME DIVERGENCE
       warning between base and profiles. Field presence matters here, not
       value dirtiness: dependent fields count only while their feature is on.
       `model` (the /admin/api/models entry) is optional: without it the
       context-scaling entry cannot be judged, so it stays out - every other
       signature entry is payload-only. ---- */
    function runtimeSignature(payload, model) {
        const d = payload || {};
        const has = v => v !== null && v !== undefined && v !== '';
        const sig = {};
        const add = (k, v) => { sig[k] = JSON.stringify(v === undefined ? null : v); };
        const freq = parseInt(d.index_cache_freq, 10);
        add('trust_remote_code', !!d.trust_remote_code);
        // SYNC-1 run 66 (upstream a41aff67 #6581, engine_pool.py:1351): the
        // server signs skip_vision_encoder unconditionally, so the replica
        // must too or the RELOAD badge lies.
        add('skip_vision_encoder', !!d.skip_vision_encoder);
        add('index_cache_freq', Number.isFinite(freq) && freq >= 2 ? freq : null);
        // MT-1: embedding audio tower — engine_pool only counts the length
        // knob while the tower is loaded (engine_pool.py:1058-1061)
        const audioOn = !!d.embedding_audio_enabled;
        add('embedding_audio_enabled', audioOn);
        if (audioOn) add('embedding_audio_max_seconds', d.embedding_audio_max_seconds ?? null);
        const mtpOn = !!d.mtp_enabled;
        add('mtp_enabled', mtpOn);
        if (mtpOn) {
            add('mtp_adaptive_max_depth', d.mtp_adaptive_max_depth ?? null);
            add('mtp_fixed_depth', d.mtp_fixed_depth ?? null);
        }
        // engine_pool adds the load-time activation recast UNCONDITIONALLY
        // (engine_pool.py, right after the MTP pair): any change rebuilds a
        // loaded engine, whatever the model family.
        add('activation_fp16_enabled', !!d.activation_fp16_enabled);
        // The YaRN factor the server derives from the window (see
        // yarnFactor). Named after the setting that owns it so the row, the
        // CHANGES line and the divergence banner all read "max_context_window
        // 32768 -> 131072" instead of an opaque factor.
        const yarn = yarnFactor(model, d.max_context_window);
        if (yarn !== null) add('max_context_window', yarn);
        const tqOn = !!d.turboquant_kv_enabled;
        add('turboquant_kv_enabled', tqOn);
        if (tqOn) {
            // SYNC-1 (upstream 7ffa8d4 #4659): mirror
            // validate_kv_compression_settings — affine4/affine8 pin the
            // bit ladder to 4/8; a mismatched pair 400s at tip. Clamp here
            // so a stale editor state can never send one.
            const kvScheme = d.turboquant_kv_scheme || 'turboquant';
            const kvPin = kvScheme === 'affine4' ? 4 : kvScheme === 'affine8' ? 8 : null;
            add('turboquant_kv_scheme', kvScheme);
            add('turboquant_kv_bits', kvPin !== null ? kvPin : (d.turboquant_kv_bits ?? 4));
        }
        const oqOn = a8PrefillOn(d);
        add('a8_prefill_enabled', oqOn);
        if (oqOn) add('a8_prefill_min_tokens', d.a8_prefill_min_tokens ?? 128);
        // SYNC-1 run 96 (upstream 0cee3a17a #7366, engine_pool.py:1499 +
        // model_settings.glimmer_int8_attention_on): the server signs a
        // DERIVED Glimmer INT8-attention flag while A8 is on, the model is
        // Muse Glimmer and neither the fp16 recast, the turboquant KV nor a
        // Prefill Accelerator node takes the local BF16 path away. Mirror the
        // whole predicate or the RELOAD badge lies for that family.
        if (oqOn && normType(model && model.config_model_type) === 'muse_glimmer')
            add('glimmer_int8_attention',
                !d.activation_fp16_enabled && !d.turboquant_kv_enabled
                && !d.prefill_helper_node_id);
        const aneOn = !!d.qwen35_ane_prefill_enabled;
        add('qwen35_ane_prefill_enabled', aneOn);
        if (aneOn) {
            add('qwen35_ane_prefill_sequence_length', d.qwen35_ane_prefill_sequence_length ?? 2048);
            add('qwen35_ane_prefill_fraction', d.qwen35_ane_prefill_fraction ?? 0.53);
            add('qwen35_ane_prefill_tail_padding_min_tokens', d.qwen35_ane_prefill_tail_padding_min_tokens ?? 0);
            add('qwen35_ane_prefill_fused_down', !!d.qwen35_ane_prefill_fused_down);
            add('qwen35_ane_prefill_max_layers', d.qwen35_ane_prefill_max_layers ?? 64);
            add('qwen35_ane_prefill_dual_ane', d.qwen35_ane_prefill_dual_ane !== false);
            // SYNC-1 run 59 (upstream 8599069c #6414): engine_pool carries the
            // causal trio only while the pipeline is on - with it off, the
            // attn knobs are dead weight and a difference in them is no
            // difference at all (same DIV-1 rule as the cpu_* family).
            if (d.qwen35_ane_prefill_causal_pipeline) {
                add('qwen35_ane_prefill_causal_pipeline', true);
                if (d.qwen35_ane_prefill_attn_mlp_fraction != null)
                    add('qwen35_ane_prefill_attn_mlp_fraction',
                        d.qwen35_ane_prefill_attn_mlp_fraction);
                add('qwen35_ane_prefill_attn_q_gate', !!d.qwen35_ane_prefill_attn_q_gate);
            }
            add('qwen35_ane_prefill_gdn', d.qwen35_ane_prefill_gdn !== false);
            if (d.qwen35_ane_prefill_gdn !== false) {
                add('qwen35_ane_prefill_gdn_fraction', d.qwen35_ane_prefill_gdn_fraction ?? 0.5);
                add('qwen35_ane_prefill_gdn_max_layers', d.qwen35_ane_prefill_gdn_max_layers ?? 48);
            }
            const cpuOn = !!d.qwen35_ane_prefill_cpu_enabled;
            add('qwen35_ane_prefill_cpu_enabled', cpuOn);
            if (cpuOn) {
                add('qwen35_ane_prefill_cpu_fraction', d.qwen35_ane_prefill_cpu_fraction ?? 0.135);
                add('qwen35_ane_prefill_cpu_down_fraction', d.qwen35_ane_prefill_cpu_down_fraction ?? 0);
                add('qwen35_ane_prefill_cpu_gdn_fraction', d.qwen35_ane_prefill_cpu_gdn_fraction ?? 0);
                add('qwen35_ane_prefill_cpu_threads', d.qwen35_ane_prefill_cpu_threads ?? 8);
                add('qwen35_ane_prefill_cpu_shared_resource', d.qwen35_ane_prefill_cpu_shared_resource !== false);
            }
        }
        const moeOn = !!d.moe_expert_offload_enabled;
        add('moe_expert_offload_enabled', moeOn);
        if (moeOn) add('moe_expert_offload_resident_fraction', d.moe_expert_offload_resident_fraction ?? 0.25);
        // load-time offload/prefill variants (server derives status from the
        // entry too — forced values can only make these ON, approximation is
        // conservative for the divergence warning)
        add('qwen4_ple_ssd_offload', !!d.qwen4_ple_ssd_offload);
        add('deepseek_v41_engram_ssd_offload', !!d.deepseek_v41_engram_ssd_offload);
        add('deepseek_v41_ced_prefill_enabled', cedPrefillOn(d));
        // SYNC-1 run 34 (upstream 69abd86f #5562): a SpecPrefill draft now
        // attaches to the LOADED engine in place, so the pair left the
        // signature — the server signs the effective draft under one key
        // only where SpecPrefill is rejected at load (engine_pool:1400-1402:
        // a tensor-parallel deployment or the ANE k2 backend). Deployments
        // are invisible to the editor — the same accepted approximation as
        // a8/rank_a8; the single-machine unload rule is measured by
        // specprefillQueuedRebuild, not by the signature.
        if (aneOn && normType(model && model.config_model_type) === 'k2_horizon')
            add('specprefill', specprefillEffectiveDraft(d));
        // SYNC-1 2026-10-13: engine_pool._engine_runtime_signature adds
        // ('external_engine', value or None) UNCONDITIONALLY under its
        // security/load gates — mirror the same shape so runtimeDiff and
        // the deferred split agree with the server, key present or not.
        add('external_engine', d.external_engine || null);
        const dfOn = !!d.dflash_enabled && has(d.dflash_draft_model);
        add('dflash_enabled', dfOn);
        if (dfOn) {
            // SYNC-1: tip engine_pool._engine_runtime_signature (1243-1261) —
            // quant pair + window/block/verify; the cache knobs are gone.
            add('dflash_draft_model', d.dflash_draft_model);
            // SYNC-1 run 55 (upstream f7d853bf): the server signs
            // dflash_draft_quant_on(data) = `is not False` - unset keeps the
            // draft quantized, so the replica must read `!== false` or the
            // CHANGES rail lies about every untouched model.
            const dqOn = d.dflash_draft_quant_enabled !== false;
            add('dflash_draft_quant_enabled', dqOn);
            if (dqOn) {
                add('dflash_draft_quant_weight_bits', d.dflash_draft_quant_weight_bits ?? 4);
                add('dflash_draft_quant_group_size', d.dflash_draft_quant_group_size ?? 64);
            }
            add('dflash_draft_window_size', d.dflash_draft_window_size ?? null);
            add('dflash_block_size', d.dflash_block_size ?? null);
            add('dflash_verify_mode', d.dflash_verify_mode ?? null);
        }
        const vlmOn = !!d.vlm_mtp_enabled && has(d.vlm_mtp_draft_model);
        add('vlm_mtp_enabled', vlmOn);
        if (vlmOn) {
            add('vlm_mtp_draft_model', d.vlm_mtp_draft_model);
            add('vlm_mtp_draft_block_size', d.vlm_mtp_draft_block_size ?? null);
        }
        // SYNC-1 run 29 (upstream f50cd819 #5449): engine_pool adds the adapter
        // path UNCONDITIONALLY after the VLM-MTP block (engine_pool.py:1495), so
        // picking or clearing one rebuilds the engine - the row is RELOAD
        // material, exactly like its hint says.
        add('lora_adapter', d.lora_adapter || null);
        // SYNC-1 run 38 (upstream 6ff0b269 #5640): engine_pool signs the
        // LoopCD master UNCONDITIONALLY and the dependent knob only while the
        // master is on (engine_pool.py:1512-1515, right after the adapter) -
        // the same shape as the embedding-audio pair above. LoopCD rewrites
        // the decode path at load, so a flip rebuilds a loaded engine.
        const loopcdOn = !!d.loopcd_enabled;
        add('loopcd_enabled', loopcdOn);
        if (loopcdOn) add('loopcd_skip_thinking', !!d.loopcd_skip_thinking);
        return sig;
    }
    /* Keys that feed the runtime signature (drives the per-field RELOAD
       badge and the sparse-save split in the editor). */
    const RUNTIME_SETTING_KEYS = new Set([
        'trust_remote_code', 'index_cache_freq',
        // SYNC-1 run 66 (upstream a41aff67 #6581): engine_pool signs it on
        // every model, so a save that flips it must defer like the others.
        'skip_vision_encoder',
        // MT-1 parity: the embedding audio tower is engine_pool signature
        // material (engine_pool.py add('embedding_audio_enabled', …))
        'embedding_audio_enabled', 'embedding_audio_max_seconds',
        'mtp_enabled', 'mtp_adaptive_max_depth', 'mtp_fixed_depth',
        // the load-time activation recast is signature material on EVERY
        // model (engine_pool adds it unconditionally) - a plain SAVE used to
        // hand it to the classic PUT and the model reloaded under the user
        'activation_fp16_enabled',
        'turboquant_kv_enabled', 'turboquant_kv_scheme', 'turboquant_kv_bits',
        'a8_prefill_enabled', 'a8_prefill_min_tokens',
        'qwen35_ane_prefill_enabled', 'qwen35_ane_prefill_sequence_length',
        'qwen35_ane_prefill_tail_padding_min_tokens', 'qwen35_ane_prefill_fraction',
        'qwen35_ane_prefill_fused_down',
        // SYNC-1 run 59 (upstream 8599069c #6414): signed while the causal
        // pipeline is on (engine_pool 1453-1465); replica gates them above.
        'qwen35_ane_prefill_causal_pipeline', 'qwen35_ane_prefill_attn_mlp_fraction',
        'qwen35_ane_prefill_attn_q_gate',
        'qwen35_ane_prefill_max_layers',
        'qwen35_ane_prefill_dual_ane', 'qwen35_ane_prefill_gdn',
        'qwen35_ane_prefill_gdn_fraction', 'qwen35_ane_prefill_gdn_max_layers',
        'qwen35_ane_prefill_shared_fraction',
        'qwen35_ane_prefill_cpu_enabled', 'qwen35_ane_prefill_cpu_fraction',
        'qwen35_ane_prefill_cpu_down_fraction', 'qwen35_ane_prefill_cpu_gdn_fraction',
        'qwen35_ane_prefill_cpu_threads', 'qwen35_ane_prefill_cpu_shared_resource',
        'moe_expert_offload_enabled', 'moe_expert_offload_resident_fraction',
        'qwen4_ple_ssd_offload', 'deepseek_v41_engram_ssd_offload',
        'deepseek_v41_ced_prefill_enabled',
        // SYNC-1 run 34 (upstream 69abd86f #5562): the whole SpecPrefill
        // family left the static runtime set — a draft attaches in place, so
        // picking one saves live. Changing or clearing a LOADED draft still
        // needs an unload (admin routes requires_reload); the editor routes
        // exactly that case through the deferred store via
        // specprefillQueuedRebuild (the max_context_window pattern).
        'external_engine',
        // SYNC-1 (7a4ea39): surviving dflash family only — the cache/context
        // knobs no longer exist server-side, so they cannot be runtime material.
        'dflash_enabled', 'dflash_draft_model', 'dflash_draft_quant_enabled',
        'dflash_draft_quant_weight_bits', 'dflash_draft_quant_group_size',
        'dflash_draft_window_size', 'dflash_block_size', 'dflash_verify_mode',
        'mtp_enabled', 'vlm_mtp_enabled', 'vlm_mtp_draft_model',
        'vlm_mtp_draft_block_size',
        // SYNC-1 run 29 (upstream f50cd819 #5449): the adapter is baked in at
        // engine load, so it rides the deferred store + RESTART MODEL like the
        // rest of the signature material instead of reloading on a plain SAVE.
        'lora_adapter',
        // SYNC-1 run 38 (upstream 6ff0b269 #5640): engine_pool signs the
        // LoopCD pair, so both keys are runtime material - the master
        // always, the knob while the master is on (see sigMasterKey).
        'loopcd_enabled', 'loopcd_skip_thinking',
        // NOT listed here on purpose: max_context_window. It is signature
        // material only where the window passes the native one (YaRN), so the
        // editor classifies it per model + per queued value through
        // ctxRebuilds() instead of pretending every context tweak rebuilds.
    ]);
    /* Diff two settings payloads (payload shape) through the signature:
       returns [{key, base, other}] of settings-signature entries that differ.
       DIV-2 (user 2026-10-09): gated dependent keys whose RAW display values
       are numerically identical ("a8_prefill_min_tokens 128 -> 128") never
       surface as their own row. buildPayload always writes a default for
       every field, but the signature only carries a dependent key while its
       master switch is ON — so a master flip (off -> on) made the signature
       pair `null` vs `"128"` while the RAW base value was 128 all along: a
       reload IS forced (the master row says it), the knob row was noise. */
    function runtimeDiff(basePayload, otherPayload, model) {
        const a = runtimeSignature(basePayload, model),
              b = runtimeSignature(otherPayload, model);
        const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
        const out = [];
        for (const k of [...keys].sort()) {
            if (a[k] === b[k]) continue;
            const av = _sigRaw(basePayload, k), bv = _sigRaw(otherPayload, k);
            const dependent = !!sigMasterKey(k);
            if (dependent && _rawEq(av, bv)) continue;   // display-equal knob: master row carries it
            out.push({ key: k, base: av, other: bv });
        }
        return out;
    }
    function _rawEq(x, y) {
        if (x === y) return true;
        if (x === null || x === undefined || y === null || y === undefined
            || y === '' || x === '') return false;
        const nx = Number(x), ny = Number(y);
        return Number.isFinite(nx) && Number.isFinite(ny) && nx === ny;
    }
    /* The master switch that gates a dependent signature key ('' = none).
       Mirrors the if-gates in runtimeSignature. Only false-defaulted
       masters get mapped: `qwen35_ane_prefill_gdn` gates on `!== false`
       (effective default TRUE when absent), so its children keep their
       parent `qwen35_ane_prefill_enabled` as the mapping master — a knob
       is dead whenever the whole ANE prefill is off on both sides. */
    function sigMasterKey(k) {
        const EXPLICIT = {
            mtp_adaptive_max_depth: 'mtp_enabled', mtp_fixed_depth: 'mtp_enabled',
            embedding_audio_max_seconds: 'embedding_audio_enabled',
            turboquant_kv_bits: 'turboquant_kv_enabled',
            turboquant_kv_scheme: 'turboquant_kv_enabled',
            a8_prefill_min_tokens: 'a8_prefill_enabled',
            moe_expert_offload_resident_fraction: 'moe_expert_offload_enabled',
            dflash_draft_model: 'dflash_enabled',
            dflash_draft_quant_enabled: 'dflash_enabled',
            dflash_draft_quant_weight_bits: 'dflash_enabled',
            dflash_draft_quant_group_size: 'dflash_enabled',
            dflash_draft_window_size: 'dflash_enabled',
            dflash_block_size: 'dflash_enabled',
            dflash_verify_mode: 'dflash_enabled',
            vlm_mtp_draft_model: 'vlm_mtp_enabled',
            vlm_mtp_draft_block_size: 'vlm_mtp_enabled',
            // SYNC-1 run 38 (upstream 6ff0b269 #5640): engine_pool carries
            // the LoopCD knob only while the master is on (1512-1515), so a
            // skip-thinking difference with both masters off is not a
            // difference at all (DIV-1).
            loopcd_skip_thinking: 'loopcd_enabled',
            // SYNC-1 run 59 (upstream 8599069c #6414): the attn pair joins the
            // signature only inside the causal block (engine_pool 1453-1465),
            // so the pipeline switch - a false-default master - is their
            // master, not the ANE family head.
            qwen35_ane_prefill_attn_mlp_fraction: 'qwen35_ane_prefill_causal_pipeline',
            qwen35_ane_prefill_attn_q_gate: 'qwen35_ane_prefill_causal_pipeline',
        };
        if (EXPLICIT[k]) return EXPLICIT[k];
        if (k === 'qwen35_ane_prefill_enabled' || k === 'qwen35_ane_prefill_cpu_enabled')
            return '';                                     // the masters themselves
        if (k.indexOf('qwen35_ane_prefill_cpu_') === 0) return 'qwen35_ane_prefill_cpu_enabled';
        if (k.indexOf('qwen35_ane_prefill_') === 0) return 'qwen35_ane_prefill_enabled';
        return '';
    }
    function _sigRaw(d, key) {
        // map signature names back to a displayable raw value
        if (key === 'ane_prefill_backend') return d.ane_prefill_backend;
        if (key === 'specprefill') return specprefillEffectiveDraft(d);
        return d[key];
    }

    /* ---- draft-model option pools (exact replica of dashboard.js) ---- */
    const DFLASH_DRAFTER_CONFIG_MODEL_TYPES = new Set(['muse_glimmer_assistant']);
    function draftModelSearchText(m) {
        return [m && m.id, m && m.name, m && m.model_path, m && m.source_repo_id,
                m && m.config_model_type].filter(Boolean).join(' ').toLowerCase();
    }
    function isDraftModelBaseCandidate(m, selectedId) {
        if (!m || m.virtual) return false;
        if (m.id === selectedId) return false;
        return m.model_type === 'llm' || m.model_type === 'vlm' || !m.model_type;
    }
    function isDflashDraftModel(m) {
        const configType = String(m && m.config_model_type || '').toLowerCase();
        if (DFLASH_DRAFTER_CONFIG_MODEL_TYPES.has(configType)) return true;
        return /(^|[-_/\s])dflash[0-9]*($|[-_/\s])/i.test(draftModelSearchText(m));
    }
    function isVlmMtpDraftModel(m) {
        const configType = String(m && m.config_model_type || '').toLowerCase();
        if (configType) return VLM_MTP_DRAFTER_CONFIG_MODEL_TYPES.has(configType);
        return /assistant|(^|[-_/\s])mtp($|[-_/\s])/i.test(draftModelSearchText(m));
    }
    function isSpecPrefillDraftModel(m) {
        return !isDflashDraftModel(m) && !isVlmMtpDraftModel(m);
    }
    function draftCandidates(models, selectedId, filterFn) {
        const base = (models || []).filter(m => isDraftModelBaseCandidate(m, selectedId));
        const filtered = base.filter(filterFn);
        return filtered.length > 0 ? filtered : base;   // fallbackToBase default
    }
    const specprefillCandidates = (models, selectedId) =>
        draftCandidates(models, selectedId, isSpecPrefillDraftModel);
    const dflashCandidates = (models, selectedId) =>
        draftCandidates(models, selectedId, isDflashDraftModel);
    const vlmMtpDrafters = (models, selectedId) =>
        draftCandidates(models, selectedId, isVlmMtpDraftModel);

    /* ---- profile file emulation: model_profiles.json + model_settings.json
       and global_templates.json layout, matching what the real server writes
       (version+profiles{model_id:{name:{...}}} / version+models{id:{...}}). */
    function profileRecord(name, displayName, description, settings, sourceTemplate, exposeAsModel, apiName, now) {
        const ts = now || new Date().toISOString();
        return { name, display_name: displayName || name, api_name: apiName || null,
                 description: description || '', created_at: ts, updated_at: ts,
                 settings, source_template: sourceTemplate || null,
                 expose_as_model: !!exposeAsModel };
    }

    /* ---- server payload adaptation ----
       The editor models the CURRENT upstream schema (62171bdf renamed
       mtp_num_draft_tokens -> mtp_adaptive_max_depth + mtp_fixed_depth),
       but the RUNNING omlx may predate that rename and its PUT body model
       is extra='forbid' — an unknown key 422s the whole save. When the
       server does not know the new name, translate back to the legacy one
       (identical semantics: both are the adaptive draft-depth ceiling).
       fields = accepted ModelSettingsRequest property names, or null when
       the server schema is unknown (then send as modeled). */
    function adaptToServerPayload(payload, fields) {
        let out = payload;
        if (fields && !fields.has('mtp_adaptive_max_depth')) {
            out = Object.assign({}, out);
            if ('mtp_adaptive_max_depth' in out) {
                out.mtp_num_draft_tokens = out.mtp_adaptive_max_depth;
                delete out.mtp_adaptive_max_depth;
            }
            // fixed depth has no legacy equivalent — drop it (null anyway:
            // 62171bdf retired the fixed-depth select, buildPayload clears it)
            delete out.mtp_fixed_depth;
        }
        return dropPostTipKeys(out, fields);
    }
    /* SYNC-1 (upstream 3c39990): a key the editor models that only the NEW
       ModelSettingsRequest accepts. The running keg may predate it and its
       body model is extra='forbid' — the mere key 422s the save. When the
       live schema is known and lacks it, omit (omission = "keep"). The
       payload shape AND the profile-override shape both pass through here. */
    const POST_TIP_MSR_KEYS = [
        // SYNC-1 fire 18 (upstream f6897ff #5065): a keg older than the tip has
        // no Prefill Accelerator fields, and its ModelSettingsRequest is
        // extra='forbid' — the pair must be dropped there, never sent as null.
        'prefill_helper_node_id', 'prefill_helper_layers',
        // assistant-prefill build patch (not upstream yet): a keg without it
        // 422s the key, so drop it there.
        'assistant_prefill'];
    function dropPostTipKeys(obj, fields) {
        if (!fields) return obj;
        let out = obj;
        for (const k of POST_TIP_MSR_KEYS) {
            if ((k in out) && !fields.has(k)) {
                if (out === obj) out = Object.assign({}, out);
                delete out[k];
            }
        }
        return out;
    }
    // The same rename seen through the EDITOR STATE shape (profile
    // overrides hold select strings like '4', not payload ints). The old
    // server's ModelSettings.from_dict silently DROPS the unknown key —
    // without this translation a profile's MTP depth would never apply.
    function adaptToServerSettings(settings, fields) {
        if (!fields) return settings;
        if (fields.has('mtp_adaptive_max_depth'))
            return dropPostTipKeys(settings, fields);   // only the qwen4 gate
        const out = Object.assign({}, settings);
        if (out.mtp_adaptive_max_depth != null) {
            out.mtp_num_draft_tokens = Math.max(1,
                parseInt(out.mtp_adaptive_max_depth, 10) || 3);
        }
        delete out.mtp_adaptive_max_depth;
        delete out.mtp_fixed_depth;
        return dropPostTipKeys(out, fields);
    }

    /* Request-time settings a profile can carry (classic's
       UNIVERSAL_PROFILE_FIELDS: the server merges exactly these per request;
       engine keys belong to runtimeDiff). The editor tags a profile row
       '(= base)' when its stored value equals the base's effective value
       (eqBase). There is no request-divergence warning: profiles differ
       from the base on purpose (owner 2026-12-15). */
    const REQUEST_DIFF_KEYS = [
        'max_context_window', 'max_tokens', 'temperature', 'top_p', 'top_k',
        'min_p', 'repetition_penalty', 'presence_penalty', 'force_sampling',
        'enable_thinking', 'cache_reasoning_output',
        'thinking_budget_enabled', 'thinking_budget_tokens',
        'reasoning_parser', 'guided_grammar_enabled', 'guided_grammar',
        'assistant_prefill', 'max_tool_result_tokens',
        // SYNC-1 run 34 (upstream 69abd86f #5562): the whole family rides
        // profiles and every request carries its own values (server
        // _specprefill_kwargs) — an alias differs on activation, drafter,
        // keep rate or threshold without touching the shared engine.
        'specprefill_enabled', 'specprefill_draft_model',
        'specprefill_keep_pct', 'specprefill_threshold',
    ];
    function _reqNullish(v) { return v === null || v === undefined || v === ''; }
    function _reqEq(a, b) {
        if (a === b) return true;
        if (typeof a === 'number' || typeof b === 'number') return _rawEq(a, b);
        if (typeof a === 'object' && typeof b === 'object')
            return _stable(a) === _stable(b);
        return false;
    }
    // JSON.stringify keeps insertion order — kwargs dicts written by
    // different code paths would compare unequal on key order alone
    function _stable(v) {
        if (v === null || v === undefined) return 'null';
        if (Array.isArray(v)) return '[' + v.map(_stable).join(',') + ']';
        if (typeof v === 'object')
            return '{' + Object.keys(v).sort().map(k =>
                JSON.stringify(k) + ':' + _stable(v[k])).join(',') + '}';
        return JSON.stringify(v);
    }
    /* The value a settings key EFFECTIVELY holds: the stored value, else the
       server-reported fallback (effDefault) when model+gs are given. null =
       'cannot say' — callers must then claim nothing. */
    function _reqEff(v, k, model, gs) {
        if (!_reqNullish(v)) return v;
        if (!model && !gs) return null;
        const d = effDefault(k, model, gs);
        return d && d.value !== undefined && d.value !== null ? d.value : null;
    }
    /* REQ-DIV display: does a profile's STORED value equal the base's
       EFFECTIVE value (i.e. the snapshot currently behaves like
       inheritance)? Strict rule without server data (stored-vs-stored);
       with model+gs the base side may resolve through effDefault. Equal
       snapshot rows are dimmed with an '(= base)' tag; when the base moves,
       the tag lifts (it compares against the ORIGINAL base, so a queued
       edit shows the drift). */
    function eqBase(val, baseVal, k, model, gs) {
        if (_reqNullish(val)) return false;
        if (!_reqNullish(baseVal)) return _reqEq(val, baseVal);
        const e = _reqEff(baseVal, k, model, gs);
        return e !== null && _reqEq(val, e);
    }

    /* EFF-1 (upstream #4416 era): the value a field FALLS BACK to when the
       model has none stored — pure re-export of what the server already
       reports (admin model entry + global-settings). Never a JS-side
       re-implementation of engine logic: keys the API does not report
       (min_p, presence_penalty) return null and keep the bare '(default)'
       placeholder. Returns {kind, ...payload} so the host localizes. */
    function effDefault(key, model, gs) {
        const s = (gs && gs.sampling) || {};
        // The engine has an OCR defaults tier between model settings and
        // global that the API does NOT expose. #4416 seeds
        // temperature/top_p/top_k/repetition_penalty into stored settings at
        // discovery (SAMPLING_SETTING_KEYS), so those never reach the OCR
        // tier — but max_tokens is NOT seeded, so an OCR model can be
        // silently clamped there. Claim nothing for max_tokens on OCR
        // models; the bare '(default)' placeholder stays.
        const ocr = ((model && model.config_model_type) || '')
            .toLowerCase().replace(/-/g, '_').includes('ocr');
        if (key === 'max_context_window') {
            const native = model && model.model_context_length;
            const policy = Number(s.max_context_window_policy) || 0;
            if (native != null)
                // CW-1 (user 2026-10-14): when the POLICY is the binding tier
                // the number comes from the server's global setting, not the
                // model's config.json — labelling it 'model config' was a lie
                // (config.json said 262144, the clamp showed 256000). Same
                // value the server computes (min(native, policy)); only the
                // HONEST KIND changes.
                return policy > 0 && policy < native
                    ? { kind: 'policy_clamp', value: policy }
                    : { kind: 'model_config', value: native };
            if (s.max_context_window != null)
                return { kind: 'global_default', value: s.max_context_window };
            return null;
        }
        if (key === 'max_tokens')
            return (!ocr && s.max_tokens != null)
                ? { kind: 'global_default', value: s.max_tokens } : null;
        // SYNC-1 run 91 (upstream 271ff8779 #7312): classic's placeholder for
        // the per-model request limit IS the global scheduler limit
        // (_modal_model_settings.html:441), so claim that as the fallback.
        if (key === 'max_concurrent_requests') {
            const sch = (gs && gs.scheduler) || {};
            return sch.max_concurrent_requests != null
                ? { kind: 'global_default', value: sch.max_concurrent_requests } : null;
        }
        if (key === 'ttl_seconds') {
            if (model && model.pinned) return { kind: 'pinned' };
            const t = gs && gs.idle_timeout && gs.idle_timeout.idle_timeout_seconds;
            return t ? { kind: 'global_ttl', seconds: t } : { kind: 'no_ttl' };
        }
        // REQ-DIV support: an unset enable_thinking falls back to the model's
        // OWN default, which the admin entry reports (thinking_default) —
        // resolve it when present, claim nothing when absent.
        if (key === 'enable_thinking') {
            const td = model && model.thinking_default;
            return td === true || td === false
                ? { kind: 'model_config', value: td } : null;
        }
        if (['temperature', 'top_p', 'top_k', 'repetition_penalty'].includes(key)
                && s[key] != null)
            return { kind: 'global_default', value: s[key] };
        return null;    // not reported by the server — no claim made
    }

    return { DIFFUSION_CONFIG_MODEL_TYPES, DIFFUSION_UNSUPPORTED_PROFILE_FIELDS,
             DIFFUSION_UNSUPPORTED_CT_KWARGS, REASONING_EFFORT_PRESETS,
             MODEL_TYPE_OPTIONS, VLM_MTP_DRAFTER_CONFIG_MODEL_TYPES,
             DFLASH_DRAFTER_CONFIG_MODEL_TYPES,
             llmLike, TYPE_ONLY_KEYS, stickyForType,
             normType,
             isDiffusion, isA8PrefillModel, showsA8Prefill,
             a8PrefillOn, cedPrefillOn, DSA_MODEL_TYPES,
             coerceKwargValue, buildCtKwargEntries,
             kwargIdentity, mergeRawKwargs,
             buildState, validate, buildPayload, adaptToServerPayload,
             adaptToServerSettings,
             runtimeSignature, runtimeDiff, sigMasterKey, RUNTIME_SETTING_KEYS,
             specprefillEffectiveDraft, specprefillQueuedRebuild,
             specprefillReloadPossible,
             YARN_MODEL_TYPES, yarnFamily, yarnFactor, ctxRebuilds,
             effDefault, eqBase, REQUEST_DIFF_KEYS,
             isDflashDraftModel, isVlmMtpDraftModel, isSpecPrefillDraftModel,
             specprefillCandidates, dflashCandidates, vlmMtpDrafters,
             profileRecord, GiB };
});
