/* Uplift charts section (PH2-1 stage 2 extraction from uplift.js):
   uPlot instance lifecycle, server chart history, per-card timespans and the
   metric-card engine. Plain script — loads AFTER uplift_state.js (reads the
   shared state cell) and BEFORE uplift.js, which late-binds layout-owned
   helpers (CH_GLUE.fetchJson/CH_GLUE.refitUpliftBlocks/...) through the CH_GLUE accessor.
   Exports window.Uplift.charts. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const S = window.Uplift.state;
const layout = S.layout;
const API = S.API;
const $ = D.$;
/* FAST-1: 2 Hz live display feed (uplift_livefeed.js). Every consumer
   below falls back to the stored 5 s path when the feed is absent,
   stale, or the card window is too long for the resolution to mean
   anything (livefeed owns that rule). */
const LF = window.Uplift.livefeed;
/* Boot-late bindings into uplift.js (both are hoisted function declarations
   there; these accessors resolve them at CALL time, never at load time). */
const CH_GLUE = {
    fetchJson: D.fetchJson,
    get refitUpliftBlocks() { return window.Uplift._chartGlue.refitUpliftBlocks; },
    get _blockEl() { return window.Uplift._chartGlue._blockEl; },
    get _neededUnits() { return window.Uplift._chartGlue._neededUnits; },
    get _padObserver() { return window.Uplift._chartGlue._padObserver; },
    get removeCard() { return window.Uplift._chartGlue.removeCard; },
    get applyI18n() { return window.Uplift._chartGlue.applyI18n; },
    get upLayout() { return window.Uplift._chartGlue.upLayout; },
    get revealGatedCard() { return window.Uplift._chartGlue.revealGatedCard; },
};
/* ---------------- charts ---------------- */
/* TST-1: the color/font/palette utilities live in uplift_chartkit.js (UMD,
   DOM-free, require()-able by tests). Aliased here so every existing call
   site keeps its bare name; chartColors() binds the page token reader. */
const KIT = window.UpliftChartkit;
const AXIS_FONT_PX = KIT.AXIS_FONT_PX;
const AXIS_FONT_FALLBACK = KIT.AXIS_FONT_FALLBACK;
const axisFont = KIT.axisFont;
const cssRgb = KIT.cssRgb;
const toHex2 = KIT.toHex2;
const tint = KIT.tint;
const SERIES_PALETTE_ORDER = KIT.SERIES_PALETTE_ORDER;
const SERIES_PALETTE_MAX = KIT.SERIES_PALETTE_MAX;
const seriesPalette = KIT.seriesPalette;
const ZERO_FLOOR_RANGE = KIT.ZERO_FLOOR_RANGE;
function chartColors() { return KIT.chartColors(); }

/* Remember where the mouse is hovering, by TIMESTAMP not index: setData on a
   sliding window shifts indices, which made hovered values snap to the latest
   sample after the next poll (looked like hover only worked on data points). */
const hoverTs = new WeakMap();       // chart -> hovered timestamp (ms) | null
function rememberHover(c) {
    if (c.cursor.idx === null || c.cursor.idx === undefined) { hoverTs.set(c, null); return; }
    const ts = c.data[0][c.cursor.idx];
    if (typeof ts === 'number') hoverTs.set(c, ts);
}
function restoreCursor(c) {
    const t = hoverTs.get(c);
    if (t === null || t === undefined) return;
    const xs = c.data[0];
    if (!xs.length) return;
    let i = 0, best = Infinity;
    for (let k = 0; k < xs.length; k++) {
        const d = Math.abs(xs[k] - t);
        if (d < best) { best = d; i = k; }
    }
    c.setCursor({ idx: i }, false);  // fires hooks + moves the focus point
}
const tpsData = [[], [], [], [], [], []];  // time, generation tok/s, prefill tok/s, cached tok/s (U30),
                                       // MTP accepted tok/s (mtp.accepted_tokens_s),
                                       // embedding tok/s (embedding.tokens_s)
/* POPOUT-1: uplift_popout.js registers itself here at load (registerPopout
   below); the chart redraw paths hand it the same columns they just built
   so an open pop-out stays in lockstep without this file knowing anything
   about the modal (split-module doctrine: no back-references). */
const popHooks = { ref: null };
const memData = [[], [], [], [], []];  // time, omlx used GiB, custom ceiling GiB,
                                       // iogpu wired limit GiB (U38), ALL-models
                                       // hot cache GiB (U40 — one aggregated
                                       // line replaced the top-3 per-model ones)
const MAX_POINTS = 4000;
const GIB = 2 ** -30;   // bytes -> GiB (memory chart draws GiB, user 2026-09-30)

/* Server-side chart history (uplift fine samples merged with vanilla's
   hourly rollups): backfills the live tick buffers so windows longer than
   this session — and gaps across server restarts — actually draw. Live
   ticks always win when newer than the newest history point; the coarse
   boundary gets labeled honestly in the window readout.
   ISSUE-6: the MEMORY&CACHE card used to draw ONLY the session buffer
   (memData) — switching its timeframe showed nothing before page load.
   mem.percent + cache.total_bytes now backfill from the store the same
   way throughput does. U40 (user 2026-09-30): the hot cache draws as ONE
   summed "hot cache" line (all models), not per-model lines — the top-3
   model names in the hover legend made the axis label row wrap. History
   still comes from the stable per-model 'hot.<model>' keys via
   /uplift/api/metrics/hot, summed client-side per timestamp. */
let chartHist = { gen: [], cached: [], prefill: [], mtp: [], mem: [], memLimit: [], cache: [], hot: [] };
let tpsLiveOn = false, memLiveOn = false;   // FAST-1: live-resolution draw flags (badges)   // arrays of {ts, v, res}; hot: summed all-models hot cache (GiB)
let historyDirty = true, historyLoading = false;
/* STATS-SSE age hook (additive, boot's 60 s refetch is Status-tab-gated):
   when the last FULL history actually landed. A skipped/aborted load never
   stamps it, so the next Status entry retries. */
let historyAt = 0;
function historyAge() { return historyAt ? Date.now() - historyAt : Infinity; }
/* The two shared-history cards backfill at the LARGEST window any of them
   uses (one fetch, superset cached); each card draws its own slice. */
function windowToParam() {
    let w = layout.chartWindowSec;
    for (const id of ['chart-tps', 'chart-mem'])
        if (CH_GLUE._blockEl(id)) w = Math.max(w, cardWindow(id));
    return windowParam(w);
}
/* COL-1 (user 2026-10-21): /metrics/series and /metrics/hot send columnar
   arrays [ts[], v[], res[]?] on the wire instead of [{ts, v, res}, ...]
   objects (~60% smaller JSON, no repeated key names). Unpack into the
   in-memory point list at the fetch boundary; legacy/viewer object arrays
   pass through unchanged. */
function unpackCols(c, bucketS) {
    if (!Array.isArray(c) || !c.length) return [];
    if (!Array.isArray(c[0])) return c;
    const ts = c[0], vs = c[1] || [], rs = c[2];
    const defRes = bucketS > 0 ? 'avg' : 'fine';
    const n = ts.length, out = new Array(n);
    for (let i = 0; i < n; i++)
        out[i] = { ts: ts[i], v: vs[i], res: (rs && rs[i]) || defRes };
    return out;
}
async function loadChartHistory() {
    if (historyLoading) return;
    historyLoading = true;
    try {
        const w = windowToParam();
        const [g, p, m, h] = await Promise.all([
            // BE-decode: the generation line is the momentary per-tick
            // decode rate (generation.tokens_s from the collector's
            // in-flight token deltas). avg_generation_tps — what this
            // plotted — is a SESSION-LIFETIME AVERAGE (completion/duration
            // totals since boot): a near-static ramp on a long-running
            // server, the "flat line like cumulative stats" the user
            // reported. The average stays the small card + tile.
            CH_GLUE.fetchJson(`${API}/uplift/api/metrics/series?keys=${encodeURIComponent('generation.tokens_s,rate.cached_tokens_s,mtp.accepted_tokens_s,embedding.tokens_s')}&window=${w}`).catch(() => null),
            // BE-prefill: the prefill line is the true per-tick computed
            // rate (prefill.tokens_s from the tracker event hooks) — the
            // old avg_prefill_tps is a session-lifetime average that no
            // single request can move, which is why a prefilling request
            // "didn't show at all". No hourly rollup exists for the new
            // key (vanilla's usage table has no per-phase computed count);
            // history simply starts at the uplift install.
            CH_GLUE.fetchJson(`${API}/uplift/api/metrics/series?key=prefill.tokens_s&window=${w}`).catch(() => null),
            // U38: the memory card plots omlx's OWN budget — footprint vs
            // settings ceiling vs kernel iogpu wired limit (all GB). The
            // psutil pair and disk cache left the chart (U39).
            CH_GLUE.fetchJson(`${API}/uplift/api/metrics/series?keys=${encodeURIComponent('mem.used_bytes,mem.custom_ceiling_bytes,mem.iogpu_limit_bytes')}&window=${w}`).catch(() => null),
            CH_GLUE.fetchJson(`${API}/uplift/api/metrics/hot?window=${w}`).catch(() => null),
        ]);
        const conv = a => (a && a.series
            ? unpackCols(a.series, a.bucket_s).map(x => ({ ts: x.ts * 1000, v: x.v, res: x.res })).sort((x, y) => x.ts - y.ts) : []);
        const convMap = (o, k, scale) => (o && o.series_map && o.series_map[k]
            ? unpackCols(o.series_map[k], o.bucket_s).map(x => ({ ts: x.ts * 1000, v: scale ? x.v * scale : x.v, res: x.res })).sort((x, y) => x.ts - y.ts) : []);
        // U40: sum every per-model 'hot.<model>' series into ONE aggregate
        // history column. A timestamp missing a model still sums the present
        // ones (the collector writes every loaded model each tick, so gaps
        // only shift the sum by that model's share for one bucket).
        const sumSeriesMap = (o, scale) => {
            const byTs = new Map(), resByTs = new Map();
            for (const pts of Object.values((o && o.series_map) || {}))
                for (const x of unpackCols(pts, o && o.bucket_s)) {
                    const ts = x.ts * 1000;
                    byTs.set(ts, (byTs.get(ts) || 0) + x.v * scale);
                    if (x.res === 'hourly') resByTs.set(ts, 'hourly');
                    else if (!resByTs.has(ts)) resByTs.set(ts, x.res);
                }
            return [...byTs.entries()].sort((a, b) => a[0] - b[0])
                .map(([ts, v]) => ({ ts, v: +v.toFixed(3), res: resByTs.get(ts) || 'fine' }));
        };
        // Only adopt if the window did not change mid-flight (stale-window
        // race: a slow 24h response landing over a fresh 5m selection).
        if (w === windowToParam()) {
            chartHist = { gen: convMap(g, 'generation.tokens_s'),
                          cached: convMap(g, 'rate.cached_tokens_s'),
                          mtp: convMap(g, 'mtp.accepted_tokens_s'),
                          embed: convMap(g, 'embedding.tokens_s'),
                          prefill: conv(p),
                          // U38/U40: bytes -> GiB ladder for the budget and
                          // hot-cache series (1024^3 — matches fmtBytes/GiB)
                          mem: convMap(m, 'mem.used_bytes', GIB),
                          memCeil: convMap(m, 'mem.custom_ceiling_bytes', GIB),
                          memIogpu: convMap(m, 'mem.iogpu_limit_bytes', GIB),
                          // U40: summed all-models hot cache (was per-model)
                          hot: sumSeriesMap(h, GIB) };
            historyDirty = false;
            historyAt = Date.now();   // STATS-SSE: only an ADOPTED load ages
            if (tpsChart) redrawCharts();
        } else {
            historyDirty = true;
        }
    } finally {
        historyLoading = false;
        if (historyDirty) loadChartHistory();   // a newer window was requested mid-flight
    }
}
/* Columns for the throughput chart: windowed history+live, value-aligned
   on the union of timestamps (uPlot requires one shared x column). */
function tpsWindowed() {
    const now = Date.now();
    const win = cardWindow('chart-tps');
    const liveOn = LF.liveForWindow(win);
    tpsLiveOn = liveOn && ((LF.liveUsable('generation.tokens_s'))
                           || (LF.liveUsable('prefill.tokens_s')));
    // SMOOTH-1 (user 2026-10-10): the smoothing level is a control, not a
    // constant. layout.tpsSmooth ∈ {1,3,5,9} samples (1 = off); the default
    // 3 reproduces FAST-1's fixed k. Each column is smoothed IN ITS OWN
    // CADENCE — the live 2 Hz stretch at k×0.5 s, stored 5 s points at
    // k×5 s — never one mean across both (the mixed-cadence blur FAST-1
    // warns about). A stored-cadence series only gets the stored treatment
    // when it is the ONLY cadence drawn this frame (gen/prefill with no
    // live twin) — otherwise the stored prefix stays raw next to the
    // smoothed live tail, exactly as before. Windows >1 h are already
    // averaged server-side by the series downsample; smoothing there would
    // be double-averaging, so the control is honest about being inert.
    const kS = C.LAYOUT_SMOOTHES.includes(layout.tpsSmooth) ? layout.tpsSmooth : 1;
    const sm = v => (kS > 1 ? C.movingAverage(v, kS) : v);
    const storedOk = kS > 1 && win <= 3600;
    const livePair = key => {
        const c = LF.liveCol(key);
        return c ? { ts: c.ts, v: sm(c.v) } : null;
    };
    const genL = liveOn && LF.liveUsable('generation.tokens_s') ? livePair('generation.tokens_s') : null;
    const preL = liveOn && LF.liveUsable('prefill.tokens_s') ? livePair('prefill.tokens_s') : null;
    let g = genL ? C.mergeHistory(chartHist.gen, genL.ts, genL.v, win, now)
        : C.mergeHistory(chartHist.gen, tpsData[0], tpsData[1], win, now);
    let p = preL ? C.mergeHistory(chartHist.prefill, preL.ts, preL.v, win, now)
        : C.mergeHistory(chartHist.prefill, tpsData[0], tpsData[2], win, now);
    if (!genL && storedOk) g = { ts: g.ts, v: sm(g.v) };
    if (!preL && storedOk) p = { ts: p.ts, v: sm(p.v) };
    // U30: cached input rides the same union column (dotted prefill line).
    // FAST-1 keeps it on the 5 s path deliberately: its source counter is
    // fed at request COMPLETION — a faster line would only repeat values.
    let k = C.mergeHistory(chartHist.cached || [], tpsData[0], tpsData[3], win, now);
    // SMOOTH-2/3: MTP accepted tok/s is fast-capable now (per-channel
    // drain in mtp_sampler). It stacks under generation as the speculation
    // slice of the total — a 5 s step edge next to the 2 Hz top line would
    // read as a tearing chart, so it prefers its live twin exactly like
    // generation does; the stored 5 s prefix stays raw next to the live
    // tail (per-cadence smoothing doctrine unchanged).
    const mtpL = liveOn && LF.liveUsable('mtp.accepted_tokens_s') ? livePair('mtp.accepted_tokens_s') : null;
    let m = mtpL ? C.mergeHistory(chartHist.mtp || [], mtpL.ts, mtpL.v, win, now)
        : C.mergeHistory(chartHist.mtp || [], tpsData[0], tpsData[4], win, now);
    if (!mtpL && storedOk) m = { ts: m.ts, v: sm(m.v) };
    if (storedOk) k = { ts: k.ts, v: sm(k.v) };
    // Embedding work rate (the reported bug: encoder forwards never
    // entered gen/prefill — separate engine path, separate hooks). Its
    // own key, its own line; fast-capable like its prefill neighbour.
    const embL = liveOn && LF.liveUsable('embedding.tokens_s') ? livePair('embedding.tokens_s') : null;
    let eb = embL ? C.mergeHistory(chartHist.embed || [], embL.ts, embL.v, win, now)
        : C.mergeHistory(chartHist.embed || [], tpsData[0], tpsData[5], win, now);
    if (!embL && storedOk) eb = { ts: eb.ts, v: sm(eb.v) };
    const ts = [...new Set(g.ts.concat(p.ts, k.ts, m.ts, eb.ts))].sort((a, b) => a - b);
    const gi = new Map(g.ts.map((t, i) => [t, g.v[i]]));
    const pi = new Map(p.ts.map((t, i) => [t, p.v[i]]));
    const ki = new Map(k.ts.map((t, i) => [t, k.v[i]]));
    const mi = new Map(m.ts.map((t, i) => [t, m.v[i]]));
    const bi = new Map(eb.ts.map((t, i) => [t, eb.v[i]]));
    return [ts, ts.map(t => (gi.has(t) ? gi.get(t) : null)),
                ts.map(t => (pi.has(t) ? pi.get(t) : null)),
                ts.map(t => (ki.has(t) ? ki.get(t) : null)),
                ts.map(t => (mi.has(t) ? mi.get(t) : null)),
                ts.map(t => (bi.has(t) ? bi.get(t) : null))];
}
/* U40 (user 2026-09-30): the per-model top-3 hot-cache lines are GONE. The
   model names in the hover legend forced the value row to wrap onto a
   second line, and three lines told the user nothing the sum does not:
   the card now draws ONE aggregated "hot cache" line (all models combined)
   over a single session buffer. The old id-keyed hotLive Map / pickHotIds
   ranking / cacheSeriesIds membership machinery retired with it. */
const hotLive = { ts: [], v: [] };   // summed all-models hot cache, GiB
/* Columns for the memory card (U38 axes, U40 hot-cache merge): one GiB
   axis — omlx footprint vs the settings ceiling vs the kernel iogpu wired
   limit — plus ONE summed hot-cache line. All series backfill from the
   store and merge with their live buffers. The two limit lines are flat
   constants; absent (null) whenever the limit is unset — never a fake zero. */
function memWindowed() {
    const now = Date.now();
    const win = cardWindow('chart-mem');
    // FAST-1: only the USED-memory line has a live twin — the ceilings are
    // kernel constants (60 s server cache) and the hot-cache gauge stays
    // on the 5 s path; faster sampling of a constant is fake resolution.
    memLiveOn = LF.liveForWindow(win) && LF.liveUsable('mem.used_bytes');
    const mm = memLiveOn
        ? C.mergeHistory(chartHist.mem, LF.liveCol('mem.used_bytes').ts,
                         LF.liveCol('mem.used_bytes').v.map(b => +(b * GIB).toFixed(3)),
                         win, now)
        : C.mergeHistory(chartHist.mem, memData[0], memData[1], win, now);
    const ml = C.mergeHistory(chartHist.memCeil || [], memData[0], memData[2], win, now);
    const cc = C.mergeHistory(chartHist.memIogpu || [], memData[0], memData[3], win, now);
    const hot = C.mergeHistory(chartHist.hot || [], hotLive.ts, hotLive.v, win, now);
    const ts = [...new Set(mm.ts.concat(ml.ts, cc.ts, hot.ts))].sort((a, b) => a - b);
    const mmI = new Map(mm.ts.map((t, i) => [t, mm.v[i]]));
    const mlI = new Map(ml.ts.map((t, i) => [t, ml.v[i]]));
    const ccI = new Map(cc.ts.map((t, i) => [t, cc.v[i]]));
    const hi = new Map(hot.ts.map((t, i) => [t, hot.v[i]]));
    return [ts,
        ts.map(t => (mmI.has(t) ? mmI.get(t) : null)),
        ts.map(t => (mlI.has(t) ? mlI.get(t) : null)),
        ts.map(t => (ccI.has(t) ? ccI.get(t) : null)),
        ts.map(t => (hi.has(t) ? hi.get(t) : null))];
}

/* Old positional memWindowed (hot1/hot2/hot3 columns) and the per-model
   top-3 series retired — the merged version above draws ONE summed
   hot-cache line (U40). */
function seriesValue(v) {
    return v === null || v === undefined ? '—' : C.fmtCompact(v);
}
function line(label, colorVar, fill, scale) {
    const col = chartColors()[colorVar];
    return { label, scale: scale || 'y', stroke: col, width: 2,
             fill: fill ? tint(col, '22') : undefined,
             // BUG-4: bridge cadence-sized null runs (union x column mixes
             // 2 Hz live + 5 s stored stamps); real stalls stay clipped.
             gaps: KIT.gapBridge(),
             points: { show: false }, value: seriesValue };
}
/* Cached Intl.DateTimeFormat instances for axis ticks, legend Time row,
   hover tooltip and hourly boundary readout — avoids re-parsing locale
   options on every 1–2 Hz redraw across ~14 canvases. */
const FMT_TIME_HMS = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const FMT_TIME_HM = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit' });
const FMT_WK_HM = new Intl.DateTimeFormat('en-GB', { weekday: 'short', hour: '2-digit', minute: '2-digit' });
const FMT_MD_HM = new Intl.DateTimeFormat('en-GB', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const FMT_MD = new Intl.DateTimeFormat('en-GB', { month: 'short', day: 'numeric' });
function xAxis(col, boundWin, id) {
    // POP-TS-1: with no numeric boundWin (pop-out passes none) the label
    // format follows the card's LIVE window — a timeframe change inside
    // the pop-out must not leave second-level ticks labelled like a day.
    const winOf = () => boundWin >= 0 ? boundWin : cardWindow(id || 'chart-tps');
    return { stroke: col.dim, width: 1, size: 34, font: axisFont(col),
             values: (s, t) => {
                 const win = winOf();
                 const fmt = win >= 86400 ? FMT_WK_HM : (win < 900 ? FMT_TIME_HMS : FMT_TIME_HM);
                 return t.map(ts => fmt.format(ts));
             } };
}
function yAxis(col, opts) {
    // Adaptive gutter (user 2026-10-10: a fixed gutter clipped the memory
    // axis — '102 GiB' drew as '02 Gi'). uPlot re-measures on every
    // resolution pass: size() gets the formatted tick values, so the
    // gutter grows to exactly fit the widest label instead of clipping
    // at a fixed width. The null fallback covers the first paint.
    // Mono glyphs are 0.6em; at 9px that is 5.4px/char, +4px pad.
    const gut = (u, vals) => {
        let m = 0;
        if (vals) for (const v of vals) { if (v == null) continue; for (const seg of String(v).split('\n')) if (seg.length > m) m = seg.length; }
        return m ? Math.min(64, Math.ceil(m * 5.4) + 8) : 40;
    };
    return Object.assign({ stroke: col.dim, size: gut, font: axisFont(col), grid: true, gap: 4 }, opts || {});
}
/* ISSUE-1 (jumping timeframe): with an auto x-scale uPlot re-fits the axis
   to wherever the data happens to sit on every setData — sparse backfill
   points, 60 s history refetches (new bucket boundaries) and window slides
   each re-anchor the ticks: the chart "stretches, then jumps". Pinning the
   range to [now-window, now] makes the window scroll smoothly instead. */
const cardZoom = {};   // ZOOM-1: cardId -> [minMs, maxMs] from click-and-drag X selection
function zoomHook(cardId) {
    return u => {
        if (!u.select || !(u.select.width >= 8)) return;
        const min = u.posToVal(u.select.left, 'x');
        const max = u.posToVal(u.select.left + u.select.width, 'x');
        if (Number.isFinite(min) && Number.isFinite(max) && max > min) {
            cardZoom[cardId] = [min, max];
            renderCardTsRows(true);
        }
    };
}
function pinnedXRange(cardId) {
    // STALL-FREEZE (user 2026-10-10: "it would be better for the graphs
    // not to move if they don't have data"): the right edge anchors to
    // the newest DRAWN point, not to Date.now(). While the collector
    // feeds, the edge is ~now and the chart scrolls as before; when the
    // data goes stale the chart HOLDS STILL instead of sliding left with
    // nothing arriving on the right — motion only ever means "new data".
    // uPlot passes the live instance to range callbacks, so u.data is
    // exactly what this draw will show. No columns yet -> now-fallback.
    // ZOOM-1 (user 2026-10-21): click-and-drag X zoom pins [min, max]
    // until any timeframe control is clicked.
    return (u) => {
        if (cardZoom[cardId]) return cardZoom[cardId];
        const w = cardWindow(cardId) * 1000;
        let edge = Date.now();
        const d = u && u.data && u.data[0];
        if (d && d.length && d[d.length - 1] != null) edge = d[d.length - 1];
        return [edge - w, edge];
    };
}
function baseOpts(specs, axes, legendHook) {
    const col = chartColors();
    return {
        width: 0, height: 240, padding: [4, 0, 0, 0],
        ms: KIT.TSTAMP_MS,   // x columns are ms-epoch (TSTAMP_MS in chartkit)
        cursor: { drag: { x: true, y: false, dist: 10 }, points: { show: true, size: 6, fill: col.dim } },
        // Vendored uPlot 1.6.32 has no legend.labels option (DOM legend is
        // styled by .u-legend in uplift.css) — nothing to skin here.
        legend: { show: true, top: true, live: false },
        scales: Object.assign({ x: { time: true }, y: { auto: true } }, axes.scales || {}),
        axes: [xAxis(col, -1), ...axes.yAxes],
        hooks: legendHook ? { cursor: { subscribe: [legendHook] } } : undefined,
        series: [{}, ...specs],
    };
}
/* Legend value updater: latest sample when idle, hovered sample on mouse-over.
   With live:false uPlot renders no value cells (vendor CSS hides them), so we
   append our own to each series row and fill them. Reads c.data — the windowed
   slice currently displayed — so indices always match c.cursor.idx. */
function legendUpdater() {
    return c => {
        rememberHover(c);
        const rows = [...c.root.querySelectorAll('.u-legend .u-series')];
        if (!rows.length) return;
        const hasTimeRow = rows[0] && rows[0].querySelector('.u-label')?.textContent === 'Time';
        const seriesRows = hasTimeRow ? rows.slice(1) : rows;
        const idx = c.cursor.idx;
        const src = c.data[0];
        // LEGEND-1: 'idle' means the mouse is NOT over the plot. idx alone
        // cannot answer that: bindCursorUpdater's mouseleave deliberately
        // re-pins idx to the last row, and uPlot leaves idx null while the
        // cursor hovers a skipped point. Idle = 'latest sample': on the
        // FAST-1 union column the LAST ROW belongs to whichever stream
        // (2 Hz live vs 5 s stored) sampled last, so reading
        // colData[src.length-1] made the legend blink — memory card
        // alternated 0.8|—|—|— vs —|—|28|0 every ~1 s. Each series must
        // show its OWN last non-null. Hovered keeps the shared row: the
        // crosshair shows one instant, and null there is honest.
        const hovering = c.cursor.left >= 0 && idx !== null && idx !== undefined;
        const i = hovering ? Math.min(idx, src.length - 1) : src.length - 1;
        if (hasTimeRow && src.length) {
            /* SWEEP178: the vendored uPlot builds its legend Time cell with
               new Date(ts * 1000) — right only for second-based axes, so an
               ms x column printed year 58707. Fill the cell here (this
               updater runs after uPlot's own on every hover and every draw)
               with the window-appropriate format. */
            const cell = rows[0].querySelector('.u-value')
                || (() => { const td = document.createElement('td'); td.className = 'u-value'; rows[0].append(td); return td; })();
            const t = src[i];
            const dayish = src.length > 1 && (src[src.length - 1] - src[0]) > 2 * 86400e3;
            cell.textContent = (typeof t === 'number' && t > 0)
                ? (dayish ? FMT_MD_HM : FMT_TIME_HMS).format(t)
                : '--';
        }
        seriesRows.forEach((row, sIdx) => {
            let cell = row.querySelector('.u-value');
            if (!cell) {
                cell = document.createElement('td');
                cell.className = 'u-value';
                row.append(cell);
            }
            // SMOOTH-3: a stacked card's DATA columns are cumulative (the
            // bands need them); the legend must show each band's OWN
            // share — _rawSeries carries the pre-cumulation columns.
            const colData = (c._rawSeries && c._rawSeries[sIdx]) || c.data[sIdx + 1];
            // LIVE-READ: on the mixed-cadence union column a 5 s series is
            // null at ~9 of every 10 rows — the old shared-row read made
            // the values appear only in "very specific spots". Snap the
            // hovered row to each series' NEAREST sample (within the
            // cadence cap; a real outage still prints the honest '—').
            let raw = colData && colData.length ? colData[i] : null;
            if (hovering && raw == null && colData)
                raw = KIT.nearestSample(colData, src, i);
            const v = hovering ? raw
                : (raw !== null && raw !== undefined ? raw : KIT.lastNonNull(colData, i));
            // Honour the series' own value formatter (U19/U20 multi-unit
            // cards: %, W, °C must not render as bare compact numbers).
            const ser = c.series[sIdx + 1];
            const fn = (ser && typeof ser.value === 'function') ? ser.value : seriesValue;
            // SWEEP178: uPlot calls series.value(u, v) — chart first. Custom
            // (u,v) formatters (U19 cards) got undefined as their value when
            // we passed fn(v), so idle legends printed '—' while hover (uPlot's
            // own call) painted fine. Route by arity: 2-arg formatters are the
            // uPlot-contract ones; 1-arg helpers (seriesValue) take the value.
            cell.textContent = (v === null || v === undefined) ? '—'
                : (fn.length >= 2 ? fn(c, v) : fn(v));
        });
    };
}
/* Nearest-sample lookup for the tooltip: computes the index from the mouse X
   via posToVal (fallback: pixel->timestamp scan of data[0]), so it works even
   if uPlot's own cursor bookkeeping is off. Values snap to the nearest
   collected sample, never interpolated. */
function nearestIndexByX(c, clientX) {
    const xs = c.data[0];
    if (!xs || !xs.length) return null;
    let t = null;
    try {
        // .u-over canvas spans the plot area exactly: its left edge is x-min.
        const r = c.over.getBoundingClientRect();
        t = c.posToVal(clientX - r.left, 'x');
    } catch (_) { /* fallback below */ }
    if (typeof t !== 'number' || !isFinite(t)) {
        const r = c.over.getBoundingClientRect();
        const frac = Math.min(1, Math.max(0, (clientX - r.left) / Math.max(1, r.width)));
        t = xs[0] + frac * (xs[xs.length - 1] - xs[0]);
    }
    let i = 0, best = Infinity;
    for (let k = 0; k < xs.length; k++) {
        const d = Math.abs(xs[k] - t);
        if (d < best) { best = d; i = k; }
    }
    return i;
}
function chartStroke(c, s) {
    try { return typeof c.series[s].stroke === 'string' ? c.series[s].stroke : 'inherit'; }
    catch (_) { return 'inherit'; }
}
/* Floating value bubble at the cursor. The crosshair is already painted;
   the bubble rides beside it and shows the value(s) aligned with it: time
   plus every series at the nearest collected sample. HTML built with DOM
   nodes only (no innerHTML) so labels/values from data cannot inject. */
function tipEl(c) {
    if (!c._tip) {
        const d = document.createElement('div');
        d.className = 'u-tip';
        d.hidden = true;
        c.over.append(d);           // .u-over spans the plot area and is positioned
        c._tip = d;
    }
    return c._tip;
}
function showTip(c, ev, i) {
    const tip = tipEl(c);
    tip.textContent = '';
    const t = document.createElement('div');
    t.className = 'ut-time';
    t.textContent = FMT_TIME_HMS.format(c.data[0][i]);
    tip.append(t);
    for (let s = 1; s < c.series.length; s++) {
        // SMOOTH-3: stacked cards show each band's own share in the tip
        // too (data columns are cumulative for the band fills).
        const scol = (c._rawSeries && c._rawSeries[s - 1]) || c.data[s] || null;
        // LIVE-READ: snap to this series' nearest sample when the hovered
        // union row is a cadence null (see legendUpdater).
        let v = scol ? scol[i] : null;
        if (v == null && scol) v = KIT.nearestSample(scol, c.data[0], i);
        if (v === undefined) continue;
        const row = document.createElement('div');
        row.className = 'ut-row';
        const lab = document.createElement('b');
        lab.textContent = (c.series[s] && c.series[s].label) || ('s' + s);
        lab.style.color = chartStroke(c, s);
        const val = document.createElement('span');
        // Honour a series' own value formatter (explorer bytes/%), else compact.
        const fn = (c.series[s] && typeof c.series[s].value === 'function')
            ? c.series[s].value : seriesValue;
        // SWEEP178: same (u,v)-vs-(v) arity split as legendUpdater.
        val.textContent = (v === null) ? '—' : (fn.length >= 2 ? fn(c, v) : fn(v));
        row.append(lab, document.createTextNode(' '), val);
        tip.append(row);
    }
    tip.hidden = false;
    // Position beside the pointer; flip near plot edges so it stays visible.
    const r = c.over.getBoundingClientRect();
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let lx = ev.clientX - r.left + 14;
    let ly = ev.clientY - r.top + 12;
    if (lx + tw > r.width - 4) lx = ev.clientX - r.left - tw - 14;
    if (ly + th > r.height - 4) ly = Math.max(2, ev.clientY - r.top - th - 12);
    tip.style.left = lx + 'px';
    tip.style.top = ly + 'px';
}
function bindCursorTip(c) {
    if (!c || !c.over) return;
    c.over.addEventListener('mousemove', ev => {
        const i = (c.cursor.idx != null) ? c.cursor.idx : nearestIndexByX(c, ev.clientX);
        hoverTs.set(c, c.data[0][i]);              // pin across poll re-windowing
        showTip(c, ev, i);
    });
    c.over.addEventListener('mouseleave', () => {
        hoverTs.set(c, null);
        if (c._tip) c._tip.hidden = true;
    });
}
/* The vendored uPlot build does not dispatch hooks.cursor.subscribe (no
   'subscribe' in the bundle) — a legend updater wired via hooks only ran on
   redraw, so hover never updated it. Bind the updater directly to the
   cursor overlay instead; uPlot's own mousemove handler is registered first
   (during init), so cursor.idx is already fresh when our listener runs. */
function bindCursorUpdater(c) {
    if (!c || !c.over) return;
    c.over.addEventListener('mousemove', () => legendUpdater()(c));
    c.over.addEventListener('mouseleave', () => {
        hoverTs.set(c, null);
        if (c.data[0].length) c.setCursor({ idx: c.data[0].length - 1 }, false);
        legendUpdater()(c);
    });
}
let tpsChart = null, memChart = null, usageChart = null;
/* POPOUT-1: the series/opts construction of the two shared-history cards
   is a pure function of (col, popout, boundWin) so the pop-out builds the
   IDENTICAL chart at screen size — no second copy of the legend/axis/
   stack wiring that could drift from the card. */
function tpsSpecs(col) {
    // Dual Y: left = generation tok/s, right = prefill tok/s (prefill >> gen).
    // U30: cached input tokens ride the RIGHT axis as a dotted line in the
    // prefill colour (same family: cached ⊆ prompt); absent before uplift's
    // install day, never zero-filled (honest absence).
    // BE-decode: the left line is now the MOMENTARY decode rate
    // (generation.tokens_s); its label carries that key's name so the
    // legend says what the line measures. The session average lives on its
    // own small card and the Generation tile, labelled as an average.
    const specs = [line(C.tf('uplift.metric.generation.tokens_s', 'generation tok/s'),
                        'blue', true, 'y'),
                   line(C.tf('uplift.chart.prefill', 'prefill'), 'gold', false, 'y2')];
    // SMOOTH-3 stack: generation is the TOP edge of the stack; its own
    // wash is the base (non-speculated) tokens. MTP draws a denser warm
    // area 0..mtp on top of it — the band between the two lines IS the
    // non-MTP share. Nested areas beat an explicit band here: they stay
    // honest where mtp history is null (absent before install day), and
    // idle (mtp=0) reads as the plain generation area, same as before.
    specs[0].fill = tint(col.blue, '14');
    const cachedLine = line(C.tf('uplift.metric.rate.cached_tokens_s', 'cached tok/s'), 'gold', false, 'y2');
    cachedLine.dash = [4, 4];
    specs.push(cachedLine);
    // MTP accepted draft tok/s — only moves on mtp_enabled models; other
    // sessions ride honest zeros (the collector writes them every tick).
    // Stroke from the DEDUPED palette (3rd distinct colour): the raw
    // heat/accent tokens equal gold on every default skin, and a line on
    // the LEFT axis wearing the two RIGHT-axis lines' colour would read
    // as one of them.
    // SMOOTH-3 (user choice): it is now the BOTTOM of a stack — the area
    // under it is the MTP share of generation, and the band between it
    // and the generation line is the non-speculated base. Top of the
    // stack = total generation tok/s; the legend reads honest raw values.
    const mtpLine = line(C.tf('uplift.metric.mtp.accepted_tokens_s', 'MTP accepted tok/s'),
                          'heat', true, 'y');
    mtpLine.stroke = seriesPalette(col)[2] || mtpLine.stroke;
    mtpLine.fill = tint(mtpLine.stroke, '3d');
    specs.push(mtpLine);
    // EMBED-1 (user 2026-10-10, the reported bug): embedding models run on
    // MLXEmbeddingModel — no scheduler, no prefill tracker — so encoder
    // forwards were invisible to BOTH existing lines. embedding.tokens_s
    // gets its own line on the RIGHT axis (same magnitude family as
    // prefill: thousands of tok/s, one forward pass per batch). Stroked
    // from the 4th deduped palette slot so it cannot wear gold under the
    // two gold y2 lines; its wash stays off (the y2 area between lines
    // would read as a stack it is not part of).
    const embLine = line(C.tf('uplift.metric.embedding.tokens_s', 'embedding tok/s'),
                         'gold', false, 'y2');
    embLine.stroke = seriesPalette(col)[3] || seriesPalette(col)[2] || embLine.stroke;
    embLine.dash = [1, 3];   // dense dot: distinct from the cached [4,4] dashes
    specs.push(embLine);
    return specs;
}
function tpsBaseOpts(col, popout, boundWin) {
    const o = baseOpts(tpsSpecs(col),
        { scales: { y: { auto: true, range: ZERO_FLOOR_RANGE },
                    y2: { auto: true, range: ZERO_FLOOR_RANGE } },
          yAxes: [Object.assign(yAxis(col, { grid: false, label: C.tf('uplift.chart.gen_axis', 'gen tok/s'), stroke: col.blue }), { scale: 'y' }),
                  Object.assign(yAxis(col, { side: 1, grid: false, label: C.tf('uplift.metric.avg_prefill_tps', 'prefill tok/s'), stroke: col.gold, size: 36 }), { scale: 'y2' })] },
        legendUpdater());
    o.hooks = Object.assign({}, o.hooks, { setSelect: [zoomHook('chart-tps')] });
    if (popout) {
        o.width = 0; o.height = 0;   // setSize by the modal host
        o.axes[0] = Object.assign(xAxis(col, boundWin, 'chart-tps'), { size: 30, grid: true });
        o.axes[1] = yAxis(col, { label: C.tf('uplift.chart.gen_axis', 'gen tok/s'), stroke: col.blue });
        o.axes[1].scale = 'y';
    }
    return o;
}
function memSpecs(col) {
    // U38: ONE GiB axis — omlx footprint vs the settings ceiling vs the
    // kernel iogpu wired limit. U40: the hot cache joins as ONE summed
    // all-models line (the per-model top-3 lines wrapped the hover legend).
    // The memory-% line is gone; the header label (#mem-label) shows the
    // three absolute GiB figures instead (user 2026-10-02). Limit lines
    // stay absent when the limit is unset.
    const memLine = (label, colorVar, dash) => {
        const s = line(label, colorVar, false, 'y');
        if (dash) s.dash = dash;
        return s;
    };
    return [memLine(C.tf('uplift.chart.omlx_memory', 'omlx memory'), 'blue'),
            memLine(C.tf('uplift.chart.settings_ceiling', 'settings ceiling'), 'dim', [4, 4]),
            memLine(C.tf('uplift.chart.iogpu_limit', 'iogpu wired limit'), 'gold', [2, 4]),
            line(C.tf('uplift.chart.hot_cache', 'hot cache'), 'gold', true, 'y')];
}
function memBaseOpts(col, popout, boundWin) {
    const o = baseOpts(memSpecs(col),
        { scales: { y: { auto: true } },
          yAxes: [Object.assign(yAxis(col, { label: 'GiB', stroke: col.blue }), { scale: 'y' })] },
        legendUpdater());
    o.hooks = Object.assign({}, o.hooks, { setSelect: [zoomHook('chart-mem')] });
    if (popout) {
        o.width = 0; o.height = 0;
        o.axes[0] = Object.assign(xAxis(col, boundWin, 'chart-mem'), { size: 30, grid: true });
    }
    return o;
}
function createCharts() {
    if (tpsChart) { tpsChart.destroy(); memChart.destroy(); tpsChart = memChart = null; }
    const col = chartColors();
    const tpsOpts = tpsBaseOpts(col, false);
    // y2 axis sits on the right; uPlot axis 'side': 1=right of grid, 3=left.
    tpsOpts.height = Math.max(200, $('chart-tps').clientHeight || 240);
    tpsOpts.scales.x.range = pinnedXRange('chart-tps');
    tpsChart = new uPlot(tpsOpts, tpsWindowed(), $('chart-tps'));
    window.__uplotTps = tpsChart;   // debug handle
    const memOpts = memBaseOpts(col, false);
    memOpts.height = Math.max(200, $('chart-mem').clientHeight || 240);
    memOpts.scales.x.range = pinnedXRange('chart-mem');
    memChart = new uPlot(memOpts, memWindowed(), $('chart-mem'));
    window.__uplotMem = memChart;   // debug handle (BUG-4 drill parity)
    bindCursorUpdater(tpsChart); bindCursorUpdater(memChart);
    bindCursorTip(tpsChart); bindCursorTip(memChart);
    resizeCharts();
    redrawCharts();
}
/* A shared chart whose card is parked (tray, or not on the compact board)
   is not drawn: its columns are rebuilt from the buffers on the next frame
   after it is placed again. */
function sharedParked(id) {
    const sec = document.querySelector(`section[data-id="${id}"]`);
    return !sec || sec.classList.contains('card-parked');
}
function redrawCharts() {
    if (!tpsChart) return;
    const tpsOn = !sharedParked('chart-tps'), memOn = !sharedParked('chart-mem');
    if (!tpsOn && !memOn) return;
    const tpsD = tpsOn ? tpsWindowed() : null, memD = memOn ? memWindowed() : null;
    if (tpsOn) tpsChart.setData(tpsD);
    if (memOn) memChart.setData(memD);
    // POPOUT-1: an open pop-out of a shared card rides the same frame —
    // one column build, two setData calls (uplift_popout.js owns the
    // modal; this file only hands it the columns it just built).
    if (popHooks.ref) popHooks.ref.onSharedRedraw(tpsD, memD);
    // Keep the hovered position pinned across polls (index shifts otherwise);
    // when not hovering, show the latest samples.
    if (memOn) restoreCursor(memChart) || legendUpdater()(memChart);
    if (!tpsOn) return;
    restoreCursor(tpsChart) || legendUpdater()(tpsChart);
    const shown = tpsChart.data[0].length;
    let label = shown > 1 ? C.tf('uplift.chart.window', '{span} window', { span: windowLabel(cardWindow('chart-tps')) }) : '';
    // FAST-1: honest cadence badge — the line only lies about smoothness
    // if the viewer cannot see which clock drew it. The smoothing word is
    // NOT carried here: the header already shows the labelled 'Smoothing'
    // control right beside this badge (user 2026-10-10: drop the redundant
    // '· smoothed' after the timeframe). Only the cadence stays, because
    // 2 Hz vs the stored 5 s cadence is not visible from any control.
    if (shown > 1 && tpsLiveOn) label += ' · 2 Hz';
    // Honest resolution badge: hourly rollups backfill older stretches.
    const now = Date.now();
    const g = C.mergeHistory(chartHist.gen, tpsData[0], tpsData[1], cardWindow('chart-tps'), now);
    if (shown > 1 && g.boundary && g.boundary < now - 120000) {
        label += ' · ' + C.tf('uplift.chart.hourly_until', 'hourly ≤ {time}', { time: FMT_TIME_HM.format(g.boundary) });
    }
    $('chart-tps-window').textContent = label;
}
function rerenderChartsTheme() {
    if (!tpsChart) return;
    // POPOUT-1: its uPlot holds old-theme colors and the card plot it
    // mirrored is gone — close it, the next titlebar click rebuilds.
    if (popHooks.ref) popHooks.ref.close();
    createCharts(); if (usageChart) createUsageChart();
    // ISSUE-2: rebuild each metric plot IN ITS HOST — createMetricCard's
    // exists-guard makes re-calling it a no-op once the card is in the grid,
    // which left every small metric card blank after the first rerender.
    const col = chartColors();
    for (const id of [...metricCharts.keys()]) reinitMetricPlot(id, col);
    // Rebuilt uPlots start at their default 300×100; the host ResizeObserver
    // does NOT fire (same box size), so fit them explicitly or they overflow.
    fitAllMetricPlots();
    drawAllMetricCharts();
}
function _measureSharedCharts() {
    if (!tpsChart) return [];
    const out = [];
    // Box-driven clamp (same rule as the metric plots): available height
    // comes from the GRID BOX, never the body's clientHeight — a flex body
    // reports its own drawn height and a flex body + auto-size chart would
    // otherwise feed back into itself and grow forever.
    for (const [ch, box, floor] of [[tpsChart, $('chart-tps'), 210], [memChart, $('chart-mem'), 210],
                                    [usageChart, $('chart-usage'), 180]]) {
        if (!ch || !box || box.clientWidth <= 0) continue;
        const cont = box.closest('.grid-stack-item-content');
        let h = floor;
        if (cont) {
            const pad = box.closest('.card-pad');
            const padBottom = pad ? (parseFloat(getComputedStyle(pad).paddingBottom) || 0) : 0;
            h = Math.max(floor, Math.round(cont.getBoundingClientRect().bottom - padBottom
                - box.getBoundingClientRect().top));
        }
        // The hover legend renders below the plot — reserve its row.
        const lg = box.querySelector('.u-legend');
        const lgH = lg ? Math.max(lg.getBoundingClientRect().height, 20) : 0;
        h = Math.max(floor, h - lgH);
        out.push({ ch, box, wrap: box.querySelector('.uplot'), w: box.clientWidth, h });
    }
    return out;
}
function resizeCharts() {
    // Batch all DOM geometry reads (metric cards + shared charts) BEFORE any
    // style/setSize writes so the browser computes layout once instead of
    // forcing a synchronous reflow per card.
    const metricFits = [];
    for (const id of metricCharts.keys()) {
        const m = _measureMetricPlot(id);
        if (m) metricFits.push(m);
    }
    const sharedFits = _measureSharedCharts();
    for (const m of metricFits) _applyMetricFit(m);
    for (const { ch, box, wrap, w, h } of sharedFits) {
        box.style.height = h + 'px';
        ch.setSize({ width: w, height: h });
        // uPlot.setSize grows its .uplot wrapper but never shrinks it —
        // pin it, or stale height bleeds past the clamped box.
        if (wrap) wrap.style.height = h + 'px';
    }
}
/* PH2-1 stage 2: the ResizeObserver wiring for these hosts moved to the
   uplift.js boot tail — resizeCharts() reads metricCharts, a const declared
   below this point in this file (TDZ if the observer fired at load). */

/* ---------------- timespans + metric cards ----------------
   Every chart card owns its own timespan: layout.metricWin[blockId]
   overrides, absent = follow the global default (layout.chartWindowSec,
   set via the popover / new cards). Selecting a window in one section
   never shifts the others (user, 2026-09-18). Data is persistent:
   uplift's sqlite samples backfilled by vanilla's hourly rollups; long
   windows are server-downsampled (res='avg') and the note says so.
   One card per metric is GENERATED from the core.js catalogue — label,
   formatter and data wiring exist in exactly one place. */
function windowLabel(sec) {
    return sec >= 86400 ? `${sec / 86400}d`
         : sec >= 3600 ? `${sec / 3600}h` : `${sec / 60}m`;
}
/* Arbitrary durations (downsample buckets) get rounded human spans —
   windowLabel assumes exact chip values and would print 16.66̄m. */
function fmtSpan(sec) {
    return sec >= 7200 ? `${Math.round(sec / 3600)}h`
         : sec >= 120 ? `${Math.round(sec / 60)}m` : `${Math.round(sec)}s`;
}
function windowParam(sec) {
    return sec >= 604800 ? '7d' : sec >= 86400 ? '24h'
         : sec >= 21600 ? '6h' : sec >= 3600 ? '1h' : sec >= 900 ? '15m'
         : sec >= 300 ? '5m' : '1m';
}
function cardWindow(id) {
    return layout.metricWin[id] ?? layout.chartWindowSec;
}
/* WIN-RESET-1 (user 2026-12-16): a click on the board window sets EVERY
   card to it - per-card windows and zooms are cleared, so the board is one
   window again; a card can then pick its own on its chips. A click on the
   window that is already active resets the cards too. */
function setGlobalWindow(sec) {
    if (!(sec > 0)) return;        // NaN/0 (bad select value) must not poison layout
    const hadOwn = Object.keys(layout.metricWin).length > 0;
    for (const k of Object.keys(cardZoom)) delete cardZoom[k];
    layout.metricWin = {};
    if (sec === layout.chartWindowSec && !hadOwn) {
        renderCardTsRows(true); redrawCharts(); drawAllMetricCharts(); return;
    }
    layout.chartWindowSec = sec;
    C.saveLayout(localStorage, layout);
    renderCardTsRows(true);
    historyDirty = true; loadChartHistory();
    redrawCharts();
    for (const id of [...metricCharts.keys()]) metricFetch(id, true);
}
/* SMOOTH-1: the Throughput smoothing control. Client-side display rule
   only — the store keeps its exact 5 s / 2 Hz semantics untouched, so no
   refetch is needed: re-set the data columns and redraw. */
function setTpsSmooth(k) {
    k = Number(k);
    if (!C.LAYOUT_SMOOTHES.includes(k)) return;
    if (k === layout.tpsSmooth) return;
    layout.tpsSmooth = k;
    C.saveLayout(localStorage, layout);
    redrawCharts();
}
function setCardWindow(id, sec) {
    delete cardZoom[id];
    if (sec === layout.chartWindowSec) delete layout.metricWin[id];
    else layout.metricWin[id] = sec;
    C.saveLayout(localStorage, layout);
    if (id === 'chart-tps' || id === 'chart-mem') {
        // Shared-history cards: refetch history at the NEW window, redraw both
        historyDirty = true; loadChartHistory();
        redrawCharts();
    } else {
        metricFetch(id, true);
        drawMetricChart(id);
    }
    renderCardTsRows(true);
}
/* One shared popover for collapsed timespan rows (2026-09-21): when the
   chips do not fit the header, the row collapses to a ▾ icon that opens
   the same options as a click-menu — never a sideways scroll the user
   cannot see. Re-measured on every render; chips stay as soon as they
   fit again. */
let tsPop = null, tsPopOwner = null;
function closeTsPop() { if (tsPop) { tsPop.remove(); tsPop = null; tsPopOwner = null; } }
function openTsPop(row, id) {
    closeTsPop();
    const r = row.getBoundingClientRect();
    tsPop = document.createElement('div');
    tsPop.className = 'ts-pop';
    for (const sec of C.LAYOUT_WINDOWS) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'ts-pop-item' + (!cardZoom[id] && sec === cardWindow(id) ? ' on' : '');
        b.textContent = windowLabel(sec);
        b.onclick = () => { closeTsPop(); setCardWindow(id, sec); };
        tsPop.append(b);
    }
    document.body.append(tsPop);
    // open downward under the icon, right-aligned like dd-menu--right; flip
    // left at the viewport edge, up if there is no room below
    const pw = tsPop.offsetWidth, ph = tsPop.offsetHeight;
    let x = r.right - pw, y = r.bottom + 2;
    if (x < 4) x = 4;
    if (y + ph > innerHeight - 4) y = Math.max(4, r.top - ph - 2);
    tsPop.style.left = x + 'px'; tsPop.style.top = y + 'px';
    tsPopOwner = row;
}
document.addEventListener('click', e => {
    if (tsPop && !tsPop.contains(e.target) && tsPopOwner && !tsPopOwner.contains(e.target)) closeTsPop();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeTsPop(); });

let _tsRowNeedW = 0;   // cached natural width of the 8-chip row (measured once per locale/label pass)
/* The board-wide window bar (#board-bar): one chip row bound to the global
   default. Cards without their own window follow it. */
function renderBoardBar() {
    const host = document.getElementById('board-window');
    if (!host) return;
    host.textContent = '';
    for (const sec of C.LAYOUT_WINDOWS) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'ts-chip' + (sec === layout.chartWindowSec ? ' on' : '');
        b.textContent = windowLabel(sec);
        b.onclick = () => setGlobalWindow(sec);
        host.append(b);
    }
}
function renderCardTsRows(force) {
    renderBoardBar();
    // Metric headers wrap (CSS): chips that fit the CARD get a header line of
    // their own instead of collapsing; only chips wider than the whole card
    // become the ▾ button. Measuring against the title-line remainder (my
    // first cut, and a 60% cap before it) collapsed rows that plainly fit
    // the card = the always-showing-button regression (user 2026-09-21).
    // Zero-width band = card not laid out yet (parked boot): skip, the settle
    // pass re-checks after placement.
    if (force) _tsRowNeedW = 0;
    for (const row of document.querySelectorAll('.ts-row')) {
        const id = row.dataset.block;
        const win = cardWindow(id);
        const h2 = row.closest('h2');
        const bandW = h2 ? h2.clientWidth : row.parentElement.clientWidth;
        if (!bandW) continue;
        const avail = bandW - 24;   // h2 padding (16) + flex gap (8)
        if (!_tsRowNeedW) {
            const probe = document.createElement('div');
            probe.className = 'ts-row';
            probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content;max-width:none;';
            (h2 || row.parentElement).append(probe);
            for (const sec of C.LAYOUT_WINDOWS) {
                const b = document.createElement('button');
                b.type = 'button'; b.className = 'ts-chip'; b.textContent = windowLabel(sec);
                probe.append(b);
            }
            _tsRowNeedW = probe.scrollWidth;
            probe.remove();
        }
        const shouldCollapse = _tsRowNeedW > avail + 1;
        const collapsed = row.classList.contains('ts-collapsed');
        // The row is ResizeObserver-watched by the row-height engine: only
        // rebuild on an actual state change (or a force pass — window-label
        // relabel). Same-state rebuilds re-fire the observer and loop the
        // row engine forever.
        if (row.children.length && collapsed === shouldCollapse && !force) continue;
        row.textContent = '';
        if (shouldCollapse) {
            row.classList.add('ts-collapsed');
            const b = document.createElement('button');
            b.type = 'button';
            b.className = 'ts-more';
            b.title = windowLabel(win);
            b.setAttribute('aria-label', C.tf('uplift.chart.timespan', 'Timespan') + ': ' + windowLabel(win));
            b.textContent = windowLabel(win) + ' ▾';
            b.onclick = e => {
                e.stopPropagation();
                if (tsPopOwner === row) closeTsPop(); else openTsPop(row, id);
            };
            row.append(b);
            continue;
        }
        row.classList.remove('ts-collapsed');
        // a card with its own window keeps its chips visible on the board
        // (the rest fade in on hover, see #board-bar in uplift.css)
        row.classList.toggle('ts-own', layout.metricWin[id] !== undefined || !!cardZoom[id]);
        for (const sec of C.LAYOUT_WINDOWS) {
            const b = document.createElement('button');
            b.type = 'button'; b.className = 'ts-chip' + (!cardZoom[id] && sec === win ? ' on' : '');
            b.textContent = windowLabel(sec);
            b.title = windowLabel(sec);
            b.onclick = () => setCardWindow(id, sec);
            row.append(b);
        }
        // NOTE: no scrollIntoView here. The chips wrap (CSS), so scrolling
        // the active chip into view yanked the whole page to whichever card
        // was rebuilt last — "changing a timeframe jumps the screen"
        // (user 2026-09-22). The rebuild is a no-op for rows that already
        // render the right set.
    }
}

/* ---- metric card engine ----
   Chart cache: id -> {chart, host, fmt, nameEl, noteEl, nowEl, def}. */
const metricCharts = new Map();
/* U24 (user 2026-09-30): gated (macmon) presence memo. The power/temperature
   cards always exist like any other card — a session-scoped flag decides
   whether they sit in their default slots or stay hidden (card-parked), the
   same pattern the header chips use (they toggle `hidden` on the presence of
   fresh samples). Once data has been seen the flag sticks for the session:
   a later macmon stop lets the plots age out honestly instead of hiding
   cards that were real. */
const gateSeen = new Set();
/* True while a gated def stays hidden (data never seen this session). */
function _gateHidden(def) {
    return !!(def && def.gated && !gateSeen.has(def.key));
}
/* True while a card is parked (in the tray or gated-hidden) and not placed on the board. */
function _cardParked(id, e) {
    if (!e) e = metricCharts.get(id);
    if (!e) return true;
    if (_gateHidden(e.def)) return true;
    const sec = e.sec || (e.host && e.host.closest('.card'));
    return !!(sec && sec.classList.contains('card-parked'));
}
/* Instantiate uPlot + ResizeObserver for a metric card on demand (when placed on the grid). */
function ensureMetricPlot(id) {
    const e = metricCharts.get(id);
    if (!e || e.chart) return e && e.chart;
    const col = chartColors();
    const chart = new uPlot(metricOpts(id, e.def, col), multInitData(e.def), e.host);
    bindCursorTip(chart);
    applyCardLegendCompact(chart, e.def);   // LEGEND-COMPACT (card only)
    if (e.def.series && e.def.series.length) bindCursorUpdater(chart);
    e.chart = chart;
    e.drawnSig = null;    // CARD-IDLE: a new canvas has drawn nothing yet
    if (!e.host._ro) {
        e.host._ro = new ResizeObserver(() => { fitMetricPlot(id); });
        e.host._ro.observe(e.host);
    }
    return chart;
}
/* fetch cache keyed by windowParam (cards sharing a window share bytes),
   each entry {data: series_map, at, fails, bucket_s} */
const metricCache = {};
const _fetching = new Map();   // sk -> {t, seq} (STALE-LEASE: timestamped)
const _seq = {};

function metricFormat(def) {
    // U41 (user): when a metric's NAME already carries the unit
    // ("total W", "CPU °C", "memory %", "max RPM"), the VALUE must not
    // repeat it ("total W | 12.4 W"). Keys whose displayed names hold a
    // unit render bare numbers; the header power/temp chips keep their
    // units — they have no name. Names without a unit (cache efficiency,
    // tok/s, GiB bytes) keep theirs on the value.
    const unitInName = def.key && /(_w$|_temp_c$|rpm|pct$|percent$)/.test(def.key);
    if (def.fmt === 'bytes') return v => (v === null || v === undefined ? '—' : C.fmtBytes(v));
    if (def.fmt === 'pct') return v => (v === null || v === undefined ? '—'
                                       : v.toFixed(1) + (unitInName ? '' : '%'));
    if (def.fmt === 'count') return v => (v == null ? '—' : String(Math.round(v)));
    if (def.fmt === 'watts') return v => (v == null ? '—' : v.toFixed(1) + (unitInName ? '' : ' W'));
    if (def.fmt === 'temp') return v => (v == null ? '—' : Math.round(v) + (unitInName ? '' : ' °C'));
    if (def.key === 'engines.active_requests') return v => (v == null ? '—' : String(Math.round(v)));
    return seriesValue;
}
/* U8: which metric-card keys get a zero floor on the y-axis.
   2026-09-26 (user: "the graphs are floating because the 0 is in the
   middle"): extended to pct and bytes cards — auto-scaling to the data
   window put the line mid-plot on low-variance series; a floored axis
   shows the real magnitude. */
/* U8/SCALE-1: the y-range policy lives in chartkit (DOM-free, node-testable
   — tests/chart-zero-floor.test.cjs pins every card def). metricOpts routes
   the LEFT axis through it; the right-hand y2 always carries a rate or a
   count (prefill tok/s, restored tok/min, fan RPM) and keeps the U8 floor. */
const metricYRange = KIT.metricYRange;
function metricLabel(key) {
    const s = key.replace(/^(rate|tot|engines|mem|cache|pfx|spec|queue|pwr|therm|fan|prefill|mtp)\./, '')
        .replace(/_/g, ' ')
        .replace(/tps$/, 'tok/s');
    // U19/U20 human names for the uglier auto-translations.
    return ({ 'token hit pct': 'token hit %', 'lookup hit pct': 'lookup hit %',
              'saved tokens min': 'saved tok/min', 'restored tokens min': 'restored tok/min',
              'accepted tokens s': 'MTP accepted tok/s', 'accept pct': 'accepted %',
              // TITLE-1 + item 1 (user 2026-10-10): the MTP acceptance card
              // title must fit one header line on a w=8 card — 'MTP acc.'
              // (locale wins; this is the auto-translation fallback).
              'acceptance': 'MTP', 'depth acceptance': 'MTP depth acceptance',
              // Item 2 (user 2026-10-10): 'output tokens/s' wraps on the
              // compact card; the sibling of 'average tgs' is 'output tgs'.
              'completion tokens s': 'output tgs',
              // TITLE-1 (user 2026-10-10): 'average generation tok/s' wrapped
              // to two header lines on the compact card; the card now reads
              // the short 'average tgs' (locale wins; this is the fallback
              // for the auto-translation of the avg_generation_tps key).
              'avg generation tok/s': 'average tgs',
              'cycles s': 'verify cycles/s', 'tokens per cycle': 'emitted tok/cycle',
              // SMOOTH-3 stacked cycle-outcome bands (locale normally wins).
              'cyc0 pct': '0 accepted %', 'cyc1 pct': '1 accepted %',
              'cyc2 pct': '2 accepted %', 'cyc3 pct': '3 accepted %',
              'cyc4p pct': '4+ accepted %',
              'total w': 'total W', 'cpu w': 'CPU W', 'gpu w': 'GPU W', 'ane w': 'ANE W',
              'cpu temp c': 'CPU °C', 'gpu temp c': 'GPU °C', 'max rpm': 'max RPM',
              'max pct': 'fan %', 'tokens min': 'tok/min', 'draw': 'power draw',
              'tokens s': 'computed prefill tok/s',
              // BE-decode: locale key normally wins; this keeps the last-
              // resort fallback honest if the locale fetch ever misses.
              'generation.tokens s': 'generation tok/s',
              'cache savings': 'prefill cache savings', 'efficiency': 'prefix cache efficiency',
              'savings': 'specprefill savings', 'depth': 'queue depth', 'temp': 'temperature' })[s] || s;
}
/* Series label for legends/tips: locale first (uplift.metric.<key>), auto
   fallback second. Chart series labels are JS-built, so they go through
   here rather than [data-i18n]. */
function metricSeriesLabel(key) {
    return (C.tf && C.tf('uplift.metric.' + key, metricLabel(key))) || metricLabel(key);
}
/* Build the DOM for one metric card (called once per card, at boot; the
   element is what the grid parks/places from then on). */
/* Options for one metric card, shared by create + reinit (theme/skin).
   Multi-series defs (U19/U20) draw every series on a union x column, get a
   legend, and may put lines on a right-hand y2 axis (different unit).
   SMOOTH-3: def.stack = the LEADING drawn (non-legendOnly) series form a
   100%/absolute stack — their data columns arrive pre-cumulated by
   drawMetricChart (vendor uPlot has no native stack), every stroke except
   the top edge hides, and opts.bands fill between consecutive paths with
   the band's own palette colour. `popout` renders the axis-bearing
   variant of the card (POPOUT-1): real time axis, roomier type. */
function metricServes(def) {
    return def.series && def.series.length ? def.series : [{ key: def.key, fmt: def.fmt }];
}
function metricStackCount(def) {
    if (!def || !def.stack || !def.series) return 0;
    let n = 0;
    for (const s of def.series) { if (s.legendOnly || s.axis) break; n++; }
    return n;
}
function metricOpts(id, def, col, opts) {
    const pop = !!(opts && opts.popout);
    const fmt = metricFormat(def);
    const mult = !!(def.series && def.series.length);
    const sers = metricServes(def);
    const nStack = metricStackCount(def);
    const hasY2 = mult && sers.some(s => s.axis === 'y2' && !s.legendOnly);
    const palette = seriesPalette(col);
    // COLOR-1 (user 2026-10-10): stacked bands own a strong→light ramp of
    // their palette slots mixed toward the card ground — bottom band at
    // the raw slot color and 80% alpha, each band above lighter and
    // thinner — instead of every band at 24% tint over the same ground
    // (the beige wash the user called muted). The same ramp colors the
    // legend markers (see legendMarkers below), so a band and its legend
    // row always match.
    const ground = col.card || col.grid || '#2b2c30';
    // COLORFUL-BANDS (user 2026-10-11: "the MTP graph lost its colour —
    // could we make it colourful again?"): the single-hue ladder (30e5d54)
    // faded the bottom bands to alpha 0.16-0.34 over the card ground; once
    // the rejected band left the stack the whole card read grey. Each band
    // now wears its OWN palette slot, ramped toward the card ground so
    // neighbours stay distinct (KIT.rampColor) — a pure function of the
    // skin palette, so it still re-tints on skin change. The acceptance
    // ceiling keeps its crisp edge, stroked in the top band's slot.
    const rampAt = i => KIT.rampColor(palette[i % palette.length], ground,
                                      Math.max(nStack, 1), i);
    const edgeStroke = palette[(nStack - 1) % palette.length]
                       || col.gold || palette[0] || '#e8a020';
    const series = [{}, ...sers.map((s, i) => {
        const sf = metricFormat({ key: s.key, fmt: s.fmt });
        const c = palette[i % palette.length];
        const sc = s.axis || (s.legendOnly ? 'yleg' : 'y');
        const inStack = i < nStack;
        const o = { label: metricSeriesLabel(s.key), scale: sc,
                    // the acceptance ceiling (top band's upper path) is the
                    // crisp edge, in the top band's own slot; the lower
                    // bands stay stroke-less so the stack reads as filled
                    // areas, not stacked outlines
                    stroke: inStack ? (i === nStack - 1 ? edgeStroke : c) : c,
                    width: (s.legendOnly || (inStack && i < nStack - 1)) ? 0 : (inStack ? 1.4 : 1.6),
                    // BUG-4: same cadence-gap bridge as the big charts —
                    // metricUnionCols mixes live 500 ms and stored 5 s
                    // stamps into one x column.
                    gaps: KIT.gapBridge(),
                    // SMOOTH-3: the FIRST stacked series' area (path to 0)
                    // paints the bottom band; the uPlot opts.bands fill
                    // the rest between consecutive cumulative paths.
                    // Non-stacked cards keep the exact old wash ('1c').
                    fill: (nStack > 1 && i === 0) ? rampAt(0)
                          : (s.area || (!mult && i === 0)) ? tint(c, '1c') : undefined,
                    points: { show: false }, value: (u, v) => sf(v === undefined || v !== v ? null : v) };
        return o;
    })];
    // Every stacked column hides its stroke (bands carry the fills, the
    // top of a 100% stack would only draw a line at the ceiling); band
    // paths build regardless of width — verified against the vendor
    // drawSeries path logic (band dirs come from opts.bands, not stroke).
    const scales = { x: { time: true, range: pinnedXRange(id) },
                     y: { auto: true, range: metricYRange(def) } };
    if (sers.some(s => s.legendOnly)) scales.yleg = { auto: true };
    // SCALE-1: y2 always carries a rate or a count (prefill tok/s, restored
    // tok/min, fan RPM) — those read 0 honestly, so the U8 floor stays.
    if (hasY2) scales.y2 = { auto: true, range: ZERO_FLOOR_RANGE };
    const axes = pop ? [popoutXAxis(cardWindow(id), col), metricYAxis(col, def, true)]
                     : [metricXAxis(cardWindow(id), col), metricYAxis(col, def)];
    if (hasY2) {
        const y2ser = sers.find(s => s.axis === 'y2' && !s.legendOnly);
        axes.push(Object.assign(
            { stroke: col.gold, size: 4, font: axisFont(col), grid: false, gap: 2,
              rotate: 0, space: 50, side: 1, label: '',
              values: (u, vals) => vals == null ? vals
                  : vals.map(v => v == null ? '' : metricYFmt({ key: y2ser.key, fmt: y2ser.fmt || def.fmt })(v)) },
            { scale: 'y2' }));
    }
    const out = {
        width: pop ? 600 : 300, height: pop ? 420 : 100,
        padding: pop ? [10, 8, 4, 0] : [8, 4, 6, 0],   // top: label-centred ticks clip without it; bottom: 0-line gap (2026-09-26)
        ms: KIT.TSTAMP_MS,   // x columns are ms-epoch (TSTAMP_MS in chartkit)
        cursor: { drag: { x: true, y: false, dist: 10 }, points: { show: true, size: pop ? 6 : 5, fill: col.dim } },
        // SWEEP178: live:false like the shared charts. With live:true the
        // vendored build re-paints the value cells on its own deferred draw
        // pass and stamps '—' (null through series.value) right after our
        // legendUpdater painted the real values; the updater owns the cells.
        legend: { show: mult, live: false },
        hooks: { setSelect: [zoomHook(id)] },
        scales, axes, series,
    };
    if (nStack > 1) {
        out.bands = KIT.stackBands(nStack).map((b, i) => Object.assign(b, {
            // stackBands emits pairs (1,2)..(n-1,n) in uPlot series space;
            // band i (0-based) fills between cum(i+1) and cum(i+2), i.e.
            // the share of DRAWN series i+2 (1-based) = palette slot i+1.
            // COLORFUL-BANDS: every band wears its OWN slot through the
            // same ramp the bottom band (series 0 fill) uses — distinct
            // hues, ground-aware strength ladder, skin-pure.
            fill: rampAt(i + 1),
        }));
    }
    // COLOR-1: the legend marker must match its band. uPlot paints the
    // marker border from series.stroke and the background from
    // series.fill — stacked columns hide their stroke (bands carry the
    // fills), so the default marker would show only the bottom band's
    // swatch and four transparent ones (measured in live QA: rows 1-4
    // marker background rgba(0,0,0,0)). Drive marker AND value-cell text
    // off the same ramp the canvas draws with.
    if (nStack > 1) out.legend.markers = { width: 0,
        fill: (u, si) => (si - 1 < nStack) ? rampAt(si - 1)
                                           : palette[(si - 1) % palette.length] };
    return out;
}
/* Visible-x-axis variant of metricXAxis for the pop-out (the compact card
   hides its axis — see metricXAxis; the enlarged view earns the labels). */
function popoutXAxis(win, col) {
    const fmt = win >= 86400 ? FMT_MD : (win < 900 ? FMT_TIME_HMS : FMT_TIME_HM);
    return { stroke: col.dim, width: 1, size: 26, font: axisFont(col, 1.35),
             grid: false, gap: 4, rotate: 0, space: 70,
             values: (s, t) => t.map(ts => fmt.format(ts)) };
}
function createMetricCard(def, park) {
    const id = C.metricBlockId ? C.metricBlockId(def.key) : 'met-' + def.key.replace(/[._]/g, '-');
    if (document.querySelector(`#grid .card[data-block="${id}"]`)) return;
    if (!park && CH_GLUE.upLayout && Array.isArray(CH_GLUE.upLayout.blocks)) {
        if (!CH_GLUE.upLayout.blocks.some(b => b.id === id)) park = true;
    }
    const titleKey = def.titleKey || def.key;   // U19 flagship reads better under its own name
    const sec = document.createElement('section');
    sec.className = 'card grid-stack-item';
    // U24: a gated card whose data has not been seen yet is BORN parked —
    // hidden, no grid slot, no tray pill (renderTray skips unseen gated
    // ids). It keeps its DEFAULT geometry and the probe places it the
    // moment macmon samples appear; the row packer ignores parked cards,
    // so an absent macmon leaves no dead band.
    if (park) sec.classList.add('card-parked');
    sec.dataset.id = id; sec.dataset.tab = 'status'; sec.dataset.block = id;
    sec.setAttribute('gs-id', id);
    const content = document.createElement('div'); content.className = 'grid-stack-item-content';
    const frame = document.createElement('div'); frame.className = 'card-frame metric-card';
    const chrome = document.createElement('div'); chrome.className = 'card-chrome';
    const handle = document.createElement('div'); handle.className = 'card-handle';
    const hatch = document.createElement('span'); hatch.className = 'hatch'; hatch.dataset.icon = 'grip';
    const hText = document.createElement('span');
    hText.setAttribute('data-i18n', 'uplift.metric.' + titleKey);
    hText.textContent = metricLabel(titleKey);
    handle.append(hatch, hText);
    const rm = document.createElement('button');
    rm.type = 'button'; rm.className = 'card-remove'; rm.dataset.icon = 'close';
    rm.title = 'Remove from dashboard';
    rm.setAttribute('data-i18n-title', 'uplift.layout.remove');
    rm.setAttribute('aria-label', C.tf('uplift.layout.remove', 'Remove from dashboard'));
    rm.dataset.i18nAria = 'uplift.layout.remove'; rm.dataset.enAria = 'Remove from dashboard';
    rm.textContent = '×';
    rm.onclick = () => CH_GLUE.removeCard(id);
    chrome.append(handle, rm);
    const pad = document.createElement('div'); pad.className = 'card-pad';
    const h2 = document.createElement('h2');
    const title = document.createElement('span');
    title.setAttribute('data-i18n', 'uplift.metric.' + titleKey);
    title.textContent = metricLabel(titleKey);
    title.dataset.en = metricLabel(titleKey);
    const now = document.createElement('b'); now.className = 'metric-now';
    const right = document.createElement('span'); right.className = 'right';
    right.append(now);
    const note = document.createElement('span'); note.className = 'metric-res';
    right.append(note);
    const tsRow = document.createElement('div');
    tsRow.className = 'ts-row'; tsRow.dataset.block = id;
    tsRow.setAttribute('role', 'group'); tsRow.setAttribute('aria-label', C.tf('uplift.chart.timespan', 'Timespan'));
    tsRow.dataset.i18nAria = 'uplift.chart.timespan'; tsRow.dataset.enAria = 'Timespan';
    const body = document.createElement('div'); body.className = 'card-body metric-body';
    if (CH_GLUE._padObserver) [h2, tsRow, body].forEach(ch => CH_GLUE._padObserver.observe(ch));
    const host = document.createElement('div'); host.className = 'metric-plot';
    host.id = id + '-plot';
    body.append(host);
    h2.append(title, right, tsRow);
    pad.append(h2, body);
    frame.append(chrome, pad); content.append(frame); sec.append(content);
    $('grid').append(sec);
    if (CH_GLUE.applyI18n) CH_GLUE.applyI18n(sec);
    const fmt = metricFormat(def);
    metricCharts.set(id, { chart: null, sec, host, fmt, def, nameEl: title, nowEl: now, noteEl: note });
    _observeCard(sec);
    if (!park) ensureMetricPlot(id);
}
/* ISSUE-2 (small metric cards blank after a theme/skin switch): the rerender
   path destroyed each uPlot and cleared its host, then called
   createMetricCard again — but the CARD DOM was still in the grid, so the
   exists-guard returned immediately and the host stayed empty forever.
   Rebuild the plot inside the existing host instead (colors re-read). */
/* reinit path (theme/skin): rebuild opts the same way create does. */
function reinitMetricPlot(id, col) {
    const e = metricCharts.get(id);
    if (!e) return;
    if (_cardParked(id, e)) {
        if (e.chart) { try { e.chart.destroy(); } catch (_) {} e.chart = null; e.host.textContent = ''; }
        return;
    }
    const prevData = e.chart && e.chart.data && e.chart.data.length ? e.chart.data : (e.lastCols || multInitData(e.def));
    if (e.chart) { try { e.chart.destroy(); } catch (_) {} }
    e.host.textContent = '';
    const c = col || chartColors();
    e.chart = new uPlot(metricOpts(id, e.def, c), prevData, e.host);
    e.drawnSig = null;    // CARD-IDLE: rebuilt canvas (theme/skin) must redraw
    bindCursorTip(e.chart);
    applyCardLegendCompact(e.chart, e.def);   // LEGEND-COMPACT survives theme/skin rebuilds
    if (e.def.series && e.def.series.length) bindCursorUpdater(e.chart);
    if (!e.host._ro) {
        e.host._ro = new ResizeObserver(() => { fitMetricPlot(id); });
        e.host._ro.observe(e.host);
    }
}
function _measureMetricPlot(id) {
    const e = metricCharts.get(id);
    if (!e || !e.chart || _cardParked(id, e)) return null;
    // The card grows/shrinks via the row-height engine; the plot takes the
    // space left after title + timespan row. The floor keeps a bare card
    // readable; CH_GLUE._neededUnits() treats the .metric-plot floor as the
    // content demand, and metric cards size TO that demand exactly.
    const host = e.host;
    // Box-driven height: read what the CARD has left (pad bottom - body
    // top - pad's bottom padding), NOT host.clientHeight — a stretched
    // flex host reports the uPlot wrapper's stale inline size, which
    // locks the chart at its largest-ever height and bleeds past the box.
    const pad = e.host.closest('.card-pad');
    const cont = e.host.closest('.grid-stack-item-content');
    let h = 96;   // matches .metric-plot min-height (card taller for the 0-line, 2026-09-26)
    if (pad && cont) {
        // Bottom reference = the GRID BOX, never the pad: a stretched pad
        // reports its own stale grown height and the loop gets stuck at
        // the largest size it ever reached. The box is engine truth.
        const cs = getComputedStyle(pad);
        const padBottom = parseFloat(cs.paddingBottom) || 0;
        const border = parseFloat(getComputedStyle(e.host.closest('.card')).borderTopWidth) || 0;
        h = Math.max(64, Math.round(cont.getBoundingClientRect().bottom - border
            - e.host.parentElement.getBoundingClientRect().top - padBottom));
    }
    // LEGEND-COMPACT (user 2026-10-10: "the values under the graphs for
    // memory and mtp acceptance are outside of the boxes"): uPlot renders
    // the legend BELOW the canvas inside the wrapper, but the box-driven
    // fit only ever sized the canvas — every legend row spilled past the
    // card border. The HOST box (set by the row engine via the content
    // demand) is the allocation: carve the legend height out of it and
    // size the canvas into the remainder. Never grow the host here — the
    // host's own ResizeObserver re-fires this fit, and adding lgH would
    // ratchet host = h + lgH upward on every pass (unstable fixed point
    // whenever lgH > the 32px headroom above the canvas floor).
    const lg = host.querySelector('.u-legend');
    const lgH = (lg && lg.childElementCount)
        ? Math.ceil(lg.getBoundingClientRect().height) || 0 : 0;
    h = Math.max(64, h - lgH);
    return { e, host, wrap: host.querySelector('.uplot'), w: host.clientWidth, h, lgH };
}
function _applyMetricFit(m) {
    if (!m) return;
    const { e, host, wrap, w, h, lgH } = m;
    host.style.height = (h + lgH) + 'px';
    if (wrap) wrap.style.height = (h + lgH) + 'px';   // setSize only ever grows it
    if (w > 0) e.chart.setSize({ width: w, height: h });
}
function fitMetricPlot(id) { _applyMetricFit(_measureMetricPlot(id)); }
/* LEGEND-COMPACT (user 2026-10-10): s.legendHide drops a series row from
   the CARD legend. The vendored uPlot has no per-series legend toggle —
   the rows exist 1:1 with series (after an optional Time row, same probe
   legendUpdater uses) — so hide them by DOM right after the plot builds.
   Everything else keeps the full story: hover values ride the tooltip
   (bindCursorTip, its own DOM), the pop-out rebuilds through metricOpts
   WITHOUT this pass (uplift_popout.js owns its legend), and the data
   columns are untouched, so legendUpdater still maps rows by position. */
function applyCardLegendCompact(chart, def) {
    if (!chart || !def || !def.series) return;
    const hidden = def.series.map((s, i) => (s.legendHide ? i : -1)).filter(i => i >= 0);
    if (!hidden.length) return;
    const rows = [...chart.root.querySelectorAll('.u-legend .u-series')];
    if (!rows.length) return;
    const hasTimeRow = rows[0].querySelector('.u-label')?.textContent === 'Time';
    const seriesRows = hasTimeRow ? rows.slice(1) : rows;
    for (const i of hidden)
        if (seriesRows[i]) seriesRows[i].style.display = 'none';
}
function fitAllMetricPlots() {
    const fits = [];
    for (const id of metricCharts.keys()) {
        const m = _measureMetricPlot(id);
        if (m) fits.push(m);
    }
    for (const m of fits) _applyMetricFit(m);
}
function metricXAxis(win, col) {
    const fmt = win >= 86400 ? FMT_MD : FMT_TIME_HM;
    // Sparkline cards: uPlot never fitted readable time labels into the short
    // band (default 30° rotation + tick space), so its 26px band was dead
    // space that pushed the y=0 line to card mid-height. Hide the axis
    // entirely — the band collapses, the 0-line sits at the bottom with the
    // 6px plot padding keeping the label off the card edge. Timespans are
    // already selected by the 1m..7d buttons above each chart. (2026-09-26)
    return { show: false, stroke: col.dim, width: 1, rotate: 0, font: axisFont(col),
             values: (s, t) => t.map(ts => fmt.format(ts)) };
}
/* Compact axis labels with units (user 2026-09-21: raw y-labels like
   '1234567' clipped inside the 30px gutter of the small metric cards).
   <=4 chars so the 26px gutter never clips; ticks thin out via space,
   rotate is pinned off — rotated labels reach past the gutter too. */
function metricYFmt(def) {
    // U40: RAM/cache byte axes read in binary GiB/MiB (matches fmtBytes).
    if (/(bytes)/.test(def.key))
        return v => (v === 0 ? '0'
                     : v >= 2 ** 30 ? (v / 2 ** 30).toFixed(v >= 2 ** 34 ? 0 : 1) + 'Gi'
                                    : (v / 2 ** 20).toFixed(0) + 'Mi');
    return v => (Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(1) + 'M'
                 : Math.abs(v) >= 1e3 ? Math.round(v / 1e3) + 'k'
                 : String(Math.round(v * 10) / 10));
}
function metricYAxis(col, def, popout) {
    // Adaptive gutter (user 2026-10-10: the memory card's '32Gi'/'102Gi'
    // ticks clipped at the canvas edge — the old fixed size:4 pulled the
    // plot to full width but cut the label down to 'Gi'). uPlot calls
    // size() with the FORMATTED tick values on every resolution pass, so
    // measure the widest one instead of guessing a fixed gutter:
    // mono glyphs are 0.6em (9px font -> 5.4px/char) plus a small pad.
    // Cap at 48 (metric cards are ~380px wide; never steal more).
    const gut = (u, vals) => {
        let m = 0;
        if (vals) for (const v of vals) { if (v == null) continue; for (const seg of String(v).split('\n')) if (seg.length > m) m = seg.length; }
        return m ? Math.min(48, Math.ceil(m * 5.4) + 4) : 4;
    };
    return popout
        ? { stroke: col.dim, size: 34, font: axisFont(col, 1.35), grid: true,
            gap: 6, rotate: 0, space: 44, label: '',
            values: (u, vals) => vals == null ? vals : vals.map(v => v == null ? '' : metricYFmt(def)(v)) }
        : { stroke: col.dim, size: gut, font: axisFont(col), grid: true, gap: 2,
            rotate: 0, space: 26, label: '',
            values: (u, vals) => vals == null ? vals : vals.map(v => v == null ? '' : metricYFmt(def)(v)) };
}
/* POLL-BATCH (user 2026-10-14: "several requests/s while sitting in stats"):
   every card used to fetch its OWN /metrics/series call on the same 4.5 s
   TTL — a dozen visible cards = a dozen parallel requests per tick. The
   server already takes key LISTS (that's the power-chip call), so a window
   is fetched ONCE for the union of its visible cards' keys. The cache is
   keyed by WINDOW today; this only widens the key set a fetch carries and
   makes the in-flight lease one-per-window (sk = w) instead of
   one-per-card-keylist. GATED-EMPTY rules are unchanged and now work for
   the whole window: answered-but-absent keys are still remembered as []. */
function windowKeys(w) {
    const out = [];
    for (const [cid, ce] of metricCharts) {
        if (_gateHidden(ce.def)) continue;      // parked cards request nothing
        if (_cardParked(cid, ce)) continue;
        if (windowParam(cardWindow(cid)) !== w) continue;
        for (const s of metricServes(ce.def))
            if (out.indexOf(s.key) < 0) out.push(s.key);
    }
    return out;
}
function drawWindow(w) {
    for (const [cid, ce] of metricCharts) {
        if (ce.onScreen === false && !_popOpen(cid)) continue;   // CARD-IDLE: catches up on scroll-in
        if (windowParam(cardWindow(cid)) === w) drawMetricChart(cid);
    }
}
function metricFetch(id, force) {
    const e = metricCharts.get(id);
    if (!e) return;
    // U24: a gated card that has not been revealed yet (parked — no macmon
    // data) must not fetch or draw: no series cost, no empty-column cache
    // entries. Same network footprint as when the card did not exist.
    if (_gateHidden(e.def) || _cardParked(id, e)) return;
    const w = windowParam(cardWindow(id));
    const keys = windowKeys(w);
    const key = keys.join(',');
    const cache = metricCache[w] || (metricCache[w] = { ver: ++_cacheVerSeq, data: {}, at: 0, fails: 0, bucket_s: 0,
                                                        full: false, maxTs: 0 });
    // TAIL-1 (user 2026-10-14: "74 KB every 5 s — unacceptable"). Two
    // past attempts and why they were wrong: POP-PIN's 4.5 s TTL made the
    // livefeed's 1 Hz draw loop re-fetch the FULL window every tick (that
    // IS the 5 s clock — no setInterval change can stop it); flattening
    // the TTL to 60 s instead starves every card whose key the 2 Hz live
    // ring does not carry (the ring holds throughput/memory keys only).
    // The honest split: FINE-resolution windows (the default 5 m/15 m —
    // the heavy ones) keep POP-PIN freshness but fetch INCREMENTALLY
    // (after=<newest ts held>): steady-state response is the few points
    // the collector committed since the last tick, hundreds of bytes, not
    // 74 KB. Downsampled windows (1 h+: server averages, tail-appending
    // raw points onto avg buckets would misrepresent resolution) re-fetch
    // whole until the first tail lands. A tail on a DOWNSAMPLED
    // window appends raw fine points past the newest avg bucket — the
    // same shape the 5 m chart has always drawn (finer at the live edge,
    // coarser behind), and the next forced full re-fetch recomputes the
    // partial last bucket honestly. MAX_SERIES_POINTS is 20 000, so 1 h
    // and 24 h windows served nearly RAW points per window read, measured
    // 136 KB / 3.3 MB) — without a tail path those were the next 74 KB.
    const tailOk = cache.full && cache.maxTs > 0 && !cache.tailBreak;
    const ttl = tailOk ? 4500
            : (cardWindow(id) >= 604800 ? 60000 : 15000);
    const stale = cache.fails > 2 ? Date.now() - cache.at > 30000 : Date.now() - cache.at > ttl;
    // The cache is keyed by WINDOW and shared across cards. Gated cards
    // (temperature/power) are created after the boot fetch filled this
    // window with the older cards' keys — freshness alone then starved the
    // new card of its own series ("loads with no data on refresh; clicking
    // a timeframe fixes it"). A window whose cache is missing a requested
    // key is NOT fresh for this card, regardless of its timestamp.
    const missing = keys.some(k => !(k in cache.data));
    if (!force && !stale && !missing) { drawMetricChart(id); return; }
    // POLL-BATCH: ONE in-flight lease per WINDOW — cards of the same window
    // that arrive later in the draw loop find the lease held and skip; they
    // drew from cache in the loop already and are redrawn by drawWindow()
    // when the shared response lands (STALE-LEASE unchanged).
    const sk = 'W|' + w;
    const seq = (_seq[sk] = (_seq[sk] || 0) + 1);
    // STALE-LEASE: a fetch whose promise never settles (server wedged
    // mid-response — measured: three cards frozen at one tail for 12 min
    // in a visible tab) would hold the dedupe slot forever, because
    // .finally only runs when the promise settles. An in-flight entry
    // older than 20 s no longer blocks a retry; the orphan response is
    // discarded by the _seq guard when (if) it ever lands.
    const inflight = _fetching.get(sk);
    if (inflight && Date.now() - inflight.t < 20000) return;
    _fetching.set(sk, { t: Date.now(), seq });
    // Freshness stamps at REQUEST issue, not at response: with a slow
    // query, a response-stamped clock re-added the whole RTT to every
    // cycle — the next 5 s tick still saw '< TTL' and skipped, and the
    // period doubled (live proof: 6.9 s fetch gaps, values lagging a
    // full extra tick before popping). Request-stamped, the next draw
    // tick after TTL elapses always sees the data as due.
    cache.at = Date.now();
    const url = `${API}/uplift/api/metrics/series?keys=${encodeURIComponent(key)}&window=${w}`
              + (tailOk && !missing ? `&after=${cache.maxTs.toFixed(3)}` : '');
    CH_GLUE.fetchJson(url)
        .then(d => {
            cache.fails = 0;
            cache.ver = ++_cacheVerSeq;      // CARD-IDLE: data changed
            const rawMap = d.series_map || {};
            const map = {};
            for (const [k, raw] of Object.entries(rawMap)) map[k] = unpackCols(raw, d.bucket_s);
            if (d.after !== undefined) {
                // TAIL-1 incremental: merge-append only points past what we
                // hold; a hole (missed ticks — sleep, lease race) trips
                // tailBreak so the NEXT fetch is full and repairs it.
                let gap = false;
                // ts is epoch SECONDS here: a hole is > 180 s between points.
                // A key that was known but empty and now gets points is not
                // a hole (sparse keys like embedding/mtp start that way).
                for (const [k, pts] of Object.entries(map)) {
                    if (!Array.isArray(pts)) continue;
                    const cur = cache.data[k] || (cache.data[k] = []);
                    for (const p of pts) {
                        if (cur.length && p.ts <= cur[cur.length - 1].ts) continue;
                        if (cur.length && p.ts - cur[cur.length - 1].ts > 180) gap = true;
                        cur.push(p);
                    }
                }
                cache.tailBreak = gap;
            } else {
                Object.assign(cache.data, map);
                cache.full = true;
                cache.tailBreak = false;
            }
            // Record every REQUESTED key as known — an answered-but-absent
            // key (collector stopped) gets an empty column, not a forever-
            // missing one. Without this the missing-key rule above would
            // re-fetch this window on every 5 s tick for data that never
            // comes. Failed fetches keep the keys missing (retry next tick).
            for (const k of keys) if (!(k in cache.data)) cache.data[k] = [];
            // A tail answer is raw (bucket_s 0); only a full read says how
            // the window's history was binned.
            if (d.after === undefined) cache.bucket_s = d.bucket_s || 0;
            // newest ts + window-bounded trim: a week-long tab session may
            // tail-append thousands of points per key; the chart cutoff is
            // one window, keep exactly that much history in memory.
            const winS = cardWindow(id) + 60;
            const floor = Date.now() / 1000 - winS;
            let m = 0;
            for (const pts of Object.values(cache.data)) {
                let i = 0;
                while (i < pts.length && pts[i].ts < floor) i++;
                if (i) pts.splice(0, i);
                if (pts.length && pts[pts.length - 1].ts > m) m = pts[pts.length - 1].ts;
            }
            cache.maxTs = m;
        })
        .catch(() => { cache.fails++; cache.at = Date.now(); })
        .finally(() => {
            // Release only OUR lease — a retry that took over the slot
            // (STALE-LEASE) must not be unlocked by this older request.
            const l = _fetching.get(sk);
            if (l && l.seq === seq) _fetching.delete(sk);
            // POLL-BATCH: the shared response carries EVERY card of this
            // window — redraw them all, not just the card that won the lease.
            if (_seq[sk] === seq) drawWindow(w);
        });
}
/* Initial uPlot data: one column per series slot (multi defs reserve a
   column each so legend rows exist before the first fetch). */
function multInitData(def) {
    const n = metricServes(def).length;
    const cols = [[]];
    for (let i = 0; i < n; i++) cols.push([]);
    return cols;
}
/* Union-timestamp alignment (same rule as the throughput/memory charts:
   uPlot needs ONE shared x column): every series maps onto the sorted
   union of its key's sample timestamps; gaps stay null. */
function metricUnionCols(def, data, winMs, entry, ver, live) {
    const sers = metricServes(def);
    // One alignment per card. Stored columns change with cache.ver. Live
    // arrays slide in place, and liveCol returns a fresh wrapper each time;
    // compare samples against the prior conversion, not wrapper identity.
    const prev = entry.union;
    let same = prev && prev.data === data && prev.ver === ver && prev.winMs === winMs
        && prev.keys.length === sers.length;
    const cols0 = sers.map(({key}, i) => {
        const lc = live[key];
        const old = prev && prev.cols0[i];
        if (same && (prev.keys[i] !== key || prev.live[i] !== !!lc)) same = false;
        if (!lc) return data[key] || [];
        if (same && old.length === lc.ts.length && old.every((q, j) =>
            q.ts === lc.ts[j] / 1000 && q.v === lc.v[j])) return old;
        same = false;
        return lc.ts.map((t, j) => ({ ts: t / 1000, v: lc.v[j] }));
    });
    // STALL-FREEZE (partner of pinnedXRange): the cutoff anchors to the
    // NEWEST sample, not to Date.now(). A stalled window group then holds
    // its last [edge-window, edge] slice frozen on screen instead of
    // quietly draining away. Fresh data behaves as before (newest ≈ now).
    // (.ts values are SECONDS; cutoff arithmetic is ms.)
    let newest = 0;
    for (const c of cols0) if (c.length) newest = Math.max(newest, c[c.length - 1].ts);
    const edge = newest ? Math.min(newest * 1000, Date.now()) : Date.now();
    const cutoff = edge - winMs;
    if (same && prev.cutoff === cutoff) return prev.cols.slice();
    const cut = cols0.map(c => c.filter(p => p.ts * 1000 >= cutoff));
    const ts = [...new Set(cut.flatMap(p => p.map(q => q.ts * 1000)))].sort((a, b) => a - b);
    const cols = [ts];
    for (const col of cut) {
        const m = new Map(col.map(q => [q.ts * 1000, q.v]));
        cols.push(ts.map(t => (m.has(t) ? m.get(t) : null)));
    }
    // Consumers replace individual slots for smoothing and stacking.
    entry.union = { data, ver, winMs, cutoff, cols0, cols: cols.slice(),
        keys: sers.map(s => s.key), live: sers.map(s => !!live[s.key]) };
    return cols;
}
let _drewSync = false;
function drawMetricChart(id) {
    _drewSync = true;
    const e = metricCharts.get(id);
    if (!e || _gateHidden(e.def) || _cardParked(id, e)) return;   // U24: hidden/parked card = no work
    if (!e.chart) ensureMetricPlot(id);
    const w = windowParam(cardWindow(id));
    const cache = metricCache[w] || { data: {}, bucket_s: 0 };
    const winMs = cardWindow(id) * 1000 + 60000;
    // FAST-1: short-window eligible series draw from the 2 Hz live ring
    // when it is fresh; the stored fetch still backfills everything the
    // ring does not cover (feed dead -> columns fall through unchanged).
    const win = cardWindow(id);
    const liveOn = LF.liveForWindow(win);
    // CARD-IDLE: on the idle path, a card with no live column and an
    // unchanged window cache would paint the same picture - skip it.
    const liveCapable = liveOn
        && metricServes(e.def).some(s => !s.legendOnly && LF.liveUsable(s.key));
    const sig = w + '|' + (cache.ver || 0) + '|' + win + '|'
        + (cardZoom[id] ? cardZoom[id].join(',') : '');
    if (_idleDraw && !liveCapable && e.drawnSig === sig && !_popOpen(id)) return;
    let liveUsed = false;
    const live = Object.create(null);
    if (liveOn) {
        // LIVE-UNION-1 (user 2026-10-11: MTP card 'moves but doesn't draw
        // any datapoints, the 0 line only appears after a refresh'): only
        // DRAWN series may push their live column into the union x. A
        // legendOnly key never paints a path, but its 2 Hz stamps extend
        // the union x beyond the last stored sample — and that live-only
        // tail (measured: 15.8 s past the last 5 s band point, 94% of rows
        // null in every stacked column) makes uPlot's gap-clip wipe the
        // whole band render: the stack vanished while the badge claimed
        // '2 Hz'. Live A/B on the running board: tail rows present 192 px
        // drawn, tail trimmed 820 px, full stored-only 826 px. On boot the
        // ring is still empty so the first draws are stored-only and the
        // line appears — the exact refresh-dependent symptom. The legend
        // row of a legendOnly key reads the honest 5 s value instead.
        const sers = metricServes(e.def).filter(s => !s.legendOnly);
        if (sers.some(s => LF.liveUsable(s.key))) {
            for (const s of sers) {
                if (!LF.liveUsable(s.key)) continue;
                live[s.key] = LF.liveCol(s.key);
                liveUsed = true;
            }
        }
    }
    const cols = metricUnionCols(e.def, cache.data, winMs, e, cache.ver, live);
    // U40: rate gauges are per-tick counter deltas — spiky by construction.
    // Smooth the drawn+hovered columns with a window-scaled centered mean
    // (the note badge replaces 'live'). Long windows are already avg-
    // downsampled server-side (bucket >= 60 s), so smoothing there is
    // double-averaging and stays off.
    const k = cardWindow(id) <= 300 ? 3 : cardWindow(id) <= 3600 ? 5 : 1;
    let smoothed = false;
    if (k > 1 && cache.bucket_s < 60) {
        const sers = metricServes(e.def);
        for (let i = 0; i < sers.length; i++) {
            if (!C.smoothKey(sers[i].key)) continue;
            cols[i + 1] = C.movingAverage(cols[i + 1], k);
            smoothed = true;
        }
    }
    // SMOOTH-3: stacked card -> feed uPlot the CUMULATIVE columns (bands
    // fill between consecutive paths; the vendor build has no native
    // stack). The RAW columns stay on the entry: the legend/tooltip read
    // them, so a hovered row shows the band's own share, never the sum.
    const nStack = metricStackCount(e.def);
    if (nStack > 1) {
        const bandCols = cols.slice(1, nStack + 1);
        e.rawCols = bandCols.map(c => c.slice());
        const cum = KIT.stackCumulative(bandCols);
        for (let i = 0; i < nStack; i++) cols[i + 1] = cum[i];
    } else {
        e.rawCols = null;
    }
    e.lastCols = cols;
    e.chart.setData(cols);
    e.drawnSig = liveCapable ? null : sig;
    e.chart._rawSeries = e.rawCols;
    if (popHooks.ref) popHooks.ref.onMetricDraw(id, cols, e.rawCols);
    // SWEEP178: with legend.live:false the vendored build paints value
    // cells only on cursor events, so idle multi-series cards showed '—'
    // forever. Shared charts already refresh their legend after setData
    // (redrawCharts -> legendUpdater); metric cards must do the same.
    if (e.def.series && e.def.series.length) legendUpdater()(e.chart);
    // per-card x-axis format follows this card's window
    e.chart.axes[0] = metricXAxis(cardWindow(id), chartColors());
    // big readout = the card's headline metric
    // STACKED card: the ceiling IS the headline (share of cycles accepting
    // at least one draft = top cumulative, floats below 100; see core def).
    // Reading findIndex(def.key) would show token-level accept_pct while
    // the visual stack floats at cycle acceptance — two disagreeing
    // numbers on one card (user: the stack should graph the acceptance).
    let pi;
    if (metricStackCount(e.def) > 1) pi = metricStackCount(e.def);   // top cumulative
    else pi = 1 + metricServes(e.def).findIndex(s => s.key === e.def.key);
    if (pi < 1) pi = 1;
    const pcol = cols[pi > 0 ? pi : 1] || [];
    let last = null;
    for (let i = pcol.length - 1; i >= 0; i--) if (pcol[i] != null) { last = pcol[i]; break; }
    e.nowEl.textContent = fmtLast(e.fmt, last);
    const bits = [];
    // FAST-1: say which clock drew this card. '2 Hz' is a unit token
    // (like GiB — locale-neutral), and the live columns always ride the
    // k=3 smoothing path below, so the existing 'smoothed' key carries it.
    if (liveUsed) bits.push('2 Hz');
    if (cache.bucket_s >= 60) bits.push(`${C.tf('uplift.explore.avg', 'averaged')} ≤ ${fmtSpan(Math.max(60, cache.bucket_s))}`);
    const ppts = cache.data[e.def.key] || [];
    if (ppts.length && ppts[ppts.length - 1].res === 'hourly') bits.push(C.tf('uplift.explore.hourly', 'hourly rollups'));
    // HONEST ABSENCE (user 2026-09-29: prefix-cache cards showed 0 forever):
    // when NO series arrived for this window the collector has gone quiet
    // (loaded engines stopped reporting those counters — e.g. pfx.* dies
    // when no block-aware-cache engine is resident). Saying 'live' over an
    // empty plot reads as "metric is alive and zero" — say it instead.
    const anyPts = metricServes(e.def).some(s => (cache.data[s.key] || []).length);
    if (!anyPts && !liveUsed) bits.push(C.tf('uplift.explore.no_data', 'no data in window'));
    else if (smoothed) bits.push(C.tf('uplift.explore.smoothed', 'smoothed'));
    e.noteEl.textContent = bits.length ? bits.join(' · ') : C.tf('uplift.req.source.active', 'live');
}
/* Latest reading gets real precision; hover stays compact. Both share one
   formatter so the legend and the big readout can never disagree. */
function fmtLast(fmt, v) {
    if (v === null || v === undefined) return '—';
    const s = fmt(v);
    if (/^\d+(\.\d+)?$/.test(s) && Math.abs(v) >= 10) return fmtNumberPrecise(v);
    return s;
}
function fmtNumberPrecise(v) { return C.fmtNumber(v); }
/* CARD-IDLE (user 2026-11-02: browser energy). The live frame path asks
   for a card redraw about once a second. Two kinds of card gain nothing
   from it and are skipped on that path ONLY (drawAllMetricCharts(true)):
   - cards outside the viewport (IntersectionObserver, 200 px margin) - a
     card that scrolls into view catches up at once from its cache;
   - cards whose drawn series have no live twin and whose window cache did
     not change since their last draw: the picture would be identical (the
     x edge anchors to the newest sample, STALL-FREEZE), and new data
     redraws them through drawWindow() when the fetch lands.
   Every other caller (tab entry, window change, theme, locale, resize)
   keeps the full redraw. */
let _idleDraw = false;
let _cacheVerSeq = 0;
let _cardIO = null;
function _observeCard(sec) {
    if (typeof IntersectionObserver === 'undefined' || !sec) return;
    if (!_cardIO) _cardIO = new IntersectionObserver((entries) => {
        for (const en of entries) {
            const cid = en.target.dataset.block;
            const ce = metricCharts.get(cid);
            if (!ce) continue;
            const was = ce.onScreen !== false;
            ce.onScreen = en.isIntersecting;
            if (ce.onScreen && !was && !document.hidden
                    && document.documentElement.dataset.tab === 'status')
                metricFetch(cid, false);   // draws from cache, fetches if due
        }
    }, { rootMargin: '200px 0px' });
    _cardIO.observe(sec);
}
function _popOpen(id) {
    const ref = popHooks.ref;
    return !!(ref && ref.isOpen && ref.isOpen(id));
}
function drawAllMetricCharts(idle) {
    _idleDraw = !!idle;
    try {
        for (const id of [...metricCharts.keys()]) {
            if (_idleDraw && (metricCharts.get(id) || {}).onScreen === false
                && !_popOpen(id)) continue;
            _drewSync = false;
            metricFetch(id, false);
            if (!_drewSync) drawMetricChart(id);
        }
    } finally {
        _idleDraw = false;
    }
}
function relabelExplore() {
    // JS-built dynamic bits (window chips + per-card readouts); i18n-named
    // titles are [data-i18n] and covered by CH_GLUE.applyI18n already.
    renderCardTsRows(true);
    CH_GLUE.refitUpliftBlocks();   // chip rows just materialised: demand changed
    for (const [id, e] of metricCharts) {
        if (!e.chart) continue;
        const sers = metricServes(e.def);
        for (let i = 0; i < sers.length; i++)
            e.chart.series[i + 1].label = metricSeriesLabel(sers[i].key);
        // uPlot writes legend label CELLS at init only (setSeries carries a
        // text update we do not fire) — cards created before the locale
        // fetch landed kept their English auto-labels forever (U33 merged
        // card showed 'sys.used bytes' after a relabel). Rewrite the cells.
        const rows = [...e.chart.root.querySelectorAll('.u-legend .u-series')];
        rows.forEach((row, i) => {
            const lab = row.querySelector('.u-label');
            if (lab && e.chart.series[i + 1]) lab.textContent = e.chart.series[i + 1].label;
        });
        drawMetricChart(id);
    }
}

function clearMainChartHover() {
    /* Pointer left the plot: drop the pinned hover so legends show latest again. */
    for (const sel of ['#chart-tps', '#chart-mem']) {
        const el = $(sel.slice(1));
        if (el) el.addEventListener('mouseleave', () => {
            hoverTs.set(sel === '#chart-tps' ? tpsChart : memChart, null);
            const c = sel === '#chart-tps' ? tpsChart : memChart;
            if (c) { c.setCursor({ idx: c.data[0].length - 1 }, false); }
        });
    }
}
clearMainChartHover();
function createUsageChart() {
    const el = $('chart-usage');
    if (!el) return;
    if (usageChart) usageChart.destroy();
    const col = chartColors();
    usageChart = new uPlot({
        width: el.clientWidth || 600, height: 200,
        ms: KIT.TSTAMP_MS,   // x column is ms-epoch (uplift_usage.js: base.getTime())
        scales: { x: { time: true }, y: { auto: true, range: ZERO_FLOOR_RANGE } },  // U8
        axes: [{ stroke: col.dim, size: 36, font: axisFont(col),
                 values: (s, t) => t.map(ts => FMT_TIME_HM.format(ts)) },
               yAxis(col, { grid: true })],
        series: [{ label: 'tokens' }, line('tokens', 'blue', true)],
        cursor: { drag: { x: false, y: false }, points: { show: true, size: 6, fill: col.dim } },
        legend: { show: false },
    }, [[], []], el);
    bindCursorTip(usageChart);
}

function markHistoryDirty() { historyDirty = true; loadChartHistory(); }

/* U11 live memory line + U38 GiB columns: the collector's mem.* ticks
   (enforcer footprint + both absolute limits) are the points pushed into
   the Memory chart. /admin/api/stats has no system-memory fields
   (model_memory_used is phys_footprint — flat), so the newest stored
   samples come from /metrics/latest, refreshed at most every 10s.
   U30: the same latest-fetch carries rate.cached_tokens_s — the throughput
   chart's live dotted prefill-colour line (no stats field for it either). */
let sysFetching = false, sysAt = 0;
// MEM-TRUE-2 (2026-10-19): each of the three memory figures carries its OWN
// sample timestamp now. The old shape kept ONE timestamp (the used line's)
// and stamped the two ceilings with it, so a ceiling the collector stopped
// writing kept a fresh-looking value forever — measured on the devbox: the
// header showed "iogpu wired limit 28" off a row from 6 days ago (kernel
// sysctl is unset now, so the key has no current sample). /metrics/latest
// answers the newest row of every key regardless of age, so freshness must
// be judged per key against that row's own ts.
let sysLive = {};                       // key -> {v: GiB, ts: ms of the sample}
const SYS_STALE_MS = 120_000;
const SYS_LIVE_KEYS = ['mem.used_bytes', 'mem.custom_ceiling_bytes',
                       'mem.iogpu_limit_bytes'];
function sysGiB(key) {
    const p = sysLive[key];
    return (p && typeof p.v === 'number' && Date.now() - p.ts < SYS_STALE_MS)
        ? p.v : null;
}
let cachedTps = null, cachedTpsTs = 0;
// BE-prefill: live per-tick computed-prefill rate (the chart's prefill
// line). /admin/api/stats only carries the session AVERAGE (avg_prefill_tps)
// — one request cannot move it visibly, the bug this replaces. The
// collector's prefill.tokens_s IS the current rate; rides the same
// latest-fetch below, stale reads push null (never a stale number).
let prefillLiveTps = null, prefillLiveTs = 0;
// BE-decode: live per-tick generation tok/s (the chart's generation line).
// /admin/api/stats only carries avg_generation_tps — the session LIFETIME
// average, mathematically nearly flat ("like cumulative stats"). The
// collector's generation.tokens_s IS the current rate; rides the same
// latest-fetch below, stale reads push null (never a stale number).
let genLiveTps = null, genLiveTs = 0;
// MTP accepted draft tok/s (the chart's 4th line). Collector-written every
// tick (zeros included), so a stale-free absence window is not needed the
// way gen/prefill need theirs; same 120 s staleness rule keeps it honest.
let mtpLiveTps = null, mtpLiveTs = 0;
// EMBED-1: live per-tick embedding tok/s (the chart's 5th line). Same
// collector tick, same latest-fetch, same 120 s staleness rule as mtp.
let embedLiveTps = null, embedLiveTs = 0;
async function refreshSysPct() {
    // POLL-BATCH-2: these latest-reads feed the Status chart pair only.
    // While another tab shows, the fetch is pure waste — the values stay
    // in the columns, and the next s-frame/status entry refreshes again.
    if (document.hidden || document.documentElement.dataset.tab !== 'status') return;
    const now = Date.now();
    if (sysFetching || now - sysAt < 10_000) return;
    sysFetching = true; sysAt = now;
    try {
        const r = await CH_GLUE.fetchJson(`${API}/uplift/api/metrics/latest?keys=` +
            encodeURIComponent('mem.used_bytes,mem.custom_ceiling_bytes,mem.iogpu_limit_bytes,rate.cached_tokens_s,prefill.tokens_s,generation.tokens_s,mtp.accepted_tokens_s,embedding.tokens_s'));
        const lat = (r && r.latest) || {};
        // Rebuild wholesale: a key the collector stopped writing must drop
        // out of the header on the next poll, not ride the previous map.
        const next = {};
        for (const k of SYS_LIVE_KEYS) {
            const p = lat[k];
            if (p && typeof p.v === 'number')
                next[k] = { v: +(p.v * GIB).toFixed(3), ts: (p.ts || 0) * 1000 };
        }
        sysLive = next;
        const c = lat['rate.cached_tokens_s'];
        if (c && typeof c.v === 'number') { cachedTps = c.v; cachedTpsTs = c.ts * 1000; }
        const pl = lat['prefill.tokens_s'];
        if (pl && typeof pl.v === 'number') { prefillLiveTps = pl.v; prefillLiveTs = pl.ts * 1000; }
        const gl = lat['generation.tokens_s'];
        if (gl && typeof gl.v === 'number') { genLiveTps = gl.v; genLiveTs = gl.ts * 1000; }
        const ml = lat['mtp.accepted_tokens_s'];
        if (ml && typeof ml.v === 'number') { mtpLiveTps = ml.v; mtpLiveTs = ml.ts * 1000; }
        const el = lat['embedding.tokens_s'];
        if (el && typeof el.v === 'number') { embedLiveTps = el.v; embedLiveTs = el.ts * 1000; }
    } catch (_) { /* keep last value */ }
    finally { sysFetching = false; renderMemLabel(); }
}

/* Memory & cache card header (#mem-label): the three absolute figures the
   chart plots, as "name value" pairs on the GiB ladder (user 2026-10-02:
   replaces the old "XX% ok" memory-pressure readout, which compared
   /admin/api stats against a budget the chart no longer draws). Values are
   unit-less by request; the GiB axis says the unit. Absent series (unset
   ceiling, no macmon iogpu sample) show '—', never a stale number — and
   MEM-TRUE-2 made "absent" mean per key: each figure expires on its OWN
   sample time, so a ceiling the collector stopped writing cannot ride the
   footprint's fresh timestamp in as if it were live. */
function renderMemLabel() {
    const el = $('mem-label');
    if (!el) return;
    const parts = [[C.tf('uplift.chart.omlx_memory', 'omlx memory'), sysGiB('mem.used_bytes')],
                   [C.tf('uplift.chart.settings_ceiling', 'settings ceiling'), sysGiB('mem.custom_ceiling_bytes')],
                   [C.tf('uplift.chart.iogpu_limit', 'iogpu wired limit'), sysGiB('mem.iogpu_limit_bytes')]];
    if (!parts.some(p => p[1] !== null)) { el.textContent = ''; return; }
    // DOM construction, not innerHTML (project rule); b styling exists in
    // .card h2 .right b.
    el.textContent = '';
    parts.forEach(([name, val], i) => {
        if (i) el.append(' / ');
        el.append(name + ' ');
        const b = document.createElement('b');
        b.textContent = (typeof val === 'number')
            ? String(Math.round(val * 10) / 10) : '—';
        el.append(b);
    });
}

/* U20 header chips: the VALUE mirrors the graph card header ("live"
   readout) exactly — the newest sample of the card's PRIMARY key (power:
   pwr.total_w; temperature: therm.cpu_temp_c, the card's own first
   series), same fetch window, last-non-null, no averaging, no smoothing.
   U20's 60 s mean/max aggregation is retired to the TOOLTIP (the safety
   readout stays one hover away); a chip whose number could never equal
   the header number right below it read as a defect (user 2026-10-08:
   "the temperature at the top should be the same as the live temperature
   in the graph header; same goes for watts"). Refresh 10 s ≈ the card's
   own redraw cadence; the stored series is the only clock here — macmon
   keys are deliberately never 2 Hz fast-sampled (FAST-1 rule), so chip
   and card tick on the same 5 s collector and a shared fetch can only
   lag by which side refreshed last, never by a different statistic.
   Chips appear ONLY when the series exist — macmon absent means the keys
   never have samples and both chips stay hidden (silent absence). */
let pwrChipsAt = 0, pwrChipsFetching = false;
/* Pure aggregation (node-tested): points newest-last (store ORDER BY ts
   contract). DISPLAYED value = last non-null of the card's PRIMARY key —
   literally the card header's rule (drawMetricChart's pcol scan), no
   cross-series cleverness. statsOver only feeds the tooltip (60 s
   max/mean across the named series). Returns null when the primary key
   has no fresh sample (chip stays hidden, U24 silent-absence doctrine). */
function chipReadout(seriesMaps, primary, statsOver) {
    const out = { primary: null };
    const p = (seriesMaps[primary] || []);
    for (let i = p.length - 1; i >= 0; i--) {
        if (p[i] && p[i].v != null) { out.primary = p[i].v; break; }
    }
    const pool = [];
    for (const k of (statsOver && statsOver.length ? statsOver : [primary]))
        for (const q of (seriesMaps[k] || [])) if (q && q.v != null) pool.push(q.v);
    out.mean60 = pool.length ? pool.reduce((a, v) => a + v, 0) / pool.length : null;
    out.max60 = pool.length ? Math.max(...pool) : null;
    return out.primary == null ? null : out;
}
async function refreshPowerChips() {
    const now = Date.now();
    if (pwrChipsFetching || now - pwrChipsAt < 10_000) return;
    pwrChipsFetching = true; pwrChipsAt = now;
    try {
        const d = await CH_GLUE.fetchJson(
            `${API}/uplift/api/metrics/series?keys=` +
            encodeURIComponent('pwr.total_w,therm.cpu_temp_c,therm.gpu_temp_c') +
            '&window=5m');
        const map = (d && d.series_map) || {};
        const fresh = k => unpackCols(map[k], d && d.bucket_s).filter(p => p.v != null && now - p.ts * 1000 < 5 * 60_000 + 15_000);
        const freshMap = { 'pwr.total_w': fresh('pwr.total_w'),
                           'therm.cpu_temp_c': fresh('therm.cpu_temp_c'),
                           'therm.gpu_temp_c': fresh('therm.gpu_temp_c') };
        const cp = document.getElementById('chip-power');
        const tc = document.getElementById('chip-temp');
        const pw = chipReadout(freshMap, 'pwr.total_w', null);
        if (cp) {
            if (pw) {
                cp.textContent = pw.primary.toFixed(1) + ' W';
                cp.title = C.tf('uplift.chip.power_mean', 'Package power - 60 s mean') +
                           `: ${pw.mean60.toFixed(1)} W`;
                cp.hidden = false;
            } else cp.hidden = true;
        }
        const tm = chipReadout(freshMap, 'therm.cpu_temp_c',
                               ['therm.cpu_temp_c', 'therm.gpu_temp_c']);
        if (tc) {
            if (tm) {
                tc.textContent = Math.round(tm.primary) + ' °C';
                tc.title = C.tf('uplift.chip.temp_max', 'Max CPU/GPU temp - 60 s max') +
                           `: ${Math.round(tm.max60)} °C`;
                tc.classList.toggle('chip-hot', Math.round(tm.primary) >= 85);
                tc.hidden = false;
            } else { tc.hidden = true; tc.classList.remove('chip-hot'); }
        }
    } catch (_) { /* keep last render; absence stays silent */ }
    finally { pwrChipsFetching = false; }
}

/* HDR-TGS (user 2026-11-02): live token rate in the header, between the
   the temperature and the uptime chip. INPUT = prefill.tokens_s (prompt tokens
   the engine computed), OUTPUT = generation.tokens_s (tokens it decoded). Same
   two series the Throughput chart plots, so the chip and the line under it
   cannot disagree (the U20 chip-parity rule power/temp follow).
   Cadence: the 2 Hz live feed while its column is fresh, mean of its last k
   samples with k = the card's own smoothing control (layout.tpsSmooth); the
   stored 5 s series is the fallback lane (no EventSource, the live-display
   toggle off, a dropped stream) and is fetched ONLY while a live value is
   missing, so the normal path costs zero requests.
   Both samplers write a value every tick INCLUDING zeros, so an idle engine
   reads 0 rather than an empty chip; the chip stays hidden only while
   NEITHER lane has ever answered. Paint is throttled to ~1 Hz: each sample
   is a 500 ms window, and a header number that jitters per frame cannot be
   read while you look at it. */
const TGS_IN_KEY = 'prefill.tokens_s';
const TGS_OUT_KEY = 'generation.tokens_s';
const TGS_PAINT_MS = 900;
const TGS_STORED_MIN_MS = 10_000;      // refetch floor for the fallback lane
const TGS_STORED_MAX_AGE_S = 60;       // older than this = the tick stopped
let tgsPaintAt = 0;
let tgsStored = {}, tgsStoredAt = 0, tgsStoredFetching = false;

/* Mean of the last k samples of one column (newest-LAST, like every store
   series). Null when the column is empty or holds no finite number. */
function tgsLiveMean(col, k) {
    if (!col || !col.v || !col.v.length) return null;
    const tail = col.v.slice(-Math.max(1, k | 0));
    let sum = 0, n = 0;
    for (const v of tail) {
        if (typeof v === 'number' && isFinite(v)) { sum += v; n++; }
    }
    return n ? sum / n : null;
}

/* 'in 12.3k · out 42 tok/s'. '' = no chip at all (neither half has a
   value); a null half paints '—' so the other half still reads. */
function tgsChipText(inp, outp, inLabel, outLabel, unit, fmt) {
    if (inp === null && outp === null) return '';
    const f = v => (v === null ? '—' : fmt(v));
    return `${inLabel} ${f(inp)} · ${outLabel} ${f(outp)} ${unit}`;
}

async function tgsStoredFetch() {
    const now = Date.now();
    if (tgsStoredFetching || now - tgsStoredAt < TGS_STORED_MIN_MS) return;
    tgsStoredFetching = true;
    tgsStoredAt = now;
    try {
        const r = await CH_GLUE.fetchJson(`${API}/uplift/api/metrics/latest?keys=` +
            encodeURIComponent(`${TGS_IN_KEY},${TGS_OUT_KEY}`));
        const lat = (r && r.latest) || {};
        // Rebuild wholesale: a key whose tick stopped must drop out of the
        // chip on the next paint, not ride the previous value in as live.
        const next = {};
        for (const key of [TGS_IN_KEY, TGS_OUT_KEY]) {
            const p = lat[key];
            if (p && typeof p.v === 'number' && isFinite(p.v) &&
                now - (p.ts || 0) * 1000 < TGS_STORED_MAX_AGE_S * 1000) next[key] = p.v;
        }
        tgsStored = next;
    } catch (_) { /* keep the last lane; absence stays silent */ }
    finally { tgsStoredFetching = false; }
}

/* Current total token rates {inp, outp} (tok/s summed over every running
   request): the 2 Hz live feed's mean over the card smoothing window, else
   the stored 5 s lane. Shared by the header chip and the Generation tile
   so the two numbers cannot disagree. */
function liveTgs() {
    const kS = C.LAYOUT_SMOOTHES.includes(layout.tpsSmooth) ? layout.tpsSmooth : 1;
    let inp = LF.liveUsable(TGS_IN_KEY) ? tgsLiveMean(LF.liveCol(TGS_IN_KEY), kS) : null;
    let outp = LF.liveUsable(TGS_OUT_KEY) ? tgsLiveMean(LF.liveCol(TGS_OUT_KEY), kS) : null;
    if (inp === null || outp === null) {
        if (inp === null && TGS_IN_KEY in tgsStored) inp = tgsStored[TGS_IN_KEY];
        if (outp === null && TGS_OUT_KEY in tgsStored) outp = tgsStored[TGS_OUT_KEY];
        if (inp === null || outp === null) tgsStoredFetch();   // self-throttled
    }
    return { inp, outp };
}

function refreshTgsChips() {
    const chip = document.getElementById('chip-tgs');
    if (!chip) return;                 // no header chrome (embed frame)
    const now = Date.now();
    if (now - tgsPaintAt < TGS_PAINT_MS) return;
    tgsPaintAt = now;
    const { inp, outp } = liveTgs();
    const txt = tgsChipText(inp, outp,
        C.tf('uplift.label.total_in', 'in'),
        C.tf('uplift.label.total_out', 'out'),
        // the classic unit suffix: already translated in every catalog; a
        // minted uplift key for 'tok/s' would be the same word ten times
        C.tf('chat.stats.tokens_per_second_suffix', 'tok/s'),
        C.fmtCompact);
    chip.hidden = txt === '';
    if (txt !== '' && chip.textContent !== txt) chip.textContent = txt;
    // An idle engine reads quiet grey; header ink only while tokens move.
    chip.classList.toggle('chip-idle',
        inp !== null && outp !== null && inp <= 0 && outp <= 0);
}

function pushStatusSample(s) {
    refreshSysPct();   // fire-and-forget; lands in the next push
    // Chart buffers (window pruning happens at draw time). U30: column 3 =
    // cached tok/s from the metrics/latest poll (collector tick rate, ~10 s
    // fresh window; stale reads push null, never a stale number).
    // BE-prefill: column 2 = the collector's per-tick prefill.tokens_s
    // (same latest poll, same staleness rule) — was the session average
    // s.prefillTps, which no single prefill could move.
    // BE-decode: column 1 = the collector's per-tick generation.tokens_s
    // for the same reason — s.genTps is avg_generation_tps, a session
    // LIFETIME average (the tile keeps showing it, correct there).
    tpsData[0].push(s.time);
    tpsData[1].push(genLiveTps !== null && Date.now() - genLiveTs < 120_000 ? genLiveTps : null);
    tpsData[2].push(prefillLiveTps !== null && Date.now() - prefillLiveTs < 120_000 ? prefillLiveTps : null);
    tpsData[3].push(cachedTps !== null && Date.now() - cachedTpsTs < 120_000 ? cachedTps : null);
    tpsData[4].push(mtpLiveTps !== null && Date.now() - mtpLiveTs < 120_000 ? mtpLiveTps : null);
    tpsData[5].push(embedLiveTps !== null && Date.now() - embedLiveTs < 120_000 ? embedLiveTps : null);
    while (tpsData[0].length > MAX_POINTS) for (const col of tpsData) col.shift();
    // U40: ONE summed hot-cache point in GiB. Prefer upstream's process-wide
    // hot_cache_size_bytes (the exact global, same number classic shows);
    // fall back to summing the per-model rows when it's absent.
    const hotBytes = s.hotCacheBytes !== null
        ? s.hotCacheBytes
        : (s.cacheModels || []).reduce((a, m) => a + (m.hotBytes || 0), 0);
    hotLive.ts.push(s.time);
    hotLive.v.push(+(hotBytes * GIB).toFixed(3));
    while (hotLive.ts.length > MAX_POINTS) { hotLive.ts.shift(); hotLive.v.shift(); }
    // U38: omlx footprint GiB + the two absolute limit lines (collector
    // mem.* via metrics/latest). Limits absent -> null (flat line hidden).
    // MEM-TRUE-2: each column ages on its own sample stamp (sysGiB).
    memData[0].push(s.time);
    memData[1].push(sysGiB('mem.used_bytes'));
    memData[2].push(sysGiB('mem.custom_ceiling_bytes'));
    memData[3].push(sysGiB('mem.iogpu_limit_bytes'));
    while (memData[0].length > MAX_POINTS) for (const col of memData) col.shift();
    redrawCharts();
}

window.Uplift.charts = {
    line: line, yAxis: yAxis, seriesValue: seriesValue, bindCursorTip: bindCursorTip,
    axisFont: axisFont, chartColors: chartColors,
    tint: tint, seriesPalette: seriesPalette,
    tpsData: tpsData, memData: memData,
    pushStatusSample: pushStatusSample,
    createCharts: createCharts, redrawCharts: redrawCharts, resizeCharts: resizeCharts,
    rerenderChartsTheme: rerenderChartsTheme, createUsageChart: createUsageChart,
    loadChartHistory: loadChartHistory, markHistoryDirty: markHistoryDirty,
    historyAge: historyAge,   // STATS-SSE age hook (ms since last adopted load)
    relabelExplore: relabelExplore, windowLabel: windowLabel,
    setGlobalWindow: setGlobalWindow, setTpsSmooth: setTpsSmooth, renderCardTsRows: renderCardTsRows,
    createMetricCard: createMetricCard, ensureMetricPlot: ensureMetricPlot, drawAllMetricCharts: drawAllMetricCharts,
    legendUpdater: legendUpdater,   // SWEEP178: exposed for console testability
    fitAllMetricPlots: fitAllMetricPlots, clearMainChartHover: clearMainChartHover,
    refreshPowerChips: refreshPowerChips,
    refreshTgsChips: refreshTgsChips,   // HDR-TGS header token-rate chip
    liveTgs: liveTgs,                   // Generation tile reads the same rate
    refreshSysPct: refreshSysPct,   // POLL-BATCH-2: Status-entry catch-up
    /* U24 gated cards (macmon): the card DOM ALWAYS exists (boot creates it
       parked); this probe only FLIPS it visible once the series actually
       have values — the same data-driven flag the header chips use. Absence
       stays silent: parked card, no grid slot, no tray pill. Resolves once
       per session (gateSeen); a later macmon uninstall never hides live
       cards (they age out honestly). */
    gatedSeen: key => gateSeen.has(key),
    probeGatedCards: async function () {
        const defs = (C.EXPLORE_METRICS || []).filter(d => d.gated && !gateSeen.has(d.key));
        if (!defs.length) return;
        try {
            const r = await CH_GLUE.fetchJson(`${API}/uplift/api/metrics/latest?keys=` +
                encodeURIComponent(defs.map(d => d.key).join(',')));
            const lat = (r && r.latest) || {};
            for (const d of defs) {
                if (!(lat[d.key] && lat[d.key].v != null)) continue;
                gateSeen.add(d.key);
                const cid = C.metricBlockId(d.key);
                try {
                    CH_GLUE.revealGatedCard(cid);
                    // Don't wait for the next 5 s tick or the shared-window
                    // cache freshness: force-fill the just-revealed card now.
                    metricFetch(cid, true);
                } catch (err) {
                    /* one bad card must not kill the other gated defs */
                    console.warn('gated card reveal failed', d.key, err);
                }
            }
        } catch (_) { /* silent — absence stays silent */ }
    },
    get usageChart() { return usageChart; },
    // NAT-6 chip fix: node tests slice/verify the chip aggregation rule
    chipReadout: chipReadout,
    unpackCols: unpackCols,
    /* POPOUT-1: registration + the read/build surface the pop-out module
       needs (it must never reach into this IIFE's internals any other
       way; getters keep the values live across theme re-inits). */
    registerPopout(api) { popHooks.ref = api; },
    popGlue: {
        chartColors: () => chartColors(),
        legendUpdater: () => legendUpdater(),
        bindCursorTip: c => bindCursorTip(c),
        bindCursorUpdater: c => bindCursorUpdater(c),
        pinnedXRange: id => pinnedXRange(id),
        cardWindow: id => cardWindow(id),
        isZoomed: id => Boolean(cardZoom[id]),
        // POP-TS-1 (user 2026-10-10): the pop-out owns a timeframe row;
        // changing it goes through the SAME setter the card chips use, so
        // the shared window state never forks (card behind follows too).
        setCardWindow: (id, sec) => setCardWindow(id, sec),
        metricOpts: (id, def, col, opts) => metricOpts(id, def, col, opts),
        tpsBaseOpts: (col, pop, win) => tpsBaseOpts(col, pop, win),
        memBaseOpts: (col, pop, win) => memBaseOpts(col, pop, win),
        multInitData: def => multInitData(def),
        metricLabel: key => metricLabel(key),
        metricEntry: id => metricCharts.get(id),
        hasMetric: id => metricCharts.has(id),
        tpsWindowed: () => tpsWindowed(),
        memWindowed: () => memWindowed(),
    },
};
})();
