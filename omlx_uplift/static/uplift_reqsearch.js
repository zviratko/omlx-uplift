/* Uplift request-history SEARCH (PH2-1 stage 4 extraction from uplift.js,
   RL-3): server-side search over the request store, timespan chips clamped
   to retention, model filter from what the live feed saw. Loads AFTER
   uplift_state.js and BEFORE uplift.js; the live feed it overlays stays in
   uplift.js and is reached through window.Uplift._reqGlue (hoisted
   functions / stable lets — resolved at call time). Exports
   window.Uplift.reqSearch. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const S = window.Uplift.state;
const $ = D.$;
const API = S.API;
/* RL-3 request history search: server-side over the store, presets clamp
   to RL-0 log retention. Results reuse feed row styling; click opens the
   RL-2 inspector (stored variant). */
let searchOn = false, reqRetainDays = 2;
const REQ_WINDOWS = [['15m', 900], ['1h', 3600], ['2h', 7200],
                     ['6h', 21600], ['24h', 86400]];
/* FE-3: file-local shim like every other consumer (was inline pokes of
   window.Uplift._reqGlue at three sites). */
const RQ_GLUE = {
    get openInspector() { return window.Uplift._reqGlue.openInspector; },
    get renderReqFeed() { return window.Uplift._reqGlue.renderReqFeed; },
    get reqFeedRows() { return window.Uplift._reqGlue.reqFeedRows; },
};
let reqWin = null;                       // null = retention window default
/* PAG-1 (user 2026-12-23): the search list rendered every hit at once
   (limit 50) and overflowed the modal. Now pages of REQ_PAGE with a
   server-side offset; the pager lives under the search bar. */
const REQ_PAGE = 20;
let reqPage = 0;
/* U14 (user): the chip selection died with every page load. Browser layout
   prefs live in localStorage (project rule); remember the seconds, restore
   the chip at boot. Query TEXT is deliberately not persisted (stale queries
   read as bugs). */
const REQWIN_KEY = 'omlx-uplift-reqwin';
/* Item 7 (user 2026-10-10): the feed's DEFAULT history window is 2 h —
   the old fallback was the LAST chip (the full retention window), so every
   fresh open scanned the whole 2-day log. A remembered chip still wins
   (U14 rule); 2h only decides the first-time default. */
const REQ_DEFAULT_WIN = 7200;
function loadReqWinPref() {
    try {
        const v = +localStorage.getItem(REQWIN_KEY);
        return Number.isFinite(v) && v > 0 ? v : null;
    } catch (_) { return null; }   // denied storage
}
function saveReqWinPref(secs) {
    try { localStorage.setItem(REQWIN_KEY, String(secs)); } catch (_) {}
}

/* Buttons live in static index.html — bind handlers as soon as they exist
   (deferred scripts run before DOMContentLoaded fires in practice, but the
   listener covers every load order). */
function bindReqSearchControls() {
    const btn = $('req-search-btn'); if (!btn || btn.dataset.bound) return;
    btn.dataset.bound = '1';
    btn.onclick = runReqSearch;
    $('req-live-btn').onclick = backToLiveFeed;
    $('reqfeed-close').onclick = () => window.Uplift.feed.closeFeed();
    $('req-q').onkeydown = e => { if (e.key === 'Enter') runReqSearch(); };
    $('req-model').onchange = () => searchOn && runReqSearch();
}
function bootReqSearch() {
    bindReqSearchControls();
    // Item 5 (user 2026-10-10): data boot moved OUT of page load — the
    // popup opener (openFeed in uplift_feed.js) calls ensureBooted() on
    // first open. Here we only bind the static controls so a never-opened
    // feed costs the boot nothing (it used to fire the retention fetch +
    // models fetch + a full-window stored search on every page load).
}
let _searchBooted = false;
function ensureBooted() {
    if (_searchBooted) return;
    _searchBooted = true;
    // ISSUE-4: the bar is visible from page load but its model dropdown and
    // timespan chips only appeared after pressing SEARCH. Populate eagerly;
    // failures keep the defaults and runReqSearch retries via initReqSearch.
    // U14-follow-up (user: "feed empty until the timeframe is changed"):
    // initReqSearch ALWAYS marks a chip 'on' (remembered window, else the
    // default) but never ran a search, so the list stayed on the live ring
    // — empty after a restart / on a fresh page — while the bar looked
    // active. The user read that as a dead feed until they clicked a chip.
    // The chip selection and the list must agree: run the selected window
    // once at boot. LIVE button is the explicit way back to the ring.
    initReqSearch().then(() => runReqSearch()).catch(() => { _searchBooted = false; });
}
if (document.readyState === 'loading')
    document.addEventListener('DOMContentLoaded', bootReqSearch);
else bootReqSearch();

async function initReqSearch() {
    const chips = $('req-timechips');
    if (!chips || chips.dataset.done) return;
    chips.dataset.done = '1';
    try {
        const ret = await D.fetchJson(`${API}/uplift/api/retention`);
        reqRetainDays = Math.max(1, ret.log_days || 2);
    } catch (_) { /* default stays honest-ish at 2 d */ }
    const mk = (label, secs) => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'ts-chip'; b.textContent = label;
        b.dataset.secs = secs;
        b.onclick = () => {
            reqWin = secs;
            saveReqWinPref(secs);        // U14: survives refresh
            [...chips.children].forEach(x => x.classList.toggle('on', x === b));
            runReqSearch();
        };
        chips.append(b);
    };
    for (const [label, secs] of REQ_WINDOWS) if (secs <= reqRetainDays * 86400) mk(label, secs);
    mk(`${reqRetainDays}d`, reqRetainDays * 86400);
    // U14: honour the remembered window when it is still offered (a
    // retention change can shrink the choices away under the old pref).
    // Item 7 (user 2026-10-10): the FRESH default is 2 h — the old
    // last-child fallback picked the full retention window (2 d) so every
    // first open scanned the whole log.
    const want = loadReqWinPref();
    const kids = [...chips.children];
    const onChip = (want && kids.find(x => +x.dataset.secs === want))
                 || kids.find(x => +x.dataset.secs === REQ_DEFAULT_WIN)
                 || chips.lastChild;
    onChip.classList.add('on'); reqWin = +onChip.dataset.secs;
    $('req-search-btn').onclick = runReqSearch;
    $('req-live-btn').onclick = backToLiveFeed;
    $('req-q').onkeydown = e => { if (e.key === 'Enter') runReqSearch(); };
    $('req-model').onchange = () => searchOn && runReqSearch();
}

async function runReqSearch(page) {
    await initReqSearch();
    syncReqModelOptions();
    /* The SEARCH button and chips call this bare, so the click EVENT lands
       in `page` — only a real number pages, anything else restarts at 0. */
    if (typeof page !== 'number' || !Number.isFinite(page)) { reqPage = 0; page = 0; }
    const q = ($('req-q').value || '').trim();
    const model = $('req-model').value || '';
    const from = Date.now() / 1000 - (reqWin || reqRetainDays * 86400);
    searchOn = true;
    const note = $('req-search-note');
    let d;
    try {
        d = await D.fetchJson(`${API}/uplift/api/requests-search?` + new URLSearchParams(
            { q, model, frm: from, limit: REQ_PAGE, offset: page * REQ_PAGE }));
    } catch (err) {
        note.style.display = ''; note.style.flex = '0 0 100%';
        note.textContent = C.tf('uplift.req.load_failed', 'Load failed: {msg}', { msg: D.errText(err) });
        return;
    }
    reqPage = page;
    const list = $('reqfeed');
    // U14: renderReqFeed pins an inline max-height for live fit; search
    // results reuse the same element, and the stale pin CLIPPED every hit
    // after the first (user: "shows one request" under "42 match(es)").
    // Back-to-LIVE re-pins through renderReqFeed's own fit.
    list.style.maxHeight = '';
    list.innerHTML = '';
    const lb0 = $('req-live-btn'); if (lb0) lb0.style.display = '';
    const hits = d.results || [];
    const total = d.total !== undefined ? d.total : hits.length;
    const pages = Math.max(1, Math.ceil(total / REQ_PAGE));
    note.style.display = '';
    if (!hits.length) {
        // Scope label: `${secs/3600|0}h` floored sub-hour windows to "0h"
        // (QA 2026-09-30). Reuse the chip's own label — always honest.
        const chips = $('req-timechips');
        const chip = chips && [...chips.children].find(x => +x.dataset.secs === reqWin);
        const scopeLbl = chip ? chip.textContent : `${reqWin / 3600}h`;
        note.textContent = C.tf('uplift.req.no_matches', 'No matches in {scope}',
            { scope: `${scopeLbl} · ${model || C.tf('uplift.req.all_models', 'all models')}` });
        renderReqPager(null);
        return;
    }
    note.textContent = C.tf('uplift.req.hits', '{n} match(es) · {mode}', { n: total, mode: d.mode })
        + (q ? '' : ` · ${C.tf('uplift.req.retention_note', 'history capped at {days} d retention', { days: reqRetainDays })}`);
    for (const h of hits) {
        const row = document.createElement('div'); row.className = 'model-row';
        const badge = document.createElement('span');
        badge.className = `badge ${h.state.charAt(0).toUpperCase() + h.state.slice(1)}`;
        badge.textContent = h.state;
        const name = document.createElement('span');
        name.className = 'model-name'; name.textContent = h.model || h.id;
        name.title = `${h.model} · ${h.id}`;
        const meta = document.createElement('span');
        meta.className = 'model-meta';
        meta.textContent = (h.excerpt || '').slice(0, 160);
        const insp = document.createElement('button');
        insp.type = 'button'; insp.className = 'se-btn act';
        insp.textContent = C.t('uplift.req.inspect');
        insp.onclick = () => RQ_GLUE.openInspector(h.id);
        row.append(badge, name, meta, insp);
        row.onclick = e => { if (e.target !== insp) RQ_GLUE.openInspector(h.id); };
        row.style.cursor = 'pointer';
        list.append(row);
    }
    renderReqPager(pages > 1 ? { page, pages } : null);
}

/* PAG-1: pager under the search bar. Hidden when there is a single page. */
function renderReqPager(state) {
    const bar = $('req-pager'); if (!bar) return;
    bar.innerHTML = '';
    if (!state) { bar.style.display = 'none'; return; }
    bar.style.display = '';
    const prev = document.createElement('button');
    prev.type = 'button'; prev.className = 'se-btn act';
    prev.textContent = C.t('uplift.req.prev');
    prev.disabled = state.page <= 0;
    prev.onclick = () => runReqSearch(state.page - 1);
    const next = document.createElement('button');
    next.type = 'button'; next.className = 'se-btn act';
    next.textContent = C.t('uplift.req.next');
    next.disabled = state.page >= state.pages - 1;
    next.onclick = () => runReqSearch(state.page + 1);
    const lbl = document.createElement('span');
    lbl.className = 'se-hint';
    lbl.textContent = C.tf('uplift.req.page', 'page {page} of {pages}',
        { page: state.page + 1, pages: state.pages });
    bar.append(prev, lbl, next);
}

function backToLiveFeed() {
    if (!searchOn) return;
    searchOn = false;
    const note = $('req-search-note'); if (note) note.style.display = 'none';
    const lb = $('req-live-btn'); if (lb) lb.style.display = 'none';
    RQ_GLUE.renderReqFeed();
}

/* Model filter options come from STORED history (issue 4): a fresh page
   had an empty dropdown because the old source was this tab's live feed.
   Server says which models have rows inside the retention window; the live
   feed's models merge in as a union so a model seen live-but-unsaved is
   still offered. Falls back to the live set if the endpoint fails. */
let _modelsFetchedAt = 0, _storedModels = [];
async function syncReqModelOptions() {
    const sel = $('req-model'); if (!sel) return;
    const live = [...new Set([...RQ_GLUE.reqFeedRows.values()]
        .map(r => r.model).filter(Boolean))];
    if (Date.now() - _modelsFetchedAt > 60000) {
        try {
            const d = await D.fetchJson(
                `${API}/uplift/api/requests-models?frm=${Date.now() / 1000 - reqRetainDays * 86400}`);
            _storedModels = (d.models || []);
            _modelsFetchedAt = Date.now();
        } catch (_) { /* keep last known + live union */ }
    }
    const models = [...new Set([..._storedModels, ...live])].sort();
    const cur = sel.value;
    sel.innerHTML = '';
    const all = document.createElement('option');
    all.value = ''; all.textContent = C.t('uplift.req.all_models');
    sel.append(all);
    for (const m of models) {
        const o = document.createElement('option'); o.value = m; o.textContent = m;
        sel.append(o);
    }
    sel.value = models.includes(cur) ? cur : '';
}

window.Uplift.reqSearch = {
    run: runReqSearch,
    ensureBooted,
    get searchOn() { return searchOn; },
};
})();
