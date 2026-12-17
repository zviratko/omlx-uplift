/* Uplift core: pure, testable functions. No DOM, no network.
   Dual-export: browser global `UpliftCore`, Node module for tests. */
(function (root, factory) {
    if (typeof module !== 'undefined' && module.exports) module.exports = factory();
    else root.UpliftCore = factory();
})(typeof self !== 'undefined' ? self : this, function () {
'use strict';

const num = x => (typeof x === 'number' && Number.isFinite(x) && x >= 0) ? x : null;
const r = (v, d) => v === null ? null : Math.round(v * 10 ** d) / 10 ** d;
const clampRatio = (a, b) => (a === null || !(b > 0)) ? null : Math.min(100, a / b * 100);

const PRESSURES = ['ok', 'soft', 'hard'];
const STATES = ['Idle', 'Loading', 'Prefilling', 'Generating', 'Active'];

function modelState(m) {
    if (m.is_loading) return 'Loading';
    if (Array.isArray(m.prefilling) && m.prefilling.length) return 'Prefilling';
    if (Array.isArray(m.generating) && m.generating.length) return 'Generating';
    if ((m.active_requests || 0) > 0) return 'Active';
    return 'Idle';
}

/* Normalize the raw /admin/api/stats payload into a flat snapshot.
   Every field is either a finite number/string or null — UI never has to guard. */
function normalize(raw) {
    raw = raw || {};
    const a = raw.active_models || {}, c = raw.runtime_cache || {}, p = a.memory_pressure || {};
    const memUsed = num(a.model_memory_used), memMax = num(a.model_memory_max);
    return {
        time: Date.now(),
        genTps: num(raw.avg_generation_tps),
        prefillTps: num(raw.avg_prefill_tps),
        requests: num(raw.total_requests),
        totalTokens: num(raw.total_tokens_served),
        // U25/U28: total input (prompt) tokens — upstream already ships
        // the counter (server_metrics _build_snapshot), normalize just
        // never mapped it.
        promptTokens: num(raw.total_prompt_tokens),
        completionTokens: num(raw.total_completion_tokens),
        cachedTokens: num(raw.total_cached_tokens),
        cacheEfficiency: num(raw.cache_efficiency),
        uptime: num(raw.uptime_seconds),
        active: num(a.total_active_requests),
        waiting: num(a.total_waiting_requests),
        memUsed: memUsed, memMax: memMax,
        memPercent: clampRatio(memUsed, memMax),
        pressure: PRESSURES.includes(p.pressure_level) ? p.pressure_level : null,
        // U29: GLOBAL hot (RAM) cache — upstream aggregates these on the
        // runtime_cache payload itself (admin/routes.py: hot_cache_size_bytes
        // summed, hot_cache_max_bytes = the single process-wide budget).
        hotCacheBytes: num(c.hot_cache_size_bytes),
        hotCacheMaxBytes: num(c.hot_cache_max_bytes),
        // SSD (disk) cache totals — the SAME runtime_cache figures classic's
        // own cache gauge plots (dashboard.js: total_size_bytes /
        // disk_max_bytes), so no new server work: they ride every stats
        // poll. Semantics (the U39 caveat): the per-model scoped sums of
        // LOADED models while serving; a full cache-directory scan while
        // nothing is loaded; splash dirs always scanned. The card labels
        // this truthfully (tooltip) — never re-derive it by summing
        // cacheModels, that was the old lie.
        ssdCacheBytes: num(c.total_size_bytes),
        ssdCacheMaxBytes: num(c.disk_max_bytes),
        // e6d5989 mirror: the server turns the SSD cache OFF itself when
        // its directory was unavailable at start. The figure stays 0 then,
        // which would read like an empty-but-working cache — classic shows
        // a banner instead, so we carry the verdict and label the truth.
        ssdUnavailable: c.ssd_cache_unavailable === true,
        ssdCacheDir: typeof c.ssd_cache_dir === 'string' ? c.ssd_cache_dir : null,
        // Per-model runtime cache rows (SSD cache + hot cache sizes).
        cacheModels: (Array.isArray(c.models) ? c.models : []).map(cm => ({
            id: String(cm.id || '?'),
            totalBytes: num(cm.total_size_bytes),
            hotBytes: num(cm.hot_cache_size_bytes),
            hotMaxBytes: num(cm.hot_cache_max_bytes),
        })),
        models: (Array.isArray(a.models) ? a.models : []).map(m => ({
            id: String(m.id || 'Unnamed model'),
            size: num(m.actual_size),
            sizeText: typeof m.actual_size_formatted === 'string' ? m.actual_size_formatted : '',
            pinned: m.pinned === true,
            active: num(m.active_requests) || 0,
            idleSeconds: num(m.idle_seconds),
            state: STATES.includes(modelState(m)) ? modelState(m) : 'Idle',
            // U16-rework: engine DFlash speculation observability (classic
            // 'dflash' block — null on non-DFlash engines); the IN-FLIGHT
            // card mirrors classic's model-level sub-row from it.
            dflash: (m.dflash && typeof m.dflash === 'object') ? m.dflash : null,
            // VOICE-15: vanilla's non-scheduler work rows (transcribing,
            // realtime sessions, synthesizing, audio processing, embedding,
            // reranking, deciding). The fast stats tier keeps them live;
            // the IN-FLIGHT card paints a sub-row instead of the Idle line.
            activities: (Array.isArray(m.activities) ? m.activities : [])
                .map(a => ({ kind: String((a && a.kind) || ''),
                             detail: String((a && a.detail) || ''),
                             elapsed: num(a && a.elapsed_seconds) }))
                .filter(a => a.kind || a.detail),
            // Live per-request rows: kept raw-ish (guarded) for the request panel
            // and the client-side percentile tracker.
            prefilling: (Array.isArray(m.prefilling) ? m.prefilling : []).map(p => ({
                rid: String(p.request_id || ''),
                prompt: num(p.prompt_tokens ?? p.prompt_length ?? p.num_prompt_tokens),
                progress: p.progress >= 0 && p.progress <= 1 ? p.progress : null,
                // IN-FLIGHT prefill bar: raw counters + cached prefix when the
                // engine reported it (specprefill rows); null otherwise.
                processed: num(p.processed), total: num(p.total),
                elapsed: num(p.elapsed), speed: num(p.speed), eta: num(p.eta),
                cached: Number.isFinite(p.cached_tokens) ? num(p.cached_tokens) : null,
                // U16-rework: the engine names the actual per-request phase
                // (specprefill_scoring/_sparse/_system, classic 'prefill').
                // Badge text keys off THIS, not a model-level setting.
                phase: typeof p.phase === 'string' ? p.phase : '',
                detail: typeof p.detail === 'string' ? p.detail : '',
                // U22 extras mapped from the engine (specprefill draft.py:251);
                // U42: the feed shows only 'selected' (draft selected/generated),
                // scored/keep_percent stay mapped but unused by design.
                scored: Number.isFinite(p.scored_tokens) ? num(p.scored_tokens) : null,
                selected: Number.isFinite(p.selected_tokens) ? num(p.selected_tokens) : null,
                keepPct: Number.isFinite(p.keep_percent) ? num(p.keep_percent) : null,
            })).filter(p => p.rid),
            waiting: (Array.isArray(m.waiting) ? m.waiting : []).map(w => ({
                rid: String(w.request_id || ''),
                pos: num(w.queue_position),
                waited: num(w.elapsed_seconds),
                prompt: num(w.prompt_tokens),
            })).filter(w => w.rid),
            generating: (Array.isArray(m.generating) ? m.generating : []).map(g => ({
                rid: String(g.request_id || ''),
                prompt: num(g.prompt_tokens),
                generated: num(g.generated_tokens) || 0,
                tps: num(g.tokens_per_second),
                elapsed: num(g.elapsed_seconds),
            })).filter(g => g.rid),
        })),
        // Server-side full-population request stats (mock / future backend).
        // Passed through guarded: unknown backends simply omit the key.
        requestStats: raw.request_stats && typeof raw.request_stats === 'object'
            ? raw.request_stats : null,
    };
}

function pruneOlderThan(history, cutoffMs) {
    let drop = 0;
    while (drop < history.length && history[drop].time < cutoffMs) drop++;
    if (drop) history.splice(0, drop);
    return history;
}

/* ---------------- per-request percentile tracker ----------------
   uPlot can only show what the server kept: hourly aggregates (averages).
   Percentiles of per-request sizes do not exist server-side, so we build
   them client-side from in-flight request rows while the page is open. */
function createRequestTracker(maxSamples) {
    const cap = maxSamples || 2000;
    const inflight = new Map();          // rid -> last observed {model, prompt, generated}
    const samples = { prompt: [], completion: [] };
    function record(metric, value) {
        if (value === null || value <= 0) return;
        samples[metric].push(value);
        if (samples[metric].length > cap) samples[metric].shift();
    }
    return {
        samples,
        observe(snapshot) {
            const seen = new Set();
            for (const m of snapshot.models) {
                for (const row of [...(m.prefilling || []), ...(m.generating || [])]) {
                    seen.add(row.rid);
                    const prev = inflight.get(row.rid) || {};
                    inflight.set(row.rid, {
                        model: m.id,
                        prompt: row.prompt ?? prev.prompt ?? null,
                        generated: row.generated ?? prev.generated ?? 0,
                    });
                }
            }
            // A rid that vanished finished between two polls: log its final size.
            for (const [rid, info] of inflight) {
                if (!seen.has(rid)) {
                    record('prompt', info.prompt);
                    record('completion', info.generated);
                    inflight.delete(rid);
                }
            }
        },
        inflightCount: () => inflight.size,
    };
}

/* Linear-interpolated percentile over an unsorted array. p in [0,100]. */
function percentile(values, p) {
    if (!values.length) return null;
    const s = values.slice().sort((a, b) => a - b);
    const idx = (Math.min(100, Math.max(0, p)) / 100) * (s.length - 1);
    const lo = Math.floor(idx), hi = Math.ceil(idx);
    return lo === hi ? s[lo] : s[lo] + (s[hi] - s[lo]) * (idx - lo);
}
function mean(values) {
    if (!values.length) return null;
    return values.reduce((a, b) => a + b, 0) / values.length;
}

/* ---------------- layout settings ---------------- */
/* v2 = the classic (#3694) GridStack era. The layout lives in a SEPARATE
   blob from the old v1 key (which held the dead order/cols model); v2
   holds { width, blocks } in grid units + the settings that survived the
   redesign. Old v1 blob is dead bytes (same no-migration tradeoff as
   F-020). */
const LAYOUT_KEY = 'omlx-uplift-layout-v2';
const LAYOUT_DEFAULTS = { chartWindowSec: 300, intervalMs: 1000, logsHideDebug: true, liveFeed: true, percentile: 'p95', tpsSmooth: 3, collapsed: {}, metricWin: {} };
const LAYOUT_WINDOWS = [60, 300, 900, 3600, 21600, 86400, 604800, 2592000];
const LAYOUT_INTERVALS = [500, 1000, 2000, 5000];
const LAYOUT_PERCENTILES = ['p50', 'p90', 'p95', 'p99'];
/* Throughput smoothing levels (centered-mean window in SAMPLES, live 2 Hz
   and stored 5 s points of short windows alike — see tpsWindowed):
   1 = off, 3 = light (FAST-1's historic fixed k), 5, 9. */
const LAYOUT_SMOOTHES = [1, 3, 5, 9];
/* Metric catalogue — each entry becomes its own dashboard card (block id
   met-<key with . _ -> ->). `key` is what the collector persists
   (metrics.sqlite3); `fmt` picks the value formatter; `hourly` marks keys
   whose pre-uplift history can be derived from vanilla's hourly rollups
   (so 30d windows are not blank before uplift's install day).
   engines.loaded stays collected but is NOT a card: it counted every
   catalog entry (20) whether resident or not — see collector fix; it was
   removed from the board per user 2026-09-18. */
const EXPLORE_METRICS = [
    { key: 'avg_generation_tps', hourly: true },
    // U31/U32: avg_prefill_tps card retired (near-duplicate of input tok/s —
    // see U31 verdict). The key stays COLLECTED (chart prefill line, U19
    // pfx card series reference it); it is just no longer a card/tray entry.
    { key: 'rate.completion_tokens_s', hourly: true },
    { key: 'rate.prompt_tokens_s', hourly: true },
    { key: 'rate.requests_s', hourly: true },
    { key: 'cache_efficiency', hourly: true, fmt: 'pct' },
    // U32: engines.active_requests card retired (in-flight card + Requests
    // tile already show active/waiting). Still collected.
    // engines.loaded stays collected but is NOT a card (U35): it counted
    // every catalog entry whether resident or not, and the Activity card
    // lists models with live state anyway.
    // U11: live system memory (psutil virtual_memory, same source as
    // classic's memory card). Retired the flat phys_footprint cards
    // (mem.percent / mem.used_bytes): the series are still collected.
    // U33: sys.percent + sys.total_bytes cards retired — merged into the
    // memory card below (limit vs used). sys.percent stays COLLECTED
    // (cache-card meter thresholds read the % line via metrics/latest).
    { key: 'sys.used_bytes', fmt: 'bytes', titleKey: 'sys.memory', series: [
        { key: 'sys.used_bytes', fmt: 'bytes' },
        { key: 'sys.total_bytes', fmt: 'bytes' },
    ] },
    // U39: disk-cache card retired — cache.total_bytes / cache.max_bytes
    // walked only loaded models (56 GB shown vs 500+ GB on disk) and were
    // dropped from the collector entirely; the keys stay in old stores but
    // nothing reads them anymore.
    // U19 (tray-only — never in DEFAULT_BLOCKS): multi-series defs carry a
    // `series` array; the primary key (def.key) drives the block id, title
    // and the big readout. `axis:'y2'` puts a line on the right axis.
    // Flagship: token hit ratio area + realized prefill line; saved
    // tok/min rides the legend line. Reading: high area + high line = cache
    // doing work; low area + high line = cold prompts.
    // BE-prefill: the realized line is prefill.tokens_s (per-tick computed
    // rate from the tracker hooks). avg_prefill_tps is the session
    // lifetime average — near-static on a long-running server, it could
    // not show whether the cache is doing work NOW.
    { key: 'pfx.token_hit_pct', fmt: 'pct', titleKey: 'pfx.cache_savings', series: [
        { key: 'pfx.token_hit_pct', fmt: 'pct', area: true },
        { key: 'prefill.tokens_s', axis: 'y2' },
        { key: 'pfx.saved_tokens_min', legendOnly: true },
    ] },
    // Secondary efficiency: block-level lookup hit % + restored tok/min.
    { key: 'pfx.lookup_hit_pct', fmt: 'pct', titleKey: 'pfx.efficiency', series: [
        { key: 'pfx.lookup_hit_pct', fmt: 'pct' },
        { key: 'pfx.restored_tokens_min', axis: 'y2' },
    ] },
    // Spec-decode only (0 lines otherwise, honest flat line): draft tokens
    // saved + target static tokens restored (same unit, one axis).
    { key: 'spec.saved_tokens_min', titleKey: 'spec.savings', series: [
        { key: 'spec.saved_tokens_min' },
        { key: 'spec.restored_tokens_min' },
    ] },
    // MTP acceptance (native Lightning MTP) — ONE card (user 2026-10-10:
    // the depth ladder is the per-position detail of the same acceptance
    // story, not its own metric). Headline: STACKED DEPTH bands (user
    // 2026-10-10 follow-up): share of verify cycles that accepted exactly
    // 1 / 2 / 3 / 4+ draft tokens. The rejected-cycles band (cyc0) is NOT
    // drawn — with it the stack is a full partition of cycles and pinned to
    // 100% forever (user: 'it shouldn't always add to 100%'). Without it
    // the filled top edge IS the acceptance (share of cycles accepting at
    // least one draft) and floats below 100; the bands under it are the
    // depth components. Colour: one hue in an increasing-intensity ladder
    // (depth 1 faint -> depth 4+ bold) + crisp edge stroke — the four-hue
    // rainbow the user called weird. Keys stay the same collected family;
    // cyc0_pct/zero_cycles/tokens_per_cycle/cycles_s ride the pop-out
    // legend (hover values, never plotted). scale: every drawn key is % ->
    // SCALE-1 pins 0..100; stack:true = uplift_charts draws the columns as
    // uPlot bands over cumulative paths (vendor has no native stacking).
    // LEGEND-COMPACT (user 2026-10-10): ten legend rows overflow the w=8
    // card box — in the CARD the stacked bands and the secondary stats
    // drop out of the legend (hover tooltip + pop-out keep every value);
    // only mean depth and accepted tok/s stay under the graph.
    { key: 'mtp.accept_pct', fmt: 'pct', titleKey: 'mtp.acceptance', stack: true, series: [
        { key: 'mtp.cyc1_pct', fmt: 'pct', legendHide: true },
        { key: 'mtp.cyc2_pct', fmt: 'pct', legendHide: true },
        { key: 'mtp.cyc3_pct', fmt: 'pct', legendHide: true },
        { key: 'mtp.cyc4p_pct', fmt: 'pct', legendHide: true },
        { key: 'mtp.accept_pct', legendOnly: true, legendHide: true },
        { key: 'mtp.tokens_per_cycle', legendOnly: true, legendHide: true },
        { key: 'mtp.depth_avg', legendOnly: true },
        { key: 'mtp.cycles_s', legendOnly: true, legendHide: true },
        { key: 'mtp.accepted_tokens_s', legendOnly: true },
    ] },
    // "Stuck or just slow": waiting / prefilling / running depth split.
    { key: 'queue.waiting', fmt: 'count', titleKey: 'queue.depth', series: [
        { key: 'queue.waiting', fmt: 'count' },
        { key: 'queue.prefilling', fmt: 'count' },
        { key: 'queue.running', fmt: 'count' },
    ] },
    // U20/U24 (gated on macmon DATA presence): power draw + temperature.
    // The cards always exist; without samples they stay hidden (parked — no
    // slot, no tray pill) and take their default row-2 slot the moment the
    // collector reports them, same flag pattern as the header chips.
    { key: 'pwr.total_w', fmt: 'watts', gated: true, titleKey: 'pwr.draw', series: [
        { key: 'pwr.total_w', fmt: 'watts' },
        { key: 'pwr.cpu_w', fmt: 'watts' },
        { key: 'pwr.gpu_w', fmt: 'watts' },
        { key: 'pwr.ane_w', fmt: 'watts' },
    ] },
    { key: 'therm.cpu_temp_c', fmt: 'temp', gated: true, titleKey: 'therm.temp', series: [
        { key: 'therm.cpu_temp_c', fmt: 'temp' },
        { key: 'therm.gpu_temp_c', fmt: 'temp' },
        { key: 'fan.max_rpm', fmt: 'count', axis: 'y2' },
    ] },
];
const EXPLORE_KEYS = Array.from(new Set(
    EXPLORE_METRICS.flatMap(m => m.series ? m.series.map(s => s.key) : [m.key])));
function metricBlockId(key) { return 'met-' + key.replace(/[._]/g, '-'); }
function blockMetricKey(id) {
    if (!id || !id.startsWith('met-')) return null;
    return EXPLORE_KEYS.find(k => metricBlockId(k) === id) || null;
}
function loadLayout(storage) {
    let l = {};
    try { l = JSON.parse(storage.getItem(LAYOUT_KEY)) || {}; } catch (_) { /* denied storage */ }
    return {
        chartWindowSec: LAYOUT_WINDOWS.includes(l.chartWindowSec) ? l.chartWindowSec : LAYOUT_DEFAULTS.chartWindowSec,
        intervalMs: LAYOUT_INTERVALS.includes(l.intervalMs) ? l.intervalMs : LAYOUT_DEFAULTS.intervalMs,
        logsHideDebug: l.logsHideDebug !== false,
        // FAST-1: 2 Hz display feed opt-out (server stream still runs; the
        // charts just keep drawing the stored 5 s points). Default ON.
        liveFeed: l.liveFeed !== false,
        percentile: LAYOUT_PERCENTILES.includes(l.percentile) ? l.percentile : LAYOUT_DEFAULTS.percentile,
        tpsSmooth: LAYOUT_SMOOTHES.includes(l.tpsSmooth) ? l.tpsSmooth : LAYOUT_DEFAULTS.tpsSmooth,
        collapsed: (l.collapsed && typeof l.collapsed === 'object') ? { ...l.collapsed } : {},
        // Per-metric-card window overrides (block id -> seconds); absent =
        // follow chartWindowSec. The chip row of a card with an override
        // shows the override; changing THROUGHPUT/MEMORY windows never
        // moves it and vice versa (user: sections must not shift together).
        metricWin: (() => {
            const out = {};
            if (l.metricWin && typeof l.metricWin === 'object')
                for (const [id, w] of Object.entries(l.metricWin))
                    if ((EXPLORE_KEYS.some(k => metricBlockId(k) === id)
                         || id === 'chart-tps' || id === 'chart-mem')
                        && LAYOUT_WINDOWS.includes(w)) out[id] = w;
            return out;
        })(),
        // GridStack board state — geometry validation lives in
        // uplift_layout.js normalizeLayout; here just shape-guard.
        ...(typeof l.width === 'string' ? { width: l.width } : {}),
        ...(Array.isArray(l.blocks) ? { blocks: l.blocks } : {}),
        // STATUS-SPLIT: the per-view boards map ({ status, extended }, plus the
        // one-shot boardsV1 flag and the remembered bare-#status view). These
        // MUST pass through the whitelist — a dropped key here silently deletes
        // the user's boards on the next save, because saveLayout writes only
        // what loadLayout returned.
        ...(l.boards && typeof l.boards === 'object' ? { boards: l.boards } : {}),
        ...(l.boardsV1 ? { boardsV1: l.boardsV1 } : {}),
        ...(typeof l.lastStatusView === 'string' ? { lastStatusView: l.lastStatusView } : {}),
        // One-shot merge memo (uplift.js currentBlockLayout). Without this
        // pass-through every boot re-appends default blocks the user has
        // removed (F-032: removed cards resurrect on reload).
        ...(Array.isArray(l.mergedBlocks) ? { mergedBlocks: l.mergedBlocks } : {}),
    };
}
function saveLayout(storage, layout) {
    try { storage.setItem(LAYOUT_KEY, JSON.stringify(layout)); } catch (_) { /* ignore */ }
}
/* A card never spans more than the grid has columns. */
function clampSpan(span, cols) { return Math.max(1, Math.min(span, cols)); }

/* Rolling time-window history of samples (ring semantics via splice). */
function appendSample(history, sample, max) {
    history.push(sample);
    if (history.length > (max || 120)) history.splice(0, history.length - (max || 120));
    return history;
}

/* Diff two snapshots into a list of {kind, text} events for UI reactions. */
function eventsBetween(prev, next) {
    if (!prev) return [];
    const events = [];
    // Counter regression => server (re)started.
    if ((next.uptime !== null && prev.uptime !== null && next.uptime < prev.uptime) ||
        (next.requests !== null && prev.requests !== null && next.requests < prev.requests)) {
        events.push({ kind: 'restart', text: 'Server counters reset — oMLX restarted' });
    }
    const old = new Map(prev.models.map(m => [m.id, m]));
    for (const m of next.models) {
        const before = old.get(m.id);
        // ACT-SLEEP-2: a row appearing with is_loading is NOT a load — the
        // praise belongs to the Loading -> ready flip. A model that appears
        // already loaded (fast load between rebuilds) still gets model-add.
        if (!before && m.state === 'Loading')
            events.push({ kind: 'model-loading', text: `${m.id} loading`,
                          model: m.id, state: 'Loading' });
        else if (!before)
            events.push({ kind: 'model-add', text: `${m.id} loaded`, model: m.id });
        else if (before.state === 'Loading' && m.state !== 'Loading')
            events.push({ kind: 'model-add', text: `${m.id} loaded`, model: m.id });
        else if (before.state !== m.state)
            events.push({ kind: 'model-state', text: `${m.id}: ${m.state}`, model: m.id, state: m.state });
        old.delete(m.id);
    }
    for (const id of old.keys()) events.push({ kind: 'model-remove', text: `${id} unloaded`, model: id });
    if (next.requests !== null && prev.requests !== null && next.requests > prev.requests)
        events.push({ kind: 'requests', delta: next.requests - prev.requests,
                      text: `${next.requests - prev.requests} request${next.requests - prev.requests === 1 ? '' : 's'} completed` });
    if (next.pressure && prev.pressure && next.pressure !== prev.pressure)
        events.push({ kind: 'pressure', text: `Memory pressure: ${next.pressure}` });
    return events;
}

/* ---- achievements ladder (confetti candidates) --------------------
   RELAX-1 (user 2026-10-19): thresholds x10 — 10K -> 100K -> 1M -> 10M,
   then powers of 2 (20M, 40M, 80M...). The old 1K base meant a working
   server celebrated before the operator had noticed the day started.
   Same shape for both counters; the ladder is precomputed to 1e11 so
   nextMilestone() is a cheap binary search. */
const MILESTONE_LADDER = (() => {
    const l = [];
    for (let e = 4; e <= 7; e++) l.push(Math.pow(10, e));
    for (let n = 2e7; n <= 1e11; n *= 2) l.push(n);   // 20M, 40M, 80M... on the decimal 10M base
    return [...new Set(l)].sort((a, b) => a - b);
})();
/* Smallest ladder value strictly greater than v, or null past the end. */
function nextMilestone(v) {
    let lo = 0, hi = MILESTONE_LADDER.length;
    while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (MILESTONE_LADDER[mid] <= v) lo = mid + 1; else hi = mid;
    }
    return lo < MILESTONE_LADDER.length ? MILESTONE_LADDER[lo] : null;
}
/* Highest ladder value <= v (floor anchor for baselining). */
function milestoneFloorOf(v) {
    const nx = nextMilestone(v);
    if (nx === null) return MILESTONE_LADDER[MILESTONE_LADDER.length - 1];
    const i = MILESTONE_LADDER.indexOf(nx);
    return i > 0 ? MILESTONE_LADDER[i - 1] : 0;
}

/* Milestone events: exactly one hit per distinct ladder rung crossed
   (skipping rungs still celebrates the highest one, once). */
function milestonesBetween(prev, next) {
    const hits = [];
    if (!prev) return hits;
    for (const [key, label] of [['requests', 'requests processed'], ['totalTokens', 'tokens processed']]) {
        const a = prev[key], b = next[key];
        if (a === null || b === null || b <= a) continue;
        const reached = milestoneFloorOf(b);   // highest rung b now sits on
        if (reached > milestoneFloorOf(a))
            hits.push({ key, label, value: b, rung: reached });
    }
    return hits;
}

/* Settings: validated against known-good values; corrupt/absent => defaults. */
const PREFS_KEY = 'omlx-uplift-prefs-v1';
// FE-3: the pre-boot script (uplift_preboot.js) copied this key as a string
// literal; one home here, both sides import it.
const SKIN_DIR_KEY = 'omlx-uplift-skin-dir';
/* SKINDEF-1 (user 2026-10-10): Discovery One ships in the package
   (skins-example) and is the default skin — a fresh board shows it.
   prefs.theme holds a base name ('follow newest'), so the selection
   survives every crate update; the preboot script falls back to the
   built-in dark until loadSkins() resolves the stamped dir (same path
   any skin selection takes). 'auto' stays a pickable option in the
   theme menu. */
const PREFS_DEFAULTS = { theme: 'discovery-one', motion: 'auto', intervalMs: 1000, dense: false };
/* THEME-CRATES (user 2026-12-16: "why should they work differently?"):
   the only built-ins left are 'auto' (a choice, not a paint) and 'dark'
   (the engine base under every skin, and the fallback). Day and
   Enhanced are crates now, picked by base name like any skin. */
const THEMES = ['auto', 'dark'];
// Skin system: prefs.theme may also store a user-skin selection — base name
// ('night', follows newest version) or pinned 'night-<10-digit mtime>'.
// The optional '.bundled-' prefix marks engine-unpacked skins shipped in
// the uplift package (a pinned selection may name one of those dirs).
const SKIN_NAME_RE = /^(?:\.bundled-)?[a-z0-9][a-z0-9-]*(-\d{10})?$/;
/* THEME-UNIFY (user 2026-12-16): the picker is ONE list - Auto, Day,
   Night, Enhanced first, then every skin A-Z. Night IS the night-watch
   skin ("it looks better than NIGHT"); the built-in dark stays only as the
   paint underneath while that skin's sheet is not loaded, or if it is
   missing. Two crates left the package as duplicates (monitor-83 of magi,
   artelight of aperture); a saved selection follows its replacement.
   The built-in Cockpit went too (user 2026-12-16: "looks close to
   discovery one"): a saved 'cockpit' paints Discovery One. */
const NIGHT_SKIN = 'night-watch';
/* The crates behind the picker's fixed rows (Day, Night, Enhanced): they
   are not listed again in the A-Z skin list, and a missing one paints
   the built-in dark. SKIN-DAY (user 2026-12-16): Day is Aperture; the old
   Day crate lives on as the SPACEFLIGHT skin, and a saved 'light' (= a
   click on the Day row) follows the row to Aperture. */
const DAY_SKIN = 'aperture';
const ENHANCED_SKIN = 'enhanced';
const PICKER_SKINS = [DAY_SKIN, NIGHT_SKIN, ENHANCED_SKIN];
const RETIRED_THEMES = { dark: NIGHT_SKIN, light: DAY_SKIN, 'monitor-83': 'magi',
                         artelight: 'aperture', cockpit: 'discovery-one' };
/* XMAS-1 (user 2026-12-16): on 23-25 December (local date) the christmas
   skin is forced for everyone "until user changes it again": any pick in
   the window stores prefs.seasonOff = '<year>-xmas' and the override stops
   for that year. The saved theme itself is never touched, so the user's
   own choice comes back on the 26th without a click. */
const SEASON_SKIN = 'christmas';
const SEASON_OFF_RE = /^\d{4}-xmas$/;
function seasonKey(now) {
    const d = now instanceof Date ? now : new Date();
    return (d.getMonth() === 11 && d.getDate() >= 23 && d.getDate() <= 25)
        ? `${d.getFullYear()}-xmas` : null;
}
function seasonForced(prefs, now) {
    const k = seasonKey(now);
    return !!k && (prefs || {}).seasonOff !== k;
}
// base name of a selection or working-copy dir: '.bundled-' prefix and the
// -<10 digit> version suffix stripped ('.bundled-magi-3013866620' -> 'magi')
function skinBase(sel) {
    return String(sel || '').replace(/^\.bundled-/, '').replace(/-\d{10}$/, '');
}
/* The one resolver for "what does the board paint" - applyPrefs, the
   pre-paint script and the classic-embed bridge all call it, so they can
   never disagree. Returns a built-in name from THEMES or a skin selection
   (base name or pinned dir). opts: { now: Date, dark: bool (OS scheme) }. */
function resolveTheme(prefs, opts) {
    const o = opts || {};
    let t = (prefs && prefs.theme) || 'auto';
    if (seasonForced(prefs, o.now)) t = SEASON_SKIN;
    if (t === 'auto') t = o.dark ? NIGHT_SKIN : DAY_SKIN;
    const base = skinBase(t);
    if (Object.prototype.hasOwnProperty.call(RETIRED_THEMES, base)) t = RETIRED_THEMES[base];
    return t;
}
/* LOAD-1 (user 2026-12-16, MAGI "like the angel x magi invasion battle"):
   a skin hook for how hard the server works right now. The board sets
   html[data-load] to 0 (idle) .. 4 (flat out) from the live generation and
   prefill rates, each relative to the best this board has seen (a peak
   that halves every 24 h, with floors so a first tiny request does not
   read as flat out). Discrete levels, so a skin's CSS only recalculates
   when the level actually changes. Pure: the caller keeps the peak. */
const LOAD_PEAK_FLOOR = { gen: 20, prefill: 300 };
const LOAD_PEAK_HALF_LIFE_MS = 24 * 3600 * 1000;
function loadLevel(gen, prefill, peak, now) {
    const g0 = Number.isFinite(gen) && gen > 0 ? gen : 0;
    const p0 = Number.isFinite(prefill) && prefill > 0 ? prefill : 0;
    const pk = peak && typeof peak === 'object' ? peak : {};
    const age = Number.isFinite(pk.t) ? Math.max(0, now - pk.t) : 0;
    const k = Math.pow(0.5, age / LOAD_PEAK_HALF_LIFE_MS);
    const pg = Math.max(LOAD_PEAK_FLOOR.gen, (Number.isFinite(pk.gen) ? pk.gen : 0) * k, g0);
    const pp = Math.max(LOAD_PEAK_FLOOR.prefill, (Number.isFinite(pk.prefill) ? pk.prefill : 0) * k, p0);
    const r = Math.max(g0 / pg, p0 / pp);
    const level = (g0 === 0 && p0 === 0) ? 0 : r < 0.25 ? 1 : r < 0.5 ? 2 : r < 0.8 ? 3 : 4;
    return { level, peak: { gen: pg, prefill: pp, t: now } };
}
/* LOAD-2 (user 2026-12-17: two requests on a 35B model generated, the
   DIDAKTIK border stayed on the pilot tone): one board-wide peak lets a
   small fast model set the bar, and a big model then never reads as real
   work. Each loaded model also keeps its own peak; the level is the
   strongest one over the board-wide level and every working model, so a
   model at its own best reads flat out whatever ran before. models = the
   snapshot rows ({id, generating: [{tps}], prefilling: [{speed}]}); peaks
   = {modelId: peak}. Pure: the caller keeps the peaks. */
const LOAD_MODEL_PEAKS_MAX = 32;
function modelLoadLevel(models, peaks, now) {
    const src = peaks && typeof peaks === 'object' ? peaks : {};
    const out = {};
    let level = 0;
    for (const m of (Array.isArray(models) ? models : [])) {
        if (!m || typeof m.id !== 'string' || !m.id) continue;
        let gen = 0, prefill = 0;
        for (const g of (m.generating || [])) gen += Number(g && g.tps) || 0;
        for (const p of (m.prefilling || [])) prefill += Number(p && p.speed) || 0;
        if (!(gen > 0) && !(prefill > 0)) continue;
        const r = loadLevel(gen, prefill, src[m.id], now);
        out[m.id] = r.peak;
        if (r.level > level) level = r.level;
    }
    // idle models keep their peak (it decays from its own stamp); the map
    // stays bounded by dropping the oldest stamps
    const keep = Object.keys(src).filter(k => !(k in out) && src[k] && Number.isFinite(src[k].t))
        .sort((a, b) => src[b].t - src[a].t)
        .slice(0, Math.max(0, LOAD_MODEL_PEAKS_MAX - Object.keys(out).length));
    for (const k of keep) out[k] = src[k];
    return { level, peaks: out };
}
/* SHORT-REQ-1 (user 2026-12-16): live-rate maths over a livefeed column
   ({ts: [ms...], v: [...]}, server clock, change-driven: a value holds
   until the next sample). The 2 Hz generation/prefill columns are event-fed
   (request birth/cleanup hooks), so a request shorter than any snapshot
   interval still lands its tokens here. */
// Mean of the non-zero samples in the last windowMs before `now` ('average
// while working', the #5494 rule) - 0 when nothing ran in the window.
function liveMeanNonZero(col, windowMs, now) {
    if (!col || !col.ts || !col.ts.length) return 0;
    const from = now - windowMs;
    let sum = 0, n = 0;
    for (let i = col.ts.length - 1; i >= 0 && col.ts[i] >= from; i--) {
        const v = col.v[i];
        if (v > 0 && Number.isFinite(v)) { sum += v; n++; }
    }
    return n ? sum / n : 0;
}
// The current rate: the newest value holds (change-driven frames), so a
// zero newest value is idle; otherwise the HIGHEST value in the newest
// spanMs. Max, not mean: a request shorter than one 500 ms window shows as
// a partial-window rate, and a mean over the span would dilute it further.
function liveRateNow(col, spanMs) {
    if (!col || !col.ts || !col.ts.length) return 0;
    const last = col.ts.length - 1;
    if (!(col.v[last] > 0)) return 0;
    const from = col.ts[last] - spanMs;
    let best = 0;
    for (let i = last; i >= 0 && col.ts[i] >= from; i--) {
        const v = col.v[i];
        if (Number.isFinite(v) && v > best) best = v;
    }
    return best;
}
/* BUSY-1: the integral of a change-driven column over [from, to] (each
   value holds until the next sample; the newest holds up to `to`). */
function liveIntegral(col, from, to) {
    if (!col || !col.ts || !col.ts.length || !(to > from)) return 0;
    let sum = 0;
    for (let i = 0; i < col.ts.length; i++) {
        const a = Math.max(col.ts[i], from);
        const b = Math.min(i + 1 < col.ts.length ? col.ts[i + 1] : to, to);
        const v = col.v[i];
        if (b > a && Number.isFinite(v) && v > 0) sum += v * (b - a);
    }
    return sum;
}
/* Generation rate WHILE generating over the window: decoded tokens divided
   by the seconds in which at least one request was decoding (the server's
   generation.busy_s column). Exact for bursts shorter than the 500 ms
   sampling window, which a mean of window rates under-reads (a 0.4 s
   request at 316 tok/s read ~130). null when the server sends no busy
   column (older server): the caller falls back to liveMeanNonZero. */
function liveRateWhileBusy(rateCol, busyCol, windowMs, now) {
    if (!busyCol || !busyCol.ts || !busyCol.ts.length) return null;
    const from = now - windowMs;
    const busy = liveIntegral(busyCol, from, now);
    if (!(busy > 0)) return 0;
    return liveIntegral(rateCol, from, now) / busy;
}
function loadPrefs(storage) {
    let p = {};
    try { p = JSON.parse(storage.getItem(PREFS_KEY)) || {}; } catch (_) { /* storage may be denied */ }
    const out = {
        theme: (THEMES.includes(p.theme) || (typeof p.theme === 'string'
            && SKIN_NAME_RE.test(p.theme))) ? p.theme : PREFS_DEFAULTS.theme,
        motion: ['auto', 'off'].includes(p.motion) ? p.motion : PREFS_DEFAULTS.motion,
        intervalMs: [500, 1000, 2000, 5000].includes(p.intervalMs) ? p.intervalMs : PREFS_DEFAULTS.intervalMs,
        dense: p.dense === true,
    };
    if (typeof p.seasonOff === 'string' && SEASON_OFF_RE.test(p.seasonOff)) out.seasonOff = p.seasonOff;
    // F-014: tableSort was dropped by this whitelist, so a saved column
    // sort silently reset to ascending on every reload.
    if (p.tableSort && typeof p.tableSort.key === 'string'
        && (p.tableSort.dir === 1 || p.tableSort.dir === -1)) {
        out.tableSort = { key: p.tableSort.key, dir: p.tableSort.dir };
    }
    return out;
}
function savePrefs(storage, prefs) {
    try { storage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (_) { /* ignore */ }
}

/* Formatting (metric, human). */
function fmtCompact(n) {
    if (n === null) return '—';
    if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(Math.round(n * 10) / 10);
}
function fmtBytes(n) {
    // Binary units (GiB/MiB): RAM-side numbers — memory budgets, hot cache,
    // model footprints — are allocated in 1024³ blocks; decimal GB understated
    // them vs the OS instruments (user 2026-09-30).
    if (n === null) return '—';
    const g = n / 2 ** 30;
    if (g >= 10) return g.toFixed(0) + ' GiB';
    if (g >= 1) return g.toFixed(2) + ' GiB';
    return (n / 2 ** 20).toFixed(0) + ' MiB';
}
function fmtDuration(s) {
    if (s === null) return '—';
    s = Math.floor(s);
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    if (d) return `${d}d ${h}h ${m}m`;
    if (h) return `${h}h ${m}m`;
    if (m) return `${m}m ${s % 60}s`;
    return `${s}s`;
}
// one formatter for every call: toLocaleString('en-US') builds a new one
// each time, and this runs for every axis tick and counter repaint
const _intFmt = new Intl.NumberFormat('en-US');
function fmtNumber(n) { return n === null ? '—' : _intFmt.format(Math.round(n)); }

/* ---------- i18n (classic pattern: catalog + t(key); {placeholder}
   interpolation; missing key falls back to the key itself, same as
   classic's window.t). Pure state — DOM application lives in uplift.js,
   bootstrap/fetch lives in uplift.js; core stays testable. ---------- */
let _locale = { lang: 'en', strings: {} };
function setLocale(lang, strings) {
    _locale = { lang: lang || 'en', strings: strings || {} };
    return _locale;
}
function getLocale() { return _locale; }
function t(key, vars) {
    let s = _locale.strings[key];
    if (typeof s !== 'string') return key;
    if (vars) {
        s = s.replace(/\{(\w+)\}/g, (m, k) =>
            vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : m);
    }
    return s;
}
/* tf: t() with an English fallback instead of the raw key — for labels
   that live inline in JS. Missing key -> the literal you passed. */
function tf(key, fallback, vars) {
    let s = _locale.strings[key];
    if (typeof s !== 'string') return fallback;
    if (vars) {
        s = s.replace(/\{(\w+)\}/g, (m, k) =>
            vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : m);
    }
    return s;
}

/* Centered moving average over a value column (nulls skipped, not shifted):
   rate metrics are per-tick counter deltas and spike on tick-interval
   jitter; the raw line reads as noise. Averages non-null values within
   ±half samples; a column of all nulls stays null (honest absence). */
function movingAverage(vals, k) {
    if (!(k > 1) || vals.length < k) return vals;
    const half = k >> 1;
    const out = new Array(vals.length);
    for (let i = 0; i < vals.length; i++) {
        let sum = 0, n = 0;
        for (let j = Math.max(0, i - half); j <= Math.min(vals.length - 1, i + half); j++) {
            const v = vals[j];
            if (v !== null && v !== undefined) { sum += v; n++; }
        }
        out[i] = n ? sum / n : null;
    }
    return out;
}

/* Keys whose drawn series get client-side smoothing (instantaneous rate
   gauges — see movingAverage). Long windows are already avg-downsampled
   server-side; the caller skips smoothing when a bucket is in play. */
function smoothKey(key) {
    return /^(rate\.|queue\.|engines\.active_requests$)/.test(key || '');
}

/* Backfill merge: server history points (res fine|hourly) into a live
   column pair [ts[], v[]]. Drops points outside (now-window, now+slack],
   drops older live points the server covers (hourly buckets supersede
   live-ticked values), keeps live points NEWER than the newest history
   point. Returns {merged, boundary} — boundary = ts of the coarsest
   trailing run (for honest 'hourly before here' labelling), or 0. */
function mergeHistory(history, liveTs, liveVal, windowSec, now) {
    const t0 = now - windowSec * 1000;
    const tMax = now + 5000;
    let pts = [];
    if (Array.isArray(history) && history.length) {
        let sorted = true, prev = -Infinity;
        for (let i = 0; i < history.length; i++) {
            const p = history[i];
            if (!p || typeof p.ts !== 'number' || typeof p.v !== 'number' || p.ts < prev) {
                sorted = false;
                break;
            }
            prev = p.ts;
        }
        if (sorted) {
            let lo = 0, hi = history.length;
            while (lo < hi) {
                const mid = (lo + hi) >> 1;
                if (history[mid].ts <= t0) lo = mid + 1;
                else hi = mid;
            }
            let end = history.length;
            while (end > lo && history[end - 1].ts > tMax) end--;
            if (end > lo) pts = history.slice(lo, end);
        } else {
            pts = history
                .filter(p => p && typeof p.ts === 'number' && typeof p.v === 'number'
                             && p.ts > t0 && p.ts <= tMax)
                .sort((a, b) => a.ts - b.ts);
        }
    }
    const lastHistTs = pts.length ? pts[pts.length - 1].ts : 0;
    const outTs = [], outVal = [];
    let boundary = 0;
    for (let i = 0; i < pts.length; i++) {
        const p = pts[i];
        if (p.res === 'hourly' && p.ts > boundary) boundary = p.ts;
        if (outTs.length && outTs[outTs.length - 1] === p.ts) {
            outVal[outVal.length - 1] = p.v;   // same ts: history wins
            continue;
        }
        outTs.push(p.ts); outVal.push(p.v);
    }
    for (let i = 0; i < liveTs.length; i++) {
        if (liveTs[i] > lastHistTs && liveTs[i] > t0) {
            outTs.push(liveTs[i]); outVal.push(liveVal[i]);
        }
    }
    return { ts: outTs, v: outVal, boundary };
}

// FastAPI error bodies: `detail` is a string for HTTPException but an ARRAY
// of {loc,msg,...} for 422 validation errors. Stringifying the array gave
// "[object Object]" in toasts (F-019). Flatten to readable text.
function errorText(body) {
    const d = body && body.detail !== undefined ? body.detail : (body && body.error);
    if (typeof d === 'string') return d || '';
    if (Array.isArray(d)) {
        return d.map(e => {
            if (typeof e === 'string') return e;
            const loc = Array.isArray(e.loc) ? e.loc.filter(x => x !== 'body').join('.') : '';
            return (loc ? loc + ': ' : '') + (e.msg || 'invalid');
        }).join('; ');
    }
    if (d && typeof d === 'object') { try { return JSON.stringify(d); } catch (_) { return 'error'; } }
    return '';
}

return { num, r, normalize, modelState, appendSample, pruneOlderThan, eventsBetween, milestonesBetween,
         MILESTONE_LADDER, nextMilestone, milestoneFloorOf,
         createRequestTracker, percentile, mean, mergeHistory, movingAverage, smoothKey,
         setLocale, getLocale, t, tf,
         PREFS_KEY, SKIN_DIR_KEY, PREFS_DEFAULTS, THEMES, SKIN_NAME_RE, loadPrefs, savePrefs,
         NIGHT_SKIN, DAY_SKIN, ENHANCED_SKIN, PICKER_SKINS, RETIRED_THEMES, SEASON_SKIN, seasonKey, seasonForced, skinBase, resolveTheme,
         LOAD_PEAK_FLOOR, loadLevel, modelLoadLevel, liveMeanNonZero, liveRateNow, liveIntegral,
         liveRateWhileBusy,
         LAYOUT_KEY, LAYOUT_DEFAULTS, LAYOUT_WINDOWS, LAYOUT_INTERVALS, LAYOUT_PERCENTILES, LAYOUT_SMOOTHES,
         EXPLORE_METRICS, EXPLORE_KEYS, metricBlockId, blockMetricKey, loadLayout, saveLayout, clampSpan,
         fmtCompact, fmtBytes, fmtDuration, fmtNumber, errorText };
});
