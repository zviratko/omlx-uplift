/* Uplift UI controller. Reads via the mock gateway (default :11437), which
   proxies real oMLX and intercepts writes into a shadow layer. ?api= overrides. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const { $, fetchJson, postJson, toast, cell, emptyMsg } = D;  // FE-1: single domkit impl

/* PH2-1 stage 1: shared state (API base, prefs, layout, tracker, PT_*)
   moved to uplift_state.js -> window.Uplift.state. index.html loads the
   state file BEFORE this one, which preserves the PAT-4 property: boot can
   reach pollPatches() via applyTab() (#settings/patches deep link) and the
   state is already initialized — no temporal dead zone. The PT_* mutation
   sites below go through S so every file shares one storage cell. */
const S = window.Uplift.state;
const qp = S.qp;
const NATIVE = S.NATIVE;
const API_DEFAULT = S.API_DEFAULT;
const API = S.API;
const prefs = S.prefs;
const layout = S.layout;
const tracker = S.tracker;
/* PH2-1 stage 2: charts/timespans/metric cards extracted to
   uplift_charts.js (loaded before this file). CH is that module's export;
   the glue lets it late-bind hoisted helpers that stay here. */
const CH = window.Uplift.charts;
window.Uplift._chartGlue = {
    get refitUpliftBlocks() { return refitUpliftBlocks; },
    get _blockEl() { return _blockEl; },
    get _neededUnits() { return _neededUnits; },
    get _padObserver() { return _padObserver; },
    get removeCard() { return removeCard; },
    get applyI18n() { return applyI18n; },
    get upLayout() { return upLayout; },
    /* U24 gated metric cards (macmon power/temperature): the card DOM ships
       at boot — parked when its data has not been seen yet. This reveal is
       the probe's flip switch: place the card in the slot its layout (saved
       or default) already gives it; park it back if the board has no slot
       (custom layout that never carried it) or edit mode is open (never
       mutate a board the user is dragging). */
    revealGatedCard(id) {
        const el = _blockEl(id);
        if (!el || !el.classList.contains('card-parked')) return;
        // Grid not built yet (status tab unmeasured): un-park and let the
        // imminent applyUpliftLayout place it; the tray rule below keeps it
        // pill-less in the meantime.
        if (!dashGrid) { el.classList.remove('card-parked'); return; }
        // Mid-edit: place NOW (edit mode simply shows the new card next to
        // whatever the user is dragging; Save/drop geometry wins).
        const saved = (upLayout && upLayout.blocks || []).find(b => b.id === id);
        if (saved && !dashPlacedIds.includes(id)) {
            _placeCard(id, saved, saved.h);   // un-parks + registers placement
            renderTray();
            if (!dashEditing) refitUpliftBlocks();
            return;
        }
        // No slot on this board (custom layout that never carried it): stay
        // parked (an unplaced card inside the grid container would render as
        // a stray block). renderTray now shows its pill — gatedSeen is set —
        // and dropping the pill places it (the apply path un-parks revealed
        // cards, e.g. after Reset).
        renderTray();
    },
};

/* PH2-1 stage 3: usage + logs tabs live in uplift_usage.js. The glue lets
   that module late-bind hoisted helpers that stay here (stats is a mutable
   let cell -> getter, the rest are function declarations). */
/* PH2-1 stage 4: request-history search lives in uplift_reqsearch.js; it
   reads the feed through this late-bind glue (FE-1: fetchJson now comes
   from domkit in that module; openInspector/renderReqFeed are live
   lookups, reqFeedRows is a mutable let -> getter). */
/* PH2-1 stage 5: model manager lives in uplift_modelmgr.js. Helpers that
   must stay in uplift.js (shared with the settings pages) late-bind through
   this glue; stats is a mutable let -> getter, SECRET_KEYS/cell/emptyMsg are
   stable, putModelSettings/postModelAction are hoisted above trackWrite. */
window.Uplift._modelGlue = {
    get stats() { return stats; },
    get SECRET_KEYS() { return window.UpliftGSpec.SECRET_KEYS; },
    get gsDisplay() { return window.UpliftGSpec.gsDisplay; },
    get putModelSettings() { return putModelSettings; },
    get modelSettingsFields() { return modelSettingsFields; },
    get postModelAction() { return postModelAction; },
};


/* PH2-1 stage 6: global-settings form lives in uplift_gsys.js. Helpers that
   must stay in uplift.js (boot sequence + gateway chip own them) late-bind
   through this glue; GW_LIVE is a mutable let -> getter. */
window.Uplift._gsysGlue = {
    syncClusterGate,
    get loadLocale() { return loadLocale; },
    get currentTab() { return currentTab; },
    get GW_LIVE() { return GW_LIVE; },
};


async function openInspector(id) {
    try {
        if (!window.Uplift.inspector) await D.loadScript('./uplift_inspector.js');
        return await window.Uplift.inspector.open(id);
    } catch (err) { D.toast(D.errText(err), 'error'); }
}
window.Uplift._reqGlue = {
    openInspector,
    get renderReqFeed() { return window.Uplift.feed.renderReqFeed; },
    get reqFeedRows() { return S.reqFeedRows; },
};

/* PH2-1 stage 7: event feed + request lifecycle feed live in
   uplift_feed.js; FE-1: fetchJson/toast come from domkit there — this
   glue exposes motion preferences and updates existing Activity rows. */
window.Uplift._feedGlue = {
    get motionOff() { return motionOff; },
    // A client can arrive or leave between change-driven stats frames.
    refreshClient(id) {
        const slot = S.ifSlots.get(id);
        if (!slot) return;
        const terminal = ifTerminal(id);
        if (terminal && !slot.terminal) {
            ifLand(slot, terminal, Date.now());
            ifUpdateCount();
        }
        ifPaint(slot);
    },
};
const FE = window.Uplift.feed;

/* PH2-1 stage 8: PAT-4 patches UI lives in uplift_patches.js (+ uplift_devpanel.js),
   loaded on demand via D.loadScript when #settings/patches opens (FE-8).
   FE-1: toast/fetchJson from domkit there; this glue keeps the live-hash
   readers currentTab/currentSub. */
window.Uplift._patchesGlue = {
    get currentTab() { return currentTab; },
    get currentSub() { return currentSub; },
};
let _patchesInited = false;
function runPatches() {
    const go = () => {
        const PT = window.Uplift.patches;
        if (!_patchesInited) { _patchesInited = true; PT.initPatchesPage(); }
        PT.pollPatches();
        if (PT.pollDev) PT.pollDev();
    };
    if (window.Uplift.patches && window.Uplift.devpanel) go();
    else Promise.all([
        window.Uplift.patches ? Promise.resolve() : D.loadScript('./uplift_patches.js'),
        window.Uplift.devpanel ? Promise.resolve() : D.loadScript('./uplift_devpanel.js'),
    ]).then(go);
}

/* PH2-1 stage 9a/9b: downloader + quantizer/uploader pages live in
   uplift_downloader.js and uplift_modelsops.js, loaded on demand (FE-8). */
window.Uplift._modelsopsGlue = {
    get GW_LIVE() { return GW_LIVE; },
};
function runDownloader() {
    if (window.Uplift.downloader) window.Uplift.downloader.initDownloader();
    else D.loadScript('./uplift_downloader.js').then(() => window.Uplift.downloader.initDownloader());
}
function runModelsOps(fnName) {
    const go = () => window.Uplift.modelsops[fnName]();
    if (window.Uplift.downloader && window.Uplift.modelsops) go();
    else Promise.all([
        window.Uplift.downloader ? Promise.resolve() : D.loadScript('./uplift_downloader.js'),
        window.Uplift.modelsops ? Promise.resolve() : D.loadScript('./uplift_modelsops.js'),
    ]).then(go);
}

/* PH2-1 stage 9c: helper page + prune dialog live in uplift_helper.js. */
window.Uplift._helperGlue = {
    get GW_LIVE() { return GW_LIVE; },
};

window.Uplift._usageGlue = {
    get setCounter() { return setCounter; },
    get fillSelect() { return fillSelect; },
    get currentTab() { return currentTab; },
    get renderRequestStats() { return renderRequestStats; },
    get stats() { return stats; },
};

/* UP-27: sign-out from the shell (classic navbar.logout -> POST
   /admin/api/logout, dashboard.js:4854). Routed back to /uplift/ so the
   uplift login wall (routers/pages.py) re-arms immediately. The classic
   destination /admin is only correct for the classic dashboard. */
(function () {
    document.addEventListener('click', function (e) {
        const a = e.target && e.target.closest ? e.target.closest('#nav-logout') : null;
        if (!a) return;
        e.preventDefault();
        fetchJson(`${API}/admin/api/logout`, { method: 'POST' })
            .catch(() => {})                      // a dead session logs out too
            .finally(() => { window.location.href = '/uplift/'; });
    });
})();

/* UP-26 (1+4): API Endpoints card — classic loadServerInfo
   (dashboard.js:3686) + the per-alias OpenAI/Claude URL rows with copy,
   and the Engine Versions inventory over stats.engines (classic
   _engine_versions.html, Jinja-rendered there — same data, client-side
   here). Labels reuse classic catalog keys; URLs are built exactly like
   classic: <scheme>://<displayHost>:<port>[/v1] — since #5835 the scheme
   and the TLS port come from stats (stats.port switches to the HTTPS port
   when the TLS listener is on; server-info stays the plain HTTP port). */
(function () {
    let info = null, alias = '', conn = null;
    const dispHost = () => alias && info && (info.aliases || []).includes(alias)
        ? alias : ((info && (info.aliases || [])[0]) || (info && info.host) || '127.0.0.1');
    function paint() {
        if (!info) return;
        const base = ((conn && conn.scheme) || 'http') + '://'
            + dispHost() + ':' + ((conn && conn.port) || info.port || '');
        const open = $('api-openai'), cl = $('api-claude');
        if (open) open.textContent = base + '/v1';
        if (cl) cl.textContent = base;
        const sel = $('api-alias'), lab = sel && sel.previousElementSibling;
        const list = info.aliases || [];
        if (sel) {
            sel.replaceChildren();
            for (const a of list) {
                const o = document.createElement('option');
                o.value = o.textContent = a; sel.append(o);
            }
            sel.hidden = list.length < 2;
            if (lab) lab.hidden = sel.hidden;
        }
    }
    fetchJson(`${API}/admin/api/server-info`).then(d => {
        info = d || {}; alias = '';
        const sel = $('api-alias');
        if (sel && !sel.__wired) {
            sel.__wired = true;
            sel.onchange = () => { alias = sel.value; paint(); };
        }
        paint();
    }).catch(() => {});
    const cp = (id, codeId) => { const b = $(id); if (!b) return;
        b.onclick = () => {
            const txt = ($(codeId) || {}).textContent || '';
            if (navigator.clipboard && navigator.clipboard.writeText)
                navigator.clipboard.writeText(txt).catch(() => {});
            b.textContent = '\u2713'; setTimeout(() => { b.textContent = '\u29C9'; }, 1200);
        }; };
    cp('api-copy-openai', 'api-openai'); cp('api-copy-claude', 'api-claude');
    fetchJson(`${API}/admin/api/stats`).then(d => {
        // #5835: stats carries scheme + the TLS-aware port; re-paint the
        // endpoint rows with them (older servers send neither → 'http' +
        // server-info port, the pre-TLS shape).
        if (d) { conn = { scheme: d.scheme, port: d.port }; paint(); }
        const host = $('api-engines'); if (!host) return;
        const eng = (d && d.engines) || {};
        const keys = Object.keys(eng);
        if (!keys.length) { D.emptyMsg(host, C.tf('uplift.status.no_engines', 'No models loaded')); return; }
        host.replaceChildren();
        for (const k of keys) {
            const e = eng[k] || {};
            const row = document.createElement('div');
            // 'settings' anatomy (name | diff slot | control) is what the
            // endpoint rows above use; a bare .urow in a full-width card
            // stretched each engine into a three-line band (STATUS-SPLIT QA
            // 2026-10-25, caught when this list moved onto the About page).
            row.className = 'urow settings';
            const nm = D.cell(e.name || k);
            const val = document.createElement('span');
            if (e.commit && e.url) {
                const a = document.createElement('a');
                a.href = e.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
                a.textContent = String(e.commit).slice(0, 7);
                val.append(a);
            } else {
                const c = document.createElement('code');
                c.textContent = e.version || C.tf('status.engines.unknown_version', 'unknown');
                val.append(c);
            }
            row.append(nm, D.cell(''), val);
            host.append(row);
        }
    }).catch(() => {});
})();

/* ---------------- i18n bootstrap (classic pattern) ---------------------
   GET /uplift/api/locale -> {lang, strings}: classic's catalog merged
   with uplift's overlay (package locales/*.json). Until the fetch lands
   everything renders via key-fallback (English literals stay in place as
   data-en fallbacks, see applyI18n). window.t alias = classic parity for
   anything copied over from dashboard.js. */
window.t = (key, vars) => C.t(key, vars);
function applyI18n(root) {
    (root || document).querySelectorAll('[data-i18n]').forEach(el => {
        const key = el.dataset.i18n;
        if (el.dataset.en === undefined) el.dataset.en = el.textContent;
        const s = C.t(key);
        el.textContent = s === key ? el.dataset.en : s;
    });
    (root || document).querySelectorAll('[data-i18n-title]').forEach(el => {
        const key = el.dataset.i18nTitle;
        if (el.dataset.enTitle === undefined) el.dataset.enTitle = el.getAttribute('title') || '';
        const s = C.t(key);
        el.setAttribute('title', s === key ? el.dataset.enTitle : s);
    });
    (root || document).querySelectorAll('[data-i18n-ph]').forEach(el => {
        const key = el.dataset.i18nPh;
        if (el.dataset.enPh === undefined) el.dataset.enPh = el.getAttribute('placeholder') || '';
        const s = C.t(key);
        el.setAttribute('placeholder', s === key ? el.dataset.enPh : s);
    });
    (root || document).querySelectorAll('[data-i18n-aria]').forEach(el => {
        const key = el.dataset.i18nAria;
        if (el.dataset.enAria === undefined) el.dataset.enAria = el.getAttribute('aria-label') || '';
        const s = C.t(key);
        el.setAttribute('aria-label', s === key ? el.dataset.enAria : s);
    });
}
const LOCALE_CACHE_KEY = 'omlx-uplift-locale-v1';
async function loadLocale(lang) {
    const applyCatalog = (lg, strs) => {
        C.setLocale(lg, strs);
        if (window.Uplift.gsys) window.Uplift.gsys.gsLocalize();
        applyI18n(document);
        // UP-5: JS-built labels the static applyI18n pass cannot reach.
        if (window.Uplift.usage) {
            window.Uplift.usage.relabelUsageRange();
            window.Uplift.usage.renderUsageSub();
        }
        if (typeof renderSkinsMenu === 'function' && SKIN_BASES.size) renderSkinsMenu();
        CH.relabelExplore();   // JS-built labels (chips, cell titles) too
        updateModeLabels(); // UPLOADER-1: mode badges are JS-built, same re-label need
        renderPerfChip();   // PERF-1: chip label + item tooltips are JS-built
        document.documentElement.lang = lg;
    };
    const vstamp = document.documentElement.dataset.vstamp || '';
    let cached = null;
    try { cached = JSON.parse(localStorage.getItem(LOCALE_CACHE_KEY)); } catch (_) {}
    if (cached && cached.lang && cached.strings && (!lang || cached.lang === lang)) {
        // I18N-CACHE-1 (user 2026-10-21): apply cached dictionary synchronously
        // before awaiting the server so labels resolve in 0 ms even when the
        // Python event loop is saturated under heavy inference load.
        applyCatalog(cached.lang, cached.strings);
        if (vstamp && cached.v === vstamp && lang && cached.lang === lang) return;
    }
    try {
        const url = API + '/uplift/api/locale' + (lang ? '?lang=' + encodeURIComponent(lang) : '');
        const j = await fetchJson(url);   // FE-2: same-origin cookies are fetch's default anyway
        try {
            localStorage.setItem(LOCALE_CACHE_KEY, JSON.stringify({
                v: vstamp, lang: j.lang, strings: j.strings,
            }));
        } catch (_) {}
        if (!cached || cached.lang !== j.lang || cached.v !== vstamp || (lang && cached.lang !== lang)) {
            applyCatalog(j.lang, j.strings);
        }
    } catch (e) {
        /* key-fallback keeps the UI fully English; not worth a toast */
        console.warn('uplift locale load failed:', e);
    }
}

let stats = null, prevStats = null, failCount = 0, timer = null;
let appliedTab = null;   // STATS-SSE: applyTab reschedules the stats chain on CHANGE only
const PERCENTILES = { p50: 50, p90: 90, p95: 95, p99: 99 };
if (!(layout.percentile in PERCENTILES)) layout.percentile = 'p95';

/* ---------------- session expiry (U61) -----------------------------------
   One-shot redirect to the login page when any kit fetch reports 401.
   Guarded at module scope so repeated 401s from parallel polls cannot
   loop the browser; ?next= restores the full URL including ?native=all
   and the #bench/... route the U60 work just made meaningful. */
let _sessionRedirected = false;
D.setUnauthorizedHandler(() => {
    if (_sessionRedirected) return;
    // doctrine: deferred SAVE is real state — a settings/models tab can
    // hold unsaved edits; a surprise redirect there would destroy them.
    // Native bench + chat hold nothing unsaved (a run lives server-side)
    // and are 100% API-fed, so redirect is the honest recovery ONLY there.
    if (currentTab() !== 'bench' && currentTab() !== 'chat') return;
    _sessionRedirected = true;
    D.toast(C.tf('uplift.auth.expired', 'Session expired - signing you back in…'), 2600);
    const back = encodeURIComponent(
        location.pathname + location.search + (location.hash || ''));
    setTimeout(() => { location.href = '/uplift/login?next=' + back; }, 900);
});

/* ---------------- tabs (hash routing, like the classic dashboard) --------- */
const TABS = ['status', 'cluster', 'models', 'usage', 'logs', 'bench', 'chat', 'settings'];
const SUBS = {
    // STATUS-SPLIT (user 2026-10-25): Status owns three views. The two board
    // views ('status' = compact, 'extended' = the full board) share one set of
    // cards and differ only in which board geometry is applied; 'about' is a
    // page card, not a board.
    status: ['status', 'extended', 'about'],
    models: ['manager', 'helper', 'voices', 'downloader', 'uploader', 'quantizer'],
    bench: ['throughput', 'accuracy', 'context'],
    settings: ['global', 'patches'],
    chat: ['chat'],
    cluster: ['cluster'],
};
/* U60: the native shell owns seven bench panels (ANE/embed/rerank/decision
   have no classic embed sub). When native bench is on, those subs become
   first-class URL routes; when off they stay outside the whitelist so a
   stale #bench/ane deep link falls back to throughput exactly as before. */
if ((document.documentElement.dataset.nativeSurfaces || 'off') === 'bench'
    || (document.documentElement.dataset.nativeSurfaces || 'off') === 'all') {
    SUBS.bench = ['throughput', 'accuracy', 'context', 'ane', 'embed', 'rerank', 'decision'];
}
function currentTab() {
    const t = (location.hash || '').replace('#', '').split('/')[0];
    return TABS.includes(t) ? t : 'status';
}
const UPL_BOARD_VIEWS = (window.UpliftLayout && window.UpliftLayout.BOARD_VIEWS) || ['status', 'extended'];
function currentSub(tab) {
    const parts = (location.hash || '').replace('#', '').split('/');
    const list = SUBS[tab] || [];
    // STATUS-SPLIT: a bare #status (bookmark, keyboard shortcut, first visit)
    // lands on the LAST BOARD VIEW the user showed (user decision 2026-10-25).
    // An explicit leg always wins, and About is never remembered as a landing
    // target — it is a destination, not a home.
    if (tab === 'status' && !list.includes(parts[1])) {
        const rem = layout.lastStatusView;
        return UPL_BOARD_VIEWS.includes(rem) ? rem : 'status';
    }
    return list.includes(parts[1]) ? parts[1] : list[0];
}
/* The board geometry to apply for the current Status sub: 'about' keeps the
   board the user came from, so leaving to About and back restores it. */
function statusBoardView(sub) {
    const s = sub === undefined ? currentSub('status') : sub;
    if (UPL_BOARD_VIEWS.includes(s)) return s;
    const rem = layout.lastStatusView;
    return UPL_BOARD_VIEWS.includes(rem) ? rem : 'extended';
}
function rememberStatusView(sub) {
    if (!UPL_BOARD_VIEWS.includes(sub)) return false;
    if (layout.lastStatusView === sub) return false;
    layout.lastStatusView = sub;
    C.saveLayout(localStorage, layout);
    return true;
}
/* True ONLY while a Status BOARD view is actually on screen. About lives under
   the same tab with #grid display:none, so every layout/refit pass must ask
   this and never `currentTab() === 'status'`: measuring a hidden board reads
   zero rects, _neededUnits floors every band and _rowAlign WRITES the
   collapsed heights into upLayout (live defect 2026-10-25: h39 -> h31 -> h4
   while About was showing, cards then jumping back on return). */
function boardVisible() {
    return currentTab() === 'status' && currentSub('status') !== 'about';
}
function normalizeSettingsHash() {
    const slug = window.UpliftGSpec.parseGsDeepLink(location.hash);
    if (slug && /^#settings-/i.test(location.hash)) {
        // classic anchor shape -> uplift route, without firing hashchange
        try {
            history.replaceState(null, '', location.pathname + location.search +
                '#settings/' + slug);
        } catch (_) {}
    }
    return slug;
}
// Classic shows the Cluster tab only while distributed_inference_active;
// same gate here, refreshed from any global-settings GET (and at boot).
function syncClusterGate(gs) {
    const active = !!(gs && gs.server && gs.server.distributed_inference_active);
    const nav = $('nav-cluster');
    if (nav) nav.hidden = !active;
    if (!active && currentTab() === 'cluster') location.hash = '#status';
}
async function gateClusterFromServer() {
    try { syncClusterGate(await fetchJson(`${API}/admin/api/global-settings`)); }
    catch (_) { /* dormant by default; the settings poll retries */ }
}

// Paint the route synchronously. A slow first download may finish after
// navigation (including away and back); only the latest entry may render.
let routeEpoch = 0, usageReady = false;
async function runSecondary(tab, sub) {
    const epoch = ++routeEpoch;
    const here = () => epoch === routeEpoch && currentTab() === tab && currentSub(tab) === sub;
    const U = window.Uplift;
    if (tab === 'status' && sub === 'about') {
        if (!U.about) await D.loadScript('./uplift_about.js');
        if (here()) U.about.render();
    }
    if (tab === 'usage' || tab === 'logs') {
        if (!U.usage) await D.loadScript('./uplift_usage.js');
        if (!here()) return;
        if (!usageReady) { U.usage.initUsageRange(); usageReady = true; }
        if (tab === 'usage') U.usage.pollUsage();
        else { U.usage.pollLogs(); U.usage.refreshLogsNotice(); }
    }
    if (tab !== 'models' && tab !== 'settings') return;
    // Both editors consume these. domkit shares pending requests and
    // evicts failed loads, so leaving and re-entering retries safely.
    const shared = [D.loadScript('./uplift_dirty.js'), D.loadScript('./uplift_widgets.js')];
    if (tab === 'settings') {
        await Promise.all(shared);
        if (!here()) return;
        if (!U.gsys) await D.loadScript('./uplift_gsys.js');
        if (!here()) return;
        U.gsys.gsLocalize();
        U.gsys.pollGlobalSettings(); U.gsys.pollEnvTunables();
        if (sub === 'patches') runPatches();
        return;
    }
    // Table captures chips/templates and the facade binds template inputs.
    await Promise.all([...shared, D.loadScript('./modelspec.js'),
        D.loadScript('./uplift_mmchips.js'), D.loadScript('./uplift_mmtemplates.js')]);
    if (!here()) return;
    await Promise.all([D.loadScript('./uplift_mmtable.js'), D.loadScript('./uplift_modelmgr.js')]);
    if (!here()) return;
    const MM = U.modelmgr;
    MM.render(true);   // POLL-BATCH: entry = full fresh side-loads
    if (sub === 'manager') MM.renderTemplates();
    if (sub === 'downloader') runDownloader();
    if (sub === 'quantizer') runModelsOps('renderQuantizer');
    if (sub === 'uploader') runModelsOps('renderUploader');
    if (sub === 'helper') {
        if (!U.helper) await D.loadScript('./uplift_helper.js');
        if (here()) U.helper.renderHelperModels();
    }
    if (sub === 'voices') {
        await Promise.all([
            U.speechio ? Promise.resolve() : D.loadScript('./uplift_speechio.js'),
            U.voices ? Promise.resolve() : D.loadScript('./uplift_voices.js'),
        ]);
        if (here()) U.voices.renderVoices();
    }
}
function applyTab() {
    normalizeSettingsHash();
    // classic parity: Cluster exists only while distributed inference is
    // active; deep-links/shortcuts to a dormant Cluster fall back to
    // Status and rewrite the stale hash before anything reads it.
    let tab = currentTab();
    if (tab === 'cluster' && $('nav-cluster').hidden) {
        history.replaceState(null, '', location.pathname + location.search + '#status');
        tab = 'status';
    }
    const sub = currentSub(tab);
    // STATUS-SPLIT: a bare #status resolves to the remembered view above; make
    // the URL say so (replaceState — location.hash would re-fire hashchange and
    // run applyTab twice, the documented trap). The menu can then highlight the
    // live row and a copied link lands the same view anywhere.
    if (tab === 'status' && (location.hash || '').replace('#', '').split('/').length < 2)
        history.replaceState(null, '', location.pathname + location.search + '#status/' + sub);
    document.documentElement.dataset.tab = tab;
    document.documentElement.dataset.sub = sub;
    for (const a of $('tabs').querySelectorAll('[data-tab]')) {
        const hit = a.dataset.tab === tab;
        a.classList.toggle('active', hit);
    }
    // dropdown button labels get rebuilt (the toggle above may wipe them)
    for (const dd of [['dd-status-btn', 'uplift.tab.status', 'Status'],
                      ['dd-models-btn', 'uplift.tab.models', 'Models'],
                      ['dd-bench-btn', 'uplift.tab.bench', 'Benchmarks'],
                      ['dd-settings-btn', 'uplift.tab.settings', 'Server Settings']]) {
        const btn = $(dd[0]);
        if (!btn) continue;
        let lbl = t(dd[1]);
        if (lbl === dd[1]) lbl = dd[2];   // pre-catalog fallback
        btn.replaceChildren();   // clear (no innerHTML; labels are textContent-only)
        const span = document.createElement('span');
        span.dataset.i18n = dd[1]; span.textContent = lbl;
        const caret = document.createElement('span');
        caret.className = 'dd-caret'; caret.textContent = '▾';
        caret.dataset.icon = 'caret';   // skin icon hook (rebuilt spans need it too)
        btn.append(span, ' ', caret);
    }
    for (const card of pageCards) {
        // NAT-6: a native shell can only paint when its surface is flagged
        // on server-side AND the viewer is not in classic-embed mode for
        // this tab; the embed twin hides in exactly the opposite case.
        const nat = card.dataset.native;
        const natOn = surfaceMode(tab, sub) === 'native';
        const show = !card.classList.contains('native-page') || (nat && natOn);
        const isClassicTwin = card.classList.contains('embed-card') &&
            SURFACE_EMBED_IDS.has(card.dataset.id) && natOn;
        const visible = show && !isClassicTwin &&
            (card.dataset.tab || 'status') === tab &&
            (!card.dataset.sub || card.dataset.sub === sub);
        card.style.display = visible ? '' : 'none';
    }
    // Status = the GridStack board; page cards live in #pages (outside it).
    // STATUS-SPLIT: About is a page card under the same tab, so the board (and
    // its Customize affordance) belongs to the two board views only.
    const onBoard = boardVisible();   // 'about' shares the tab; the board is hidden there
    $('grid').style.display = onBoard ? '' : 'none';
    $('btn-customize').hidden = !onBoard || dashEditing;
    if (!onBoard && dashEditing) cancelDashEdit();
    if (onBoard) {
        rememberStatusView(sub);
        applyStatusBoard(sub);
    }
    // navigation (deep link, keyboard, submenu item) closes any open menu
    for (const [, m] of DD_PAIRS) $(m).hidden = true;
    requestAnimationFrame(CH.resizeCharts);   // charts may have become visible
    // STATS-SSE: a tab change retunes the stats chain — immediate catch-up
    // poll (free no-op while the stream is fresh or a poll is in flight) and
    // a schedule at the NEW tab's rate. Boot's first pass runs this before
    // restartPolling(), which re-polls (statsBusy dedupes) and re-schedules.
    if (tab !== appliedTab) {
        appliedTab = tab;
        clearTimeout(timer);
        pollStats();
        scheduleStats();
    }
    if (onBoard) {
        requestAnimationFrame(ensureUpliftGrid);
        // STATS-SSE: the 60 s chart-history interval now runs on Status
        // only — on re-entry, refresh history once it is older than that.
        if (CH.historyAge() > 60_000) CH.loadChartHistory();
        // POLL-BATCH-2: the off-Status gates (sysPct, request-stats) skip
        // fetches while another page shows; entry is the catch-up moment —
        // 'each menu loads its page on click', exactly one round.
        reqStatsPoll();
        if (CH.refreshSysPct) CH.refreshSysPct();
        CH.probeGatedCards();
    }
    runSecondary(tab, sub).catch(err => D.toast(D.errText(err), 'error'));
    if (tab === 'bench' || tab === 'chat' || tab === 'cluster') showEmbedPage(tab, sub);
    // NAT-6: keep the URL's classic leg + the embed-card badges honest for
    // the effective mode (the bench/chat native shell was already mounted
    // or hidden by showEmbedPage above).
    syncClassicHash(tab, sub);
    syncEmbedSwitches();
}
addEventListener('hashchange', applyTab);

/* ---- embedded classic pages (Bench sub-tabs, Chat) ----------------------
   Same-origin iframes REUSE the original dashboard components verbatim —
   the user's explicit decision against duplicating or reimplementing the
   ~9k lines of Alpine bench/chat UI. The classic dashboard reads its tab
   from the URL (?tab=bench&benchTab=...), the chat page is a standalone
   route. Iframes load lazily on first visit and keep their state after. */
// No embed= style flag: the classic surface is byte-frozen, it simply
// renders its normal self (own navbar included) inside the frame.
const EMBED_TARGETS = {
    'bench-tp-page': '/admin/dashboard?tab=bench&benchTab=throughput',
    'bench-acc-page': '/admin/dashboard?tab=bench&benchTab=accuracy',
    'bench-ctx-page': '/admin/dashboard?tab=bench&benchTab=context',
    'chat-page': '/admin/chat',
    'cluster-page': '/admin/dashboard?tab=cluster',
};
/* NAT-3 kill-switch: value server-substituted into <html
   data-native-surfaces="..."> (off|bench|chat|all — which NATIVE surfaces
   the server ships on; NAT-6 flipped the default to 'all'). Names distinct
   from `NATIVE` (that one means the standalone viewer, PATHS/viewer). */
const NATIVE_SURFACES = document.documentElement.dataset.nativeSurfaces || 'off';
/* NAT-6 (user, 2026-10-08): both implementations SHIP side by side. The
   native surface is what a nav click opens; the classic embed stays
   reachable per surface — "Classic (Embed)" flyout beside each Bench item,
   submenu under Chat, and a NATIVE badge back in each embed card header.
   The viewer choice persists in localStorage (layout doctrine), never in
   server config. Subs that exist ONLY natively (ane/embed/rerank/decision)
   can never resolve to classic. */
const CLASSIC_SUBS = { bench: ['throughput', 'accuracy', 'context'], chat: ['chat'] };
const CLASSIC_LS_KEY = 'uplift-classic-embed';
function classicTabs() {
    try {
        const raw = localStorage.getItem(CLASSIC_LS_KEY) || '';
        return raw.split(',').filter(x => x === 'bench' || x === 'chat');
    } catch (_) { return []; }
}
function setClassicMode(tab, on) {
    if (tab !== 'bench' && tab !== 'chat') return;
    const set = new Set(classicTabs());
    if (on) set.add(tab); else set.delete(tab);
    try { localStorage.setItem(CLASSIC_LS_KEY, [...set].join(',')); } catch (_) {}
}
function nativeAvailable(tab) {
    return (tab === 'bench' || tab === 'chat') &&
        (NATIVE_SURFACES === 'all' || NATIVE_SURFACES === tab);
}
/* Third hash leg ('#chat/chat/classic') = explicit, shareable classic
   request; it outranks the persisted viewer choice so a link opened in a
   fresh browser lands on the embed. applyTab normalises the URL afterwards
   (adds the leg when the effective mode IS classic, strips it when it
   went stale — e.g. the NATIVE badge was clicked back). */
function hashClassicLeg(tab) {
    const parts = (location.hash || '').replace('#', '').split('/');
    return parts[0] === tab && parts[2] === 'classic';
}
function surfaceMode(tab, sub) {
    if (!nativeAvailable(tab)) return 'classic';
    // subs that exist ONLY natively can never resolve to classic
    if (sub && !(CLASSIC_SUBS[tab] || []).includes(sub)) return 'native';
    if (hashClassicLeg(tab)) return 'classic';
    return classicTabs().includes(tab) ? 'classic' : 'native';
}
/* Rewrites the classic leg of #tab/sub[/classic] to the effective mode.
   replaceState (same precedent as applyTab's stale-hash rewrite): writing
   location.hash would fire hashchange -> applyTab again. */
function syncClassicHash(tab, sub) {
    if (tab !== 'bench' && tab !== 'chat') return;
    const want = '#' + tab + '/' + sub +
        (surfaceMode(tab, sub) === 'classic' && nativeAvailable(tab) ? '/classic' : '');
    if (location.hash !== want)
        history.replaceState(null, '', location.pathname + location.search + want);
    // a shared /classic link also becomes that viewer's persisted choice
    if (hashClassicLeg(tab)) setClassicMode(tab, true);
}
/* Cards that the bench/chat surface switch owns (cluster embed is NOT part
   of it — it has no native twin). */
const SURFACE_EMBED_IDS = new Set(
    ['bench-tp-page', 'bench-acc-page', 'bench-ctx-page', 'chat-page']);
function nativeSurfaceOn(tab, sub) {
    return surfaceMode(tab, sub) === 'native';
}
function showEmbedPage(tab, sub) {
    const card = pageCards.find(c => c.dataset.id === EMBED_PAGE_IDS[tab]?.[sub]);
    if (!card) return;
    if (nativeSurfaceOn(tab, sub)) {
        // native shell replaces the iframe for this surface (stub cards
        // until REPL-1/2/3/NAT-4 fill them); embed card stays hidden.
        const host = pageCards.find(c => c.classList.contains('native-page') && c.dataset.tab === tab);
        card.style.display = 'none';
        if (host) {
            host.hidden = false;
            host.style.display = '';
            // U56: mount() alone ignores WHICH bench page the nav picked —
            // it is a no-op once mounted, so BENCH ▾ → Intelligence never
            // switched panels (each embed sub had its own card; native
            // has one host + subtab strip). Drive the strip from `sub`.
            if (tab === 'bench') {
                const runBench = () => { UpliftNativeBench.mount(); UpliftNativeBench.showSub(sub); };
                if (typeof UpliftNativeBench !== 'undefined') runBench();
                // SPLIT-3: the bench parts register on UpliftBenchParts
                // first; the core (uplift_bench.js) calls them at load.
                else Promise.all(C.BENCH_PARTS.map(f => D.loadScript(f)))
                    .then(() => (typeof UpliftNativeBench !== 'undefined'
                        ? null : D.loadScript('./uplift_bench.js'))).then(runBench);
            } else {
                const runChat = () => UpliftNativeChat.mount();
                if (typeof UpliftNativeChat !== 'undefined' && window.Uplift.speechio && window.Uplift.voices) runChat();
                else Promise.all([
                    window.Uplift.speechio ? Promise.resolve() : D.loadScript('./uplift_speechio.js'),
                    window.Uplift.voices ? Promise.resolve() : D.loadScript('./uplift_voices.js'),
                    // SPLIT-3: the chat parts register on UpliftChatParts
                    // first; the core (uplift_chat.js) calls them at load.
                    ...C.CHAT_PARTS.map(f => D.loadScript(f)),
                ]).then(() => (typeof UpliftNativeChat !== 'undefined'
                    ? null : D.loadScript('./uplift_chat.js'))).then(runChat);
            }
        }
        return;
    }
    const id = card.dataset.id;
    const frame = card.querySelector('.embed-frame');
    const link = card.querySelector('.embed-open');
    const path = EMBED_TARGETS[id];
    if (link) link.href = API + path;
    if (!frame) return;
    // round 6 item 11: the embedded classic dashboard reads its theme from
    // same-origin localStorage keys — mirror the uplift theme into them
    // before the frame loads: day -> light, enhanced -> dark + enhanced
    // readability, everything else (auto/dark/skins) -> dark
    syncEmbedTheme();
    if (frame.dataset.loaded) { frame.hidden = false; return; }
    // Standalone `omlx-uplift view` proxies the API only — it cannot serve
    // the classic HTML pages; the open-in-new-tab link points at upstream.
    if (!NATIVE && !qp.has('api') && API === location.origin) {
        frame.hidden = true;
        return;
    }
    frame.src = API + path;
    frame.dataset.loaded = '1';
    // UP-68: the palette bridge needs a pass once a document EXISTS inside
    // the frame — classic commits its own <style id="omlx-custom-theme">
    // during boot, so 'which tokens the user already set' is not readable
    // before load. Not {once}: clicking around classic swaps documents and
    // the new one needs the bridge again.
    if (!frame.dataset.themeHooked) {
        frame.dataset.themeHooked = '1';
        frame.addEventListener('load', () => {
            try { syncEmbedTheme(); } catch (_) {}
        });
    }
}
const EMBED_PAGE_IDS = {
    // U60: fallback id keeps showEmbedPage past its `if (!card) return` for
    // native-only subs (#bench/ane reload); the native branch never reads
    // the card — it finds the host by data-tab — and the off path can
    // never reach an unmapped sub (currentSub whitelists them).
    bench: { throughput: 'bench-tp-page', accuracy: 'bench-acc-page', context: 'bench-ctx-page',
             ane: 'bench-tp-page', embed: 'bench-tp-page', rerank: 'bench-tp-page',
             decision: 'bench-tp-page' },
    chat: { chat: 'chat-page' },
    cluster: { cluster: 'cluster-page' },
};

/* dropdown menus: hover opens, click toggles, outside click / Escape closes */
const ddTimers = {};
/* Touch fix (iOS, user report 2026-09-27): Safari synthesizes mouseenter
   (and a trailing mouseleave timer can race the tap) before click fires —
   hover opened the menu, the real click then saw "already open" and closed
   it again: taps navigated but never showed the dropdown. Remember the last
   touch so hover handlers stay silent for a beat after it. */
let ddLastTouch = 0;
document.addEventListener('touchstart', () => { ddLastTouch = Date.now(); },
    { passive: true, capture: true });
const ddTouchHover = () => Date.now() - ddLastTouch < 800;
function ddOpen(menuId, open) { $(menuId).hidden = !open; }
function bindDropdown(btnId, menuId, opts) {
    opts = opts || {};
    const btn = $(btnId), menu = $(menuId);
    const wrap = btn.closest('.dd');
    let openedBy = null;          // 'hover' | 'click' — distinguishes synthesized hover
    btn.onclick = e => {
        e.preventDefault();
        clearTimeout(ddTimers[menuId]);
        // NAT-6: a click on CHAT opens the surface it names (the native
        // chat), it does not toggle the menu — the menu is the hover
        // affordance that carries the "Classic (Embed)" fallback. Bench and
        // the rest keep click-to-toggle. TOUCH EXCEPTION: hover never fires
        // there, so a tap toggles the menu (its Native row is one more tap
        // from the same place; the fallback must not become unreachable).
        if (opts.navigateOnClick && !ddTouchHover()) {
            ddOpen(menuId, false); openedBy = null;
            const r = '#' + btn.dataset.tab +
                (opts.hashSub ? '/' + opts.hashSub : '');
            if (location.hash === r) applyTab(); else location.hash = r;
            return;
        }
        // click DROPS THE MENU — it never navigates (submenu items do).
        // A tap's synthesized hover may have opened the menu already; the
        // click that follows must then close it (real toggle, not a no-op).
        const open = menu.hidden || openedBy === 'hover';
        ddOpen(menuId, open);
        openedBy = open ? 'click' : null;
    };
    // hover behaviour (desktop only — like the classic navbar)
    wrap.addEventListener('mouseenter', () => {
        if (ddTouchHover()) return;
        clearTimeout(ddTimers[menuId]);
        // NAT-6: a surface menu whose rows are all hidden (native off =>
        // neither 'Native' nor 'Classic (Embed)' applies) must not open as
        // an empty plate.
        if (syncMenuState(menuId) === 0) return;
        ddOpen(menuId, true);
        openedBy = 'hover';
    });
    wrap.addEventListener('mouseleave', () => {
        // a finger is not a cursor: after a touch-open, the phantom mouseleave
        // must not schedule a close 250 ms later
        if (ddTouchHover() && openedBy === 'click') return;
        clearTimeout(ddTimers[menuId]);
        ddTimers[menuId] = setTimeout(() => { menu.hidden = true; openedBy = null; }, 250);
    });
    for (const a of menu.querySelectorAll('a'))
        a.addEventListener('click', e => {
            e.preventDefault();
            menu.hidden = true;
            openedBy = null;
            // NAT-6: every item carries the mode it opens. A plain/native
            // item CLEARS the classic flag for its tab (a click on the real
            // menu label always means "open the surface it names"); the
            // "Classic (Embed)" flyout sets it. The hash keeps the 3rd leg
            // so the choice survives reload/share.
            const tab = btn.dataset.tab;
            const classic = a.dataset.mode === 'classic';
            if (tab === 'bench' || tab === 'chat') setClassicMode(tab, classic);
            const hash = '#' + tab + '/' + a.dataset.sub + (classic ? '/classic' : '');
            if (location.hash === hash) applyTab(); else location.hash = hash;
        });
}
/* NAT-6 menu hygiene, re-run every time a menu opens:
   - a row that carries an explicit data-mode (the surface twins: Chat's
     Native/Classic pair, the bench dd-classic flyouts) is meaningless when
     the native surface is NOT available (flag off => the PLAIN items
     already open the embed) — hide it, so the hover-only Chat menu never
     opens as an empty plate. Plain rows (no data-mode) always stay.
   - active row = the sub AND the mode currently in effect. */
function syncMenuState(menuId) {
    const menu = $(menuId);
    if (!menu) return 0;
    const btn = menu.previousElementSibling;
    const tab = btn && btn.dataset.tab;
    const canNative = nativeAvailable(tab);
    const parts = (location.hash || '').replace('#', '').split('/');
    const sub = parts[0] === tab ? parts[1] : null;
    const mode = (tab === 'bench' || tab === 'chat') ? surfaceMode(tab, sub) : null;
    let shown = 0;
    for (const a of menu.querySelectorAll('a')) {
        const am = a.dataset.mode;
        a.hidden = !!am && !canNative;
        if (!a.hidden) shown++;
        a.classList.toggle('active',
            !!sub && a.dataset.sub === sub && (!mode || (am || 'native') === mode));
    }
    return shown;
}
/* Header switch badge inside every bench/chat embed card: one click takes
   the viewer back to the native surface of the panel it sits in. Labels are
   markup data-i18n (applyI18n pass); this owns ONLY the visibility — the
   badge is a lie when there is no native twin (server flag off). */
const EMBED_CARD_TAB = { 'bench-tp-page': 'bench', 'bench-acc-page': 'bench',
                         'bench-ctx-page': 'bench', 'chat-page': 'chat' };
function syncEmbedSwitches() {
    for (const b of document.querySelectorAll('.embed-mode-switch')) {
        b.hidden = !nativeAvailable(EMBED_CARD_TAB[b.dataset.for]);
    }
}
document.addEventListener('click', e => {
    const b = e.target.closest && e.target.closest('.embed-mode-switch');
    if (!b) return;
    e.preventDefault();
    const tab = EMBED_CARD_TAB[b.dataset.for];
    setClassicMode(tab, false);
    const sub = b.dataset.for === 'chat-page' ? 'chat'
        : (b.dataset.for === 'bench-tp-page' ? 'throughput'
        : b.dataset.for === 'bench-acc-page' ? 'accuracy' : 'context');
    const hash = '#' + tab + '/' + sub;
    if (location.hash === hash) applyTab(); else location.hash = hash;
});
// UP-64 (user 2026-11-11): a badge on Models and on Downloader when a
// downloaded model has an update on the Hub that the user has not ignored.
// The server keeps the check (routers/updates.py; a read starts a new check
// when the last one is older than 6 h), so the board only re-reads the
// small state every 30 min, and sooner while a check is running.
const MUP = { view: null, timer: 0 };
// The count rides a data attribute drawn by CSS (::after): the locale pass
// rewrites the link text and applyTab() rebuilds the button, and neither
// touches attributes.
function updateBadge(host, n) {
    if (!host) return;
    if (n) host.dataset.badge = String(n);
    else delete host.dataset.badge;
}
function paintUpdateBadges() {
    const n = (MUP.view && MUP.view.pending) || 0;
    updateBadge($('dd-models-btn'), n);
    const menu = $('dd-models-menu');
    updateBadge(menu && menu.querySelector('a[data-sub="downloader"]'), n);
}
function setModelUpdates(view) {
    MUP.view = view || null;
    paintUpdateBadges();
    document.dispatchEvent(new CustomEvent('uplift:model-updates', { detail: MUP.view }));
}
function refreshModelUpdates() {
    clearTimeout(MUP.timer);
    return fetchJson(`${API}/uplift/api/model-updates`).then(v => {
        setModelUpdates(v);
        // a check started by this read lands in about a second
        if (v && v.running) MUP.timer = setTimeout(refreshModelUpdates, 4000);
        // UP-64 follow-up (user 2026-11-19): while an update download runs,
        // keep reading so the row and the menu badge clear when it ends -
        // the read after the finish starts the server's re-check, and the
        // 4 s arm above then lands the cleared list. The 30 min poll alone
        // left the badge up long after the task board showed done.
        else if (v && (v.updates || []).some(u => u.downloading))
            MUP.timer = setTimeout(refreshModelUpdates, 10000);
        return v;
    }).catch(() => MUP.view);
}
window.Uplift.modelUpdates = { refresh: refreshModelUpdates, set: setModelUpdates,
                               get view() { return MUP.view; } };
refreshModelUpdates();
setInterval(refreshModelUpdates, 30 * 60 * 1000);
const DD_PAIRS = [['dd-status-btn', 'dd-status-menu'],
                  ['dd-models-btn', 'dd-models-menu'], ['dd-bench-btn', 'dd-bench-menu'],
                  ['dd-chat-btn', 'dd-chat-menu'], ['dd-settings-btn', 'dd-settings-menu']];
// STATUS-CLICK (user 2026-10-27): "clicking the STATUS menu does nothing —
// it should open whatever STATUS type was active last". Desktop hover
// already reveals the menu, so a click that merely closed the hovered-open
// menu read as doing nothing. The click now navigates, like CHAT above:
// the bare '#status' route resolves to the remembered board view
// (layout.lastStatusView — STATUS-SPLIT; About is deliberately never a
// landing target). Hover still drops the menu, touch still toggles it.
bindDropdown('dd-status-btn', 'dd-status-menu', { navigateOnClick: true });
bindDropdown('dd-models-btn', 'dd-models-menu');
bindDropdown('dd-bench-btn', 'dd-bench-menu');
// NAT-6 (user's model, verbatim): "clicking on 'Chat' menu would open the
// new Chat, but hovering over it would reveal 'Classic (Embed)' below it".
// Chat therefore navigates on click; its menu is a hover-only affordance.
bindDropdown('dd-chat-btn', 'dd-chat-menu', { navigateOnClick: true, hashSub: 'chat' });
bindDropdown('dd-settings-btn', 'dd-settings-menu');
document.addEventListener('click', e => {
    for (const [btnId, menuId] of DD_PAIRS) {
        const menu = $(menuId);
        if (!menu.hidden && !menu.contains(e.target) && !$(btnId).contains(e.target))
            menu.hidden = true;
    }
});
document.addEventListener('keydown', e => {
    if (e.key === 'Escape') for (const [, menuId] of DD_PAIRS) $(menuId).hidden = true;
});

/* ---------------- theme & motion ---------------- */
/* THEME-UNIFY: what the board paints NOW (C.resolveTheme: auto, Night ->
   night-watch, retired crates, the christmas window). Once the skins
   listing has resolved, a forced skin that is not there falls back: the
   season to the user's own choice, a fixed-row crate (Day, Night,
   Enhanced) to the built-in dark. */
function themeSelection() {
    const opts = { now: new Date(), dark: matchMedia('(prefers-color-scheme: dark)').matches };
    let sel = C.resolveTheme(prefs, opts);
    if (!skinsLoaded || C.THEMES.includes(sel) || skinLookup(sel)) return sel;
    if (sel === C.SEASON_SKIN && C.seasonForced(prefs, opts.now))
        sel = C.resolveTheme(Object.assign({}, prefs, { seasonOff: C.seasonKey(opts.now) }), opts);
    if (C.PICKER_SKINS.includes(C.skinBase(sel)) && !skinLookup(sel)) sel = 'dark';
    return sel;
}
/* The entry the picker marks: the forced season skin, else the saved pick
   ('auto' stays 'auto'; a retired name marks its replacement). */
function pickedTheme() {
    const now = new Date();
    if (C.seasonForced(prefs, now)) return C.SEASON_SKIN;
    const t = prefs.theme || 'auto';
    return t === 'auto' ? t : C.resolveTheme({ theme: t, seasonOff: C.seasonKey(now) }, { now });
}
function applyPrefs() {
    const t = themeSelection();
    const skin = (typeof skinLookup === 'function') ? skinLookup(t) : null;
    let eff = t;
    // a resolved skin scopes its own compiled CSS with html[data-theme="<dir>"]
    if (skin) eff = skin.dir;
    else if (typeof t === 'string' && C.SKIN_NAME_RE.test(t) && !C.THEMES.includes(t)) {
        // ISSUE-3 (skin -> theme dead): SKIN_NAME_RE also matches the plain
        // built-in names ('dark', 'light', ...). Without the THEMES guard a
        // click on Night re-read the cached skin dir and kept painting the
        // old skin — leaving a theme was impossible until localStorage died.
        // listing not loaded yet (boot order) or fetch failed: the cached
        // dir keeps data-theme scoped to the skin's stylesheet instead of
        // flashing the built-in theme until loadSkins() resolves (~0.8s)
        try {
            const cached = localStorage.getItem('omlx-uplift-skin-dir');
            if (cached && C.SKIN_NAME_RE.test(cached)
                && C.skinBase(cached) === C.skinBase(t)) eff = cached;
        } catch (_) { /* storage may be denied */ }
    }
    // dir cache for the pre-paint boot script (index.html): newest-dir for
    // a base-name selection is only knowable after loadSkins(), so write it
    // every time it resolves and clear it for built-in selections
    try {
        if (skin) localStorage.setItem('omlx-uplift-skin-dir', skin.dir);
        else if (C.THEMES.includes(t)) localStorage.removeItem('omlx-uplift-skin-dir');
    } catch (_) { /* storage may be denied */ }
    document.documentElement.dataset.theme = eff;
    // same dir decision for the <link>: passing null here would DELETE the
    // boot script's pre-paint link and re-flash before loadSkins() resolves
    const cssDir = skin ? skin.dir
        : (typeof t === 'string' && C.SKIN_NAME_RE.test(t) && typeof eff === 'string'
           && /-\d{10}$/.test(eff) ? eff : null);
    if (typeof applySkinCss === 'function') applySkinCss(cssDir);
    const motionOff = prefs.motion === 'off' ||
        matchMedia('(prefers-reduced-motion: reduce)').matches;
    document.documentElement.dataset.motion = motionOff ? 'off' : 'auto';
    $('btn-motion').style.opacity = motionOff ? 0.4 : 1;
    if (typeof syncThemeMenu === 'function') syncThemeMenu();
    // SHEET-1: the commit path has the same contract as the preview path —
    // charts bake strokes at build time, so the re-tint must wait for THIS
    // dir's sheet (boot fires applyPrefs() right after loadSkins(), when the
    // preboot link is still in flight). Idempotent: a live sheet repaints
    // once now, an in-flight one repaints on arrival. Gate on the SAME dir
    // applySkinCss() was given, or the wait could key on the wrong sheet.
    whenSkinLive(cssDir, () => CH.rerenderChartsTheme());
    if (typeof syncEmbedTheme === 'function') syncEmbedTheme();   // round 6 item 11
}
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyPrefs);

/* round 6 item 11: mirror the uplift theme into the embedded classic pages
   (benchmarks, chat, cluster iframes). Classic reads omlx-chat-theme and
   omlx-enhanced-readability from same-origin localStorage at boot; frames
   already loaded get the attribute pushed directly (same-origin). Mapping:
   day -> light; enhanced -> dark + enhanced readability; auto/dark
   -> dark. */
function embedThemeState() {
    // a custom skin drives classic pages through its own classic: mapping
    // (server-computed, incl. the bg-luminance default); unknown or broken
    // selection -> dark is the safe default, not an invalid 'light' push
    const sel = themeSelection();
    const skin = (typeof skinLookup === 'function') ? skinLookup(sel) : null;
    if (skin) {
        const cm = skin.classic || {};
        return { theme: cm.theme === 'light' ? 'light' : 'dark',
                 enhanced: !!cm.enhanced,
                 // UP-68 (option 5): the crate's ground/ink/border/accent,
                 // server-read from skin.yml. Carried on the same object so
                 // the palette can never disagree with the mode we push.
                 colors: cm.colors !== false, palette: cm.palette || {} };
    }
    // resolved already: auto is light or a skin here, never 'auto'
    const t = sel || 'dark';
    const light = t === 'light';
    // built-in themes: no palette, so classic keeps its own colours (they
    // already are the built-in ones)
    return { theme: light ? 'light' : 'dark', enhanced: t === 'enhanced',
             colors: false, palette: {} };
}
/* UP-68 (option 5): paint one loaded classic frame with the live skin's
   ground/ink/border/accent using classic's OWN variable names — the same
   surface its theme editor writes (custom_theme.js), so nothing in classic
   has to know we exist. Values come from the crate, never from
   getComputedStyle (the SHEET-1 preview-replacement trap). A token the user
   set in classic's editor wins; classic.colors: false opts the crate out. */
function applySkinBridge(de, st) {
    if (typeof UpliftSkinBridge === 'undefined' || !de || !de.ownerDocument) return;
    const d = de.ownerDocument;
    const B = UpliftSkinBridge;
    const node = d.getElementById(B.STYLE_ID);
    const own = d.getElementById(B.CLASSIC_STYLE_ID);
    const off = () => {
        de.removeAttribute(B.SCOPE_ATTR);
        if (node) node.remove();
    };
    if (!st || st.colors === false || !st.palette) { off(); return; }
    const r = B.bridge(st, { stockText: own ? own.textContent : '' });
    if (!r.css) { off(); return; }
    de.setAttribute(B.SCOPE_ATTR, '');
    if (node) node.textContent = r.css;
    else {
        const el = d.createElement('style');
        el.id = B.STYLE_ID;
        d.head.appendChild(el);
        el.textContent = r.css;
    }
}
function syncEmbedTheme() {
    const st = embedThemeState();
    try {
        localStorage.setItem('omlx-chat-theme', st.theme);
        localStorage.setItem('omlx-enhanced-readability', st.enhanced ? 'on' : 'off');
    } catch (_) {}
    for (const f of document.querySelectorAll('.embed-frame')) {
        if (!f.dataset.loaded) continue;
        try {   // same-origin: push live so an already-open iframe follows
            const de = f.contentDocument && f.contentDocument.documentElement;
            if (!de) continue;
            de.setAttribute('data-theme', st.theme);
            if (st.enhanced) de.setAttribute('data-enhanced-readability', '');
            else de.removeAttribute('data-enhanced-readability');
            applySkinBridge(de, st);
        } catch (_) {}
    }
    // 6/6c: the NATIVE chat panel is not an iframe — tell it too (it owns
    // its shadowRoot <style> and re-applies the readability block). The
    // classic page keeps its own localStorage read; this only mirrors the
    // live switch. Additive: a listener that is not there changes nothing.
    try {
        document.dispatchEvent(new CustomEvent('uplift:embed-theme', { detail: st }));
    } catch (_) {}
}

const motionOff = () => document.documentElement.dataset.motion === 'off';
/* Theme picker: dropdown menu (hover opens like the navbar dropdowns);
   the current selection is marked. The old click-to-cycle is gone. */
function syncThemeMenu() {
    // NB data-pick, NOT data-theme: [data-theme="light"] token blocks would
    // match the anchor itself and poison its own --ink (invisible Day text)
    const want = pickedTheme();
    for (const a of $('dd-theme-menu').querySelectorAll('a'))
        a.classList.toggle('active', a.dataset.pick === want);
}
/* One commit path for every picker entry (built-in rows and skin rows).
   XMAS-1: a pick inside the 23-25 Dec window is "the user changed it" -
   the christmas override stops for this year. */
function commitTheme(pick) {
    previewCommit();                         // a pending hover must not fire after the click
    const k = C.seasonKey(new Date());
    if (k) prefs.seasonOff = k;
    prefs.theme = pick;
    C.savePrefs(localStorage, prefs); applyPrefs();
    $('dd-theme-menu').hidden = true;
    toast(C.t('uplift.toast.theme_set', {theme: prefs.theme}));
}
for (const a of $('dd-theme-menu').querySelectorAll('a'))
    a.addEventListener('click', e => {
        e.preventDefault();
        commitTheme(a.dataset.pick);
    });
{
    const wrap = $('dd-theme'), menu = $('dd-theme-menu');
    let t = null;
    $('btn-theme').onclick = e => { e.preventDefault(); clearTimeout(t); menu.hidden = !menu.hidden; };
    wrap.addEventListener('mouseenter', () => { clearTimeout(t); menu.hidden = false; });
    wrap.addEventListener('mouseleave', () => { clearTimeout(t); t = setTimeout(() => { menu.hidden = true; }, 250); });
}
document.addEventListener('click', e => {
    const menu = $('dd-theme-menu');
    if (!menu.hidden && !menu.contains(e.target) && !$('btn-theme').contains(e.target))
        menu.hidden = true;
});
document.addEventListener('keydown', e => {
    if (e.key === 'Escape') $('dd-theme-menu').hidden = true;
});
$('btn-motion').onclick = () => {
    prefs.motion = document.documentElement.dataset.motion === 'off' ? 'auto' : 'off';
    C.savePrefs(localStorage, prefs); applyPrefs();
};

/* PERF-1: performance profile dropdown right of the uptime chip. The server
   switches the macOS scheduling policy of its own process (perf_profile.py):
   max performance = default, background = macOS background task (low GPU
   clock, efficiency cores, throttled disk). Background is slower and costs
   MORE energy per token; it buys heat, fan noise and a free GPU, never
   battery. The warn tint marks that the server runs throttled NOW
   (`applied` is what the OS reports, not what was asked). Hidden when the
   server has no route (older build) or is not macOS. */
// var, not let/const: applyCatalog (loadLocale) can call renderPerfChip
// before this section has run; a let/const read there is a TDZ throw.
var perfState = null;
var PERF_EN = {
    performance: 'Max performance', background: 'Background',
    performance_desc: 'Full speed on the GPU and performance cores. Fastest, and also the least energy per generated token.',
    background_desc: 'Runs oMLX as a macOS background task: slower generation and model loads, less heat and fan noise, and the GPU stays free for other apps. Does not save battery: each token costs a bit more energy.',
};
function perfText(key) { return C.tf('uplift.perf.' + key, PERF_EN[key]); }
function renderPerfChip() {
    const wrap = $('dd-perf'), chip = $('chip-perf');
    if (!wrap || !chip || !PERF_EN) return;
    for (const a of $('dd-perf-menu').querySelectorAll('a')) {
        a.title = perfText(a.dataset.perf + '_desc');
        a.classList.toggle('active', !!perfState && a.dataset.perf === perfState.profile);
    }
    const d = perfState;
    if (!d || !d.supported || !PERF_EN[d.profile]) { wrap.hidden = true; return; }
    wrap.hidden = false;
    chip.textContent = perfText(d.profile) + ' \u25BE';
    chip.classList.toggle('chip-perf-eco', d.applied === 'background');
    chip.title = C.tf('uplift.perf.title', 'oMLX performance profile') + ': '
        + perfText(d.profile) + ' - ' + perfText(d.profile + '_desc');
}
async function pollPerf() {
    try { perfState = await fetchJson(`${API}/uplift/api/perf-profile`); }
    catch (_) { perfState = null; }   // no route / no session: chip stays hidden
    renderPerfChip();
}
{
    const wrap = $('dd-perf'), menu = $('dd-perf-menu'), chip = $('chip-perf');
    let t = null;
    chip.onclick = e => {
        e.preventDefault(); clearTimeout(t); menu.hidden = !menu.hidden;
        if (!menu.hidden) pollPerf();
    };
    wrap.addEventListener('mouseleave', () => { clearTimeout(t); t = setTimeout(() => { menu.hidden = true; }, 250); });
    wrap.addEventListener('mouseenter', () => clearTimeout(t));
    for (const a of menu.querySelectorAll('a'))
        a.addEventListener('click', async e => {
            e.preventDefault();
            menu.hidden = true;
            if (perfState && a.dataset.perf === perfState.profile) return;
            chip.disabled = true;
            try {
                perfState = await postJson(`${API}/uplift/api/perf-profile`, { profile: a.dataset.perf });
                toast(C.tf('uplift.perf.set', 'Performance profile: {profile}')
                    .replace('{profile}', perfText(perfState.profile)));
            } catch (err) {
                toast(C.tf('uplift.perf.failed', 'Could not change the performance profile: {error}')
                    .replace('{error}', D.errText(err)), 'error');
            } finally { chip.disabled = false; renderPerfChip(); }
        });
    document.addEventListener('click', e => {
        if (!menu.hidden && !wrap.contains(e.target)) menu.hidden = true;
    });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') menu.hidden = true; });
    pollPerf();
    // another tab or the CLI can switch it; 60 s is enough for a chip tint
    setInterval(() => { if (!document.hidden) pollPerf(); }, 60000);
}

/* ---------------- user skins (skin system v1) ----------------------------
   Skins are CSS-only themes the user drops into ~/.omlx/uplift/skins/ as a
   <name>.yml crate; the server extracts/serves them (no restart). The
   listing lives server-side; we mirror it here for the picker and for
   data-theme resolution. prefs.theme stores the base name (follow newest)
   or an exact '<name>-<mtime>' (pin a version). Compiled theme.css rides on
   ONE <link id="uplift-skin-css"> revalidated by ETag — a refresh costs a
   304, same cache story as uplift.css. */
const SKINS = new Map();          // dir name -> entry
// var (hoisted, starts undefined): themeSelection() may run before this
// section; true once a listing has resolved, so a missing crate is known
var skinsLoaded = false;
const SKIN_BASES = new Map();     // base name -> newest entry
function skinLookup(sel) {
    if (!sel || C.THEMES.includes(sel)) return null;
    if (!C.SKIN_NAME_RE.test(sel)) return null;
    return SKINS.get(sel) || SKIN_BASES.get(sel) || null;
}
async function loadSkins() {
    try {
        const d = await fetchJson(`${API}/uplift/api/skins`);
        SKINS.clear(); SKIN_BASES.clear();
        for (const e of (d.skins || [])) {
            if (!e.dir) continue;           // broken crate: no working copy
            SKINS.set(e.dir, e);
            const base = e.name.replace(/-\d{10}$/, '');
            const cur = SKIN_BASES.get(base);
            if (!cur || e.ts > cur.ts) SKIN_BASES.set(base, e);
        }
        skinsLoaded = true;
        renderSkinsMenu();
        applyPrefs();                        // selection may now resolve
    } catch (_) { /* no skins endpoint (viewer mode?) — built-ins only */ }
}
function renderSkinsMenu() {
    const menu = $('dd-theme-menu');
    menu.querySelectorAll('.skin-entry,.skin-sep').forEach(n => n.remove());
    // THEME-UNIFY (user 2026-12-16): ONE list. Auto/Day/Night/Enhanced are
    // the static rows on top; the newest light / night-watch / enhanced
    // crates ARE those rows (C.PICKER_SKINS), so they are not listed twice.
    const all = [...SKINS.values()]
        .filter(e => e.stale || !C.PICKER_SKINS.includes(C.skinBase(e.name)))
        .sort((a, b) => {
            const ba = C.skinBase(a.name), bb = C.skinBase(b.name);
            return ba < bb ? -1 : ba > bb ? 1 : b.ts - a.ts;   // base, then newest first
        });
    const sep = document.createElement('span');
    sep.className = 'skin-sep';              // a plain rule under the four basics
    menu.appendChild(sep);
    const want = pickedTheme();
    for (const e of all) {
        const a = document.createElement('a');
        a.href = '#';
        a.className = 'skin-entry';
        a.dataset.pick = e.name;             // base name or pinned version dir
        // newest shows its label under the base name; older versions show
        // the exact pinned name (what clicking stores) — design section 2.3
        a.textContent = e.stale ? e.dir : e.label;
        a.classList.toggle('active', e.name === want);
        const hints = [];
        if (e.stale) hints.push(C.t('uplift.theme.stale_hint',
            { date: new Date(e.ts * 1000).toLocaleString() }));
        if (e.yml_newer) hints.push(C.t('uplift.theme.yml_newer'));
        // SPARK-2: skin diagnostics (motion governance, skipped resources)
        // are server-side English author notes — shown verbatim, so they add
        // no locale keys. A skin that loads still loads; this only explains.
        if (e.warnings && e.warnings.length) {
            hints.push('⚠ ' + e.warnings.join(' — '));
        }
        if (hints.length) a.title = hints.join(' — ');
        menu.appendChild(a);
    }
}
// delegated: skin entries are rendered after the static anchors' listeners
$('dd-theme-menu').addEventListener('click', e => {
    const a = e.target.closest('a.skin-entry');
    if (!a) return;
    e.preventDefault();
    previewCommit(a.dataset.pick);
    commitTheme(a.dataset.pick);
});

/* SPARK-3 — try-before-you-buy. Hover (or keyboard focus) a skin in the
   picker and the board takes its look; leave without clicking and the
   committed skin comes back. The whole point is that NOTHING persists:
   prefs.theme stays the single source of truth, and the pre-paint cache key
   'omlx-uplift-skin-dir' is written only by applyPrefs() (the commit path) —
   a preview that wrote it would make a skin the user never chose survive a
   reload. Iframes are deliberately left alone too: re-theming bench/chat on
   every hover row is heavy and jarring, syncEmbedTheme() stays commit-only.
   Charts are the expensive part, so the sweep is debounced and a re-tint
   fires only when the resolved dir actually changes.

   SHEET-1 (user 2026-10-07: "inkwell turns almost monochromatic when
   selected, the preview looks nicer"): uPlot bakes series strokes at build
   time, so a re-tint that reads tokens BEFORE the new theme.css is in the
   cascade freezes the PREVIOUS palette into the canvases forever (only a
   reload cleared it). The old guard asked `link.sheet` — truthy while the
   browser still exposes the PREVIOUS sheet mid-swap, and every token then
   falls through to the :root (dark) defaults: previews and cold commits
   painted amber/white charts on any light skin. 'Live' must mean THIS
   dir's sheet, checked by URL identity, and the re-tint must also run
   when the sheet arrives asynchronously — plus a settle timer as a backstop
   so a missed load event can never strand stale colours. */
let previewDir = null;
let previewTimer = 0;
const PREVIEW_DEBOUNCE_MS = 150;

function skinHref(dir) {
    return `${API}/uplift/api/skins/${encodeURIComponent(dir)}/theme.css`;
}
function skinSheetLive(dir) {
    const link = document.getElementById('uplift-skin-css');
    if (!link) return !dir;      // no sheet element: built-in tokens are live
    if (!dir) return true;       // built-in theme needs no skin sheet
    const href = link.sheet && link.sheet.href;
    return !!href && href.indexOf(encodeURIComponent(dir)) !== -1;
}
/* Run fn when the skin sheet for `dir` provably drives the page. fn may
   fire more than once (load + poll); callers keep them idempotent.
   While a swapped href is still IN FLIGHT the browser keeps the PREVIOUS
   sheet mounted (measured on the live board: data-theme and href were the
   new dir while link.sheet still reported the old one), so 'not live'
   must NEVER repaint — that is the stale bake this ticket exists for.
   A failed load DOES repaint: the error event means the page is showing
   base tokens, and the charts must match what the user actually sees. */
let _skinWaitAbort = null;
let _lastLiveTheme = null;
function whenSkinLive(dir, fn) {
    if (_skinWaitAbort) { _skinWaitAbort(); _skinWaitAbort = null; }
    const themeKey = (dir || '') + '|' + (document.documentElement.dataset.theme || '');
    let done = false;
    const fire = () => {
        if (done) return;
        done = true;
        _skinWaitAbort = null;
        if (_lastLiveTheme === themeKey) return;
        _lastLiveTheme = themeKey;
        fn();
    };
    if (skinSheetLive(dir)) { fire(); return; }
    const link = document.getElementById('uplift-skin-css');
    if (!link) { fire(); return; }
    const want = skinHref(dir);
    const still = () => !done && link.getAttribute('href') === want;
    const onLoad = () => { if (still() && skinSheetLive(dir)) fire(); };
    const onErr = () => { if (still()) fire(); };
    link.addEventListener('load', onLoad, { once: true });
    link.addEventListener('error', onErr, { once: true });
    // backstop for a load event that fired before the listener attached or
    // never fired at all: POLL for the live sheet, never repaint a stale one
    let tries = 0;
    const iv = setInterval(() => {
        if (!still() || ++tries > 10) { clearInterval(iv); return; }
        if (skinSheetLive(dir)) { clearInterval(iv); fire(); }
    }, 120);
    _skinWaitAbort = () => {
        done = true;
        clearInterval(iv);
        link.removeEventListener('load', onLoad);
        link.removeEventListener('error', onErr);
    };
}

/* PREVIEW-ALL (user 2026-12-16: "all the themes should get an on-hover
   preview"): a preview is keyed by the data-theme value it paints - a
   skin's dir, or a built-in name (light / enhanced / dark). */
function themeKey(sel) {
    if (C.THEMES.includes(sel)) return sel;
    const skin = (typeof skinLookup === 'function') ? skinLookup(sel) : null;
    return skin ? skin.dir : null;
}
function committedKey() {
    return themeKey(themeSelection());
}
/* The hovered row resolved the way a click would paint it (Auto follows
   the OS scheme, Night is night-watch), without the christmas override:
   the user is looking at THIS row. */
function previewTarget(sel) {
    const now = new Date();
    const r = C.resolveTheme({ theme: sel, seasonOff: C.seasonKey(now) },
        { now, dark: matchMedia('(prefers-color-scheme: dark)').matches });
    const key = themeKey(r);
    if (key === null) return null;
    return { key, dir: C.THEMES.includes(r) ? null : key };
}
function previewClear() {
    if (!previewTimer) return;
    clearTimeout(previewTimer); previewTimer = 0;
}
/* The look, minus every side effect the commit path owns. Mirrors the
   data-theme + skin-link decision of applyPrefs(); a built-in preview drops
   the skin link (dir null) exactly like a built-in commit does. */
function previewShow(sel) {
    previewClear();
    const tg = previewTarget(sel);
    // Hovering the COMMITTED entry must end an active preview (the user
    // pointed their way back).
    if (tg && tg.key === committedKey()) { previewEnd(); return; }
    if (!tg || tg.key === previewDir) { previewClear(); return; }
    const dir = tg.dir;
    previewDir = tg.key;
    document.documentElement.dataset.theme = tg.key;
    applySkinCss(dir);
    // SHEET-1: repaint ONLY once this dir's sheet is the one in the cascade.
    // The previous `link.sheet` truthiness test passed while the browser was
    // still serving the old sheet, and the rebuild baked the old palette into
    // every canvas (uPlot fixes series strokes at build time).
    whenSkinLive(dir, () => { if (previewDir === tg.key) CH.rerenderChartsTheme(); });
}
function previewHover(sel) {
    previewClear();
    previewTimer = setTimeout(() => { previewTimer = 0; previewShow(sel); },
        PREVIEW_DEBOUNCE_MS);
}
/* Back to the committed look. Called when the menu closes without a click,
   and on pointer-out with no other entry under the pointer. When the hover
   DID become the click, the committed dir already equals the preview and
   applyPrefs() has run — re-running it would rebuild every plot for nothing. */
function previewEnd() {
    previewClear();
    if (previewDir === null) return;
    const was = previewDir;
    previewDir = null;
    if (committedKey() === was) return;
    applyPrefs();
}
function previewCommit() {
    // a click commits: drop any pending debounce so it cannot fire previewShow
    // after the menu closed, and let previewEnd() see committed == previewed
    previewClear();
}
{
    const menu = $('dd-theme-menu');
    // pointerType gate: touch has no hover, and a tap already commits via the
    // click handler — previewing on tap would only add a flash.
    menu.addEventListener('pointerover', e => {
        if (e.pointerType && e.pointerType !== 'mouse') return;
        const a = e.target.closest('a[data-pick]');
        if (a) previewHover(a.dataset.pick);
    });
    menu.addEventListener('pointerleave', () => previewEnd());
    menu.addEventListener('focusin', e => {
        const a = e.target.closest('a[data-pick]');
        if (a) previewShow(a.dataset.pick);      // keyboard: show now, no debounce
    });
    // the menu is hidden from several places (commit, mouseleave timer, toggle,
    // click-outside); watch the attribute instead of hooking each caller
    new MutationObserver(() => { if (menu.hidden) previewEnd(); })
        .observe(menu, { attributes: true, attributeFilter: ['hidden'] });
}
function applySkinCss(dir) {
    let link = document.getElementById('uplift-skin-css');
    if (!dir) { if (link) link.remove(); return; }
    const href = `${API}/uplift/api/skins/${encodeURIComponent(dir)}/theme.css`;
    if (!link) {
        link = document.createElement('link');
        link.id = 'uplift-skin-css';
        link.rel = 'stylesheet';
        document.head.appendChild(link);
    }
    if (link.getAttribute('href') !== href) link.setAttribute('href', href);
}

/* ---------------- layout engine (GridStack, classic #3694 parity) -------- */
/* Same mechanism as the classic dashboard: GridStack 13 in 24-column,
   size-to-content mode; a Customize button opens an edit mode with drag
   handles, edge resizers, a remove/restore tray, width presets, reset and
   save. The contract lives in uplift_layout.js (uplift twin of classic's
   dashboard_layout.js — the classic file is vanilla-owned, R11 rule c).
   Persistence is localStorage (user decision), NOT settings.json. */
const cards = [...document.querySelectorAll('#grid .card')];
const pageCards = [...document.querySelectorAll('#pages .card')];
const UPL = window.UpliftLayout;

// Effective block layout (normalised) for ONE board view: stored blocks or
// that view's shipped default.
// Blocks introduced by a later release are appended once at the bottom of
// an existing saved layout (ids already merged are remembered, so a block
// the user then removes stays removed).
function currentBlockLayout(saved, view) {
    UPL.migrateSavedLayout(saved);   // items 3+5 one-shot swap (reqfeed→popup, cache→MTP)
    UPL.migrateBoards(saved);        // STATUS-SPLIT: single board -> boards{status,extended}
    const board = UPL.boardBlob(saved, view);
    const viewDefault = UPL.defaultLayoutFor(UPL.BOARD_VIEWS.includes(view) ? view : 'extended');
    if (board && Array.isArray(board.blocks)) {
        const blocks = board.blocks.slice();
        const merged = Array.isArray(board.mergedBlocks) ? board.mergedBlocks : [];
        const have = new Set([...blocks.map(b => b && b.id), ...merged]);
        const present = new Set(blocks.map(b => b && b.id));
        for (const def of viewDefault.blocks) {
            if (have.has(def.id)) { merged.includes(def.id) || merged.push(def.id); continue; }
            merged.push(def.id);
            // Do NOT auto-append at (def.x, 0): every appended block shared
            // y=0, so two fresh cards (temperature + power) collided AT THE
            // ORIGIN and GridStack resolved it by shoving whatever was
            // already there (user 2026-09-29: "the graphs disappear after
            // reload"). TRAY_ONLY cards start parked — the user drops them
            // where they want (U19 rule: adding one never rewrites saved
            // geometry). A genuinely new non-tray block keeps the old
            // append below the board bottom.
            if (UPL.TRAY_ONLY_IDS.includes(def.id)) continue;
            const bottom = blocks.reduce((m, b) => Math.max(m, (b.y || 0) + (b.h || 0)), 0);
            blocks.push({ ...def, y: bottom + 1 });
        }
        board.mergedBlocks = merged;
        if (!present.size) return UPL.normalizeLayout({ width: board.width, blocks: board.blocks });
        return UPL.normalizeLayout({ width: board.width, blocks });
    }
    return UPL.normalizeLayout(board && Array.isArray(board.blocks)
        ? { width: board.width, blocks: board.blocks } : null);
}
// The saved blob must be reshaped BEFORE the first view is resolved: a user
// upgrading from the single-board layout has to land on the view that still
// holds their board (migrateBoards decides that from what was saved).
UPL.migrateSavedLayout(layout);
UPL.migrateBoards(layout);
let appliedBoardView = statusBoardView(currentSub('status'));
let upLayout = currentBlockLayout(layout, appliedBoardView);
window.__upLayout = () => upLayout;   // debug handle (same pattern as __upliftGrid)
/* STATUS-SPLIT: the active board's geometry lives in layout.boards[view], so a
   save on one view can never rewrite the other. boardBlob returns the live
   record, which is why currentBlockLayout's mergedBlocks memo already persists
   through it. */
function persistBoardLayout(next) {
    // The view must be known: boardBlob falls back to 'extended', and writing
    // compact-board edits into the other board is the one failure this must
    // never allow, so resolve it explicitly instead.
    const board = UPL.boardBlob(layout, appliedBoardView || statusBoardView());
    if (!board) { layout.blocks = next.blocks; layout.width = next.width; return; }
    board.blocks = next.blocks; board.width = next.width;
}
/* Swap the board geometry for a Status view. Cards are a single set in the
   DOM: applyUpliftLayout parks every one of them and places only this view's
   blocks, and renderTray derives its pill list from what got placed — so the
   compact view's tray offers the chart cards for free. uPlot instances ride
   along on the parked element (removeWidget keeps the DOM node), which is the
   same mechanism that already survives a trip to another tab. */
function applyStatusBoard(view) {
    if (!UPL || !UPL.BOARD_VIEWS.includes(view) || appliedBoardView === view) return;
    // An unsaved edit draft never travels to the other board.
    if (dashEditing && dashGrid) cancelDashEdit();
    appliedBoardView = view;
    upLayout = currentBlockLayout(layout, view);
    if (dashGrid) applyUpliftLayout(upLayout);
}
C.saveLayout(localStorage, layout);   // persist mergedBlocks so merge is one-shot
applyWidthEarly();   // page width must be right before first paint/tab switch
function applyWidthEarly() {
    if (UPL) document.documentElement.dataset.layoutWidth = UPL.widthClass(upLayout.width);
}
let dashGrid = null, dashEditing = false, dashDraft = null, dashSaving = false;
let dashPreEdit = null;   // upLayout snapshot at edit start — Cancel restores it
let dashPlacedIds = [];
let dashRefitFrame = 0, dashRefitTimer = 0;
let _padObserver = null;   // set in ensureUpliftGrid; createMetricCard extends it
let dashApplying = false;   // board (re)build in progress — no refit re-entry
let _watchdogQueued = false;

const $grid = () => $('grid');
function _blockEl(id) {
    return $grid().querySelector(`.card[data-block="${id}"]`) || null;
}

/* Creates the grid the first time the status tab is visible; GridStack
   needs a measurable width. Later calls only refit block heights. */
function ensureUpliftGrid() {
    if (!UPL || typeof GridStack === 'undefined' || !boardVisible()) return;
    if (dashGrid) { refitUpliftBlocks(); return; }
    const el = $grid();
    if (!el || !el.offsetWidth) return;
    dashGrid = GridStack.init({
        column: UPL.COLUMNS,
        cellHeight: 8,
        margin: 2,
        // sizeToContent OFF on purpose: it re-grows each card on every
        // content update and shoves the row below around (misalignment,
        // "reset moves cards down"). We measure content ourselves once per
        // apply and give a whole row one shared height — see _rowAlign.
        sizeToContent: false,
        float: true,   // freeform: dropped cards stay where they are put (no vertical compaction)
        animate: true,
        minRow: 1,
        disableDrag: true,
        disableResize: true,
        acceptWidgets: '.dash-tray-pill',
        draggable: { handle: '.card-handle', appendTo: 'body' },
        resizable: { handles: 'e, w, se' },
        columnOpts: {
            columnMax: UPL.COLUMNS,
            breakpointForWindow: true,
            breakpoints: [{ w: 752, c: 1, layout: 'list' }],
        },
    }, el);
    window.__upliftGrid = dashGrid;   // debug handle
    dashGrid.on('dropped', (event, previous, node) => _onTrayDrop(node));
    // Watchdog: outside edit mode the layout is the source of truth.
    // resizeToContent's growth can shift a node off its cell; snap it back
    // on the next tick (batched). Edit mode is user-driven — never snapped.
    dashGrid.on('change', () => {
        if (dashEditing || dashApplying || _watchdogQueued) return;
        _watchdogQueued = true;
        setTimeout(() => {
            _watchdogQueued = false;
            if (dashEditing || dashApplying) return;
            let moved = false;
            const narrow = dashGrid.getColumn() === 1;   // F-036
            for (const block of upLayout.blocks) {
                const n = _blockEl(block.id)?.gridstackNode;
                if (!n) continue;
                const tx = narrow ? 0 : block.x, tw = narrow ? 1 : block.w;
                if (n.x !== tx || n.y !== block.y || n.w !== tw) {
                    dashGrid.moveNode(n, { x: tx, y: block.y, w: tw });
                    moved = true;
                }
            }
            if (moved) CH.resizeCharts();
        }, 50);
    });
    dashGrid.on('dragstop resizestop', () => {
        if (dashEditing) _snapUp();   // LAYOUT-SNAP: moves close vertical gaps
        CH.renderCardTsRows(true); refitUpliftBlocks(); CH.resizeCharts();
    });
    GridStack.setupDragIn('.dash-tray-pill', _dragInOpts());
    if (typeof ResizeObserver !== 'undefined') {
        const obs = new ResizeObserver(() => refitUpliftBlocks());
        // Observe the pad AND its children: when a narrow viewport wraps
        // stat rows, the pad's own box stays pinned by the card flex — only
        // its children grow. Watching pads alone froze the classic
        // "content grows, row never does" bug.
        el.querySelectorAll('.card-pad').forEach(pad => {
            obs.observe(pad);
            pad.querySelectorAll(':scope > *').forEach(ch => obs.observe(ch));
        });
        _padObserver = obs;
    }
    const narrow = window.matchMedia('(max-width: 751.98px)');
    const syncNarrow = () => {
        $('btn-customize').disabled = narrow.matches;
        if (narrow.matches && dashEditing) cancelDashEdit();
    };
    narrow.addEventListener('change', syncNarrow);
    syncNarrow();
    applyUpliftLayout(upLayout);
}

/* ---- Geometry source of truth = the layout (saved or default). This pass
   does two things: (1) rows whose CONTENT needs more or less space resize
   to that content, and every row below them reflows down accordingly
   (never sideways); (2) cards sharing a y always share the resulting
   height and top, so rows render as aligned horizontal bands. LAYOUT-SNAP
   (user 2026-09-29): rows butt together (cursor packing) and saved heights
   are a hint, not a floor — dead vertical bands are packed out. Idempotent
   on settled content — that is why Reset renders identically every time. */
function _neededUnits(el) {
    const pad = el.querySelector('.card-pad');
    if (!pad) return 8;
    // .fill-card list bodies stretch to their box by design (the fill
    // chain), so their rect measures the box, not the content. Demand =
    // header band + the list's natural rows, but CAPPED like the old
    // max-height rule: a 30-row feed must never drag the whole row band
    // taller — the box caps the list via overflow instead.
    if (el.classList.contains('fill-card')) {
        const ptop = pad.getBoundingClientRect().top;
        let fb = 0;
        for (const child of pad.children) {
            const r = child.getBoundingClientRect();
            if (child.tagName === 'H2') { fb = Math.max(fb, r.bottom - ptop); continue; }
            const list = child.querySelector('#live-list, #reqfeed, .feed');
            if (!list) { fb = Math.max(fb, r.bottom - ptop); continue; }
            const lr = list.getBoundingClientRect();
            let inner = 0;
            for (const row of list.children)
                inner = Math.max(inner, row.getBoundingClientRect().bottom - lr.top);
            fb = Math.max(fb, r.top - ptop + Math.min(320, Math.max(60, inner)));
        }
        const fpad = parseFloat(getComputedStyle(pad).paddingBottom) || 0;
        return Math.min(60, Math.max(4, Math.ceil(Math.max(fb + fpad + 2, 32) / 8)));
    }
    // The pad stretches to fill its card, so scrollHeight can't shrink
    // below the box. Union of children rects = natural content height,
    // plus the handle bar above the pad.
    const pr = pad.getBoundingClientRect();
    let bottom = 0;
    for (const child of pad.children) {
        const mb = parseFloat(getComputedStyle(child).marginBottom) || 0;
        const plot = child.querySelector && (child.querySelector('.metric-plot')
            || child.querySelector('.chart-box'));
        if (plot) {
            // Chart bodies stretch to their card, so their rect measures
            // yesterday's size — demand = the CSS min-height floor instead.
            // Otherwise a grown card can never shrink (rect ratchet).
            // LEGEND-COMPACT (user 2026-10-10: "the values under the graphs
            // for memory and mtp acceptance are outside of the boxes"):
            // the metric floor ignored the legend entirely — uPlot renders
            // it below the canvas INSIDE the host, so every legend row
            // spilled past the card border. Demand = floor + the legend's
            // visible height (hidden rows from applyCardLegendCompact
            // measure 0, so the compact MTP card asks for exactly two rows).
            const lg = plot.parentElement.querySelector('.u-legend');
            const lgH = (lg && lg.childElementCount)
                ? Math.ceil(lg.getBoundingClientRect().height) || 0 : 0;
            const floor = plot.classList.contains('metric-plot') ? 96 + lgH
                : Math.max(210, parseFloat(getComputedStyle(plot).minHeight) || 210)
                  + (lg ? 20 : 0);
            bottom = Math.max(bottom, child.getBoundingClientRect().top - pr.top + floor);
            continue;
        }
        const r = child.getBoundingClientRect();
        // getBoundingClientRect ignores margins; the next child starts
        // below them, so rect.bottom alone undercounts every stacked row
        if (r.height > 0) bottom = Math.max(bottom, r.bottom - pr.top + pad.scrollTop + mb);
    }
    const padBottom = parseFloat(getComputedStyle(pad).paddingBottom) || 0;
    // BOARD-GAP: view mode shrinks every item box by --board-gap
    // (uplift.css), so the cell must hold content + gap.
    const gap = parseFloat(getComputedStyle(el).getPropertyValue('--board-gap')) || 0;
    // +2: minimum slack so a row sized exactly to content still paints
    // its bottom border inside the box (GridStack margins live outside
    // the content box). (S1 2026-09-19: was +8 — one full cell of dead
    // band under every row; the user wants rows to butt together.)
    const px = Math.max(bottom + padBottom + 2 + gap, 32);
    // cellHeight is 8px; clamp guards runaway canvas growth
    return Math.min(60, Math.max(4, Math.ceil(px / 8)));
}
function _rowAlign() {
    if (!dashGrid || dashApplying || dashEditing || !boardVisible()) return;
    // BANDS = connected components of (|Δy| ≤ ROW_TOLERANCE AND horizontal
    // overlap), not exact-y groups. Exact-y grouping broke with 2D packing:
    // two INDEPENDENT columns (stat tiles left, chart-mem right) land on
    // the same dropped y and fused into one rigid band — the tiles grew to
    // chart height (stretched cards with dead space, user 2026-09-29 "the
    // layout still breaks"). Real row-mates overlap or sit within the drift
    // tolerance while packing; pure tiling neighbours keep their own row.
    const cand = [];
    for (const b of upLayout.blocks) {
        const el = _blockEl(b.id);
        if (!el) {
            // Gated card (temperature/power) still being created: its DOM
            // arrives a poll later, but its SLOT is already promised by the
            // layout — reserve the rect. Without this the repack happily
            // packed the stat-tile row into the pending card's empty cells
            // at boot, and when the card materialised it landed ON TOP of
            // them — same band y, so the rigid band could never separate
            // them (user 2026-09-29: "they disappear / layout breaks after
            // refresh"). Parked cards are NOT reserved (skip below).
            cand.push(b);
            continue;
        }
        if (el.classList.contains('card-parked')) continue;
        cand.push(b);
    }
    cand.sort((a, z) => a.y - z.y || a.x - z.x);
    const bands = [];                         // [{y, members, h}]
    // ROWBAND-1 (user 2026-10-02): a candidate whose RECTANGLE collides
    // with an existing member is never a row-mate — true row-mates tile
    // horizontally, so |Δy| ≤ 2 plus a rect hit means two DIFFERENT rows
    // ended up stacked (the late-reveal pile-up: parked gated cards are
    // not reserved, the tile row packs UP into their promised slot — by
    // design, so an absent macmon leaves no dead band — the probe then
    // places power/temp at the contract y, and the near-miss y fused the
    // gated row and the tile row into ONE rigid band: the cards rendered
    // literally on top of each other). Reject the merge and let packRows
    // drop the later band to the first clear y instead — everything below
    // reflows straight down, x never moves.
    const rectsTouch = (m, b) =>
        m.x < b.x + b.w && b.x < m.x + m.w &&
        b.y < m.y + (m.h || 1) && m.y < b.y + (b.h || 1);
    for (const b of cand) {
        let idx = -1;
        for (let i = 0; i < bands.length && idx < 0; i++) {
            const band = bands[i];
            if (b.y - band.y > 2) continue;   // ROW_TOLERANCE (uplift_layout)
            if (band.members.some(m => rectsTouch(m, b))) continue;  // stacked rows, not mates
            const xov = band.members.some(m => m.x < b.x + b.w && b.x < m.x + m.w);
            const w = band.members.reduce((s, m) => s + m.w, 0) + b.w;
            if (xov || w <= 24) idx = i;      // overlap = row-mates in a fight;
        }                                       // side-by-side = one aligned row
        if (idx < 0) { bands.push({ y: b.y, members: [], h: 0 }); idx = bands.length - 1; }
        bands[idx].members.push(b);
    }
    for (const band of bands) {
        let h = 0;
        for (const m of band.members) {
            const el = _blockEl(m.id);
            // LAYOUT-SNAP (user 2026-09-29): every card hugs MEASURED
            // content — the saved h is no longer a floor. The old grow-only
            // ratchet (max(saved, demand)) plus kept gaps is what left
            // "lots of free space between the cards vertically".
            h = Math.max(h, el ? _neededUnits(el) : m.h);
        }
        band.h = h;
    }
    bands.sort((a, z) => a.y - z.y);
    // 2D DROP-PACK (user 2026-09-29: "adding the temperature/power graphs
    // still breaks the layout after reload"). The old engine advanced ONE
    // global cursor per band, which is only correct while every band spans
    // the full 24 columns: a single partial-width band (a dropped top-right
    // metric card) made EVERY band below wait for the tallest neighbour —
    // a staircase of half-empty rows. UPL.packRows drops each band to the
    // lowest y that clears only what it actually overlaps; x is never
    // touched, full-width bands still butt together, and a settled board
    // repacks to itself (idempotent Reset). Gap snapping preserved.
    const plan = UPL.packRows(bands);
    let changed = false;
    dashApplying = true;
    try {
        for (const { members, y, h } of plan) {
            for (const m of members) {
                if (m.y !== y || m.h !== h) { m.y = y; m.h = h; changed = true; }
                const el = _blockEl(m.id);
                const n = el?.gridstackNode;
                // F-036: same 1-col clamp as apply — never write 24-col
                // x/w at the narrow breakpoint or cards overflow again.
                const narrow = dashGrid.getColumn() === 1;
                const px = narrow ? 0 : m.x, pw = narrow ? 1 : m.w;
                if (n && (n.x !== px || n.y !== m.y || n.w !== pw || n.h !== m.h)) {
                    n.x = px; n.y = m.y; n.w = pw; n.h = m.h;
                    dashGrid._writePosAttr(el, n);
                }
            }
        }
        if (changed) dashGrid._updateContainerHeight();
    } finally {
        dashApplying = false;
    }
    if (changed) CH.resizeCharts();
    else CH.fitAllMetricPlots();   // row grew/shrank: hand the delta to the charts
    // Rows are only measurable once cards are placed (parked rows have
    // clientWidth 0): re-evaluate chip fit after every settle pass (the
    // render is idempotent — rows that already fit or stay collapsed are
    // untouched, so this cannot feed the ResizeObserver loop).
    CH.renderCardTsRows();
}

/* Card content grows after first paint (charts render, feeds fill).
   Debounced so a burst of polling updates triggers one align pass. */
function refitUpliftBlocks() {
    if (!dashGrid || !boardVisible() || dashApplying) return;
    if (!dashRefitFrame) {
        dashRefitFrame = requestAnimationFrame(() => { dashRefitFrame = 0; _rowAlign(); });
    }
    clearTimeout(dashRefitTimer);
    dashRefitTimer = setTimeout(_rowAlign, 400);
}

function _parkCard(el) {
    dashGrid.removeWidget(el, false, false);
    el.classList.add('card-parked');
}
/* U24: true while a block is a gated metric card whose data has never been
   seen this session (macmon absent) — the layout engine keeps it hidden. */
function _gateStillHidden(id) {
    const key = C.blockMetricKey && C.blockMetricKey(id);
    if (!key || !CH.gatedSeen) return false;
    const def = (C.EXPLORE_METRICS || []).find(d => d.key === key);
    return !!(def && def.gated && !CH.gatedSeen(key));
}
function _placeCard(id, pos, h) {
    const el = _blockEl(id);
    if (!el || el.gridstackNode) return null;
    el.classList.remove('card-parked');
    if (CH && CH.ensureMetricPlot) CH.ensureMetricPlot(id);
    dashGrid.makeWidget(el, { id, x: pos.x, y: pos.y, w: pos.w, h: h || 1, minW: UPL.minWFor(id) });
    if (!dashPlacedIds.includes(id)) dashPlacedIds = [...dashPlacedIds, id];
    return el;
}
function applyUpliftLayout(saved) {
    if (!dashGrid || !UPL) return;
    upLayout = UPL.normalizeLayout(saved && saved.blocks
        ? { width: saved.width, blocks: saved.blocks } : saved);
    dashGrid.setAnimation(false);
    dashGrid.getGridItems().forEach(item => _parkCard(item));
    dashPlacedIds = [];
    // Freeform (float: true): exact saved cell per block, no compaction.
    // Widgets get their REAL h up front (from the layout) — the earlier
    // scatter came from h:1 cards growing via resizeToContent and colliding
    // with the row below, which made GridStack push them away. With honest
    // initial geometry nothing overlaps, so nothing moves. refitUpliftBlocks
    // then corrects heights to content; in float mode a growing card only
    // takes empty space below itself.
    dashApplying = true;
    try {
        upLayout.blocks.forEach(block => {
            const el = _blockEl(block.id);
            if (!el) return;
            // U24: a gated card whose data has NOT been seen keeps its
            // hidden flag through a board (re)apply — its slot is reserved
            // in the contract, the packer skips parked cards, so absent
            // macmon leaves no dead band. Once the probe has seen samples,
            // apply places it like any other block. Every other parked
            // card un-parks here as before (Reset must restore the board).
            if (el.classList.contains('card-parked') && _gateStillHidden(block.id))
                return;
            el.classList.remove('card-parked');   // un-park before placement
            if (CH && CH.ensureMetricPlot) CH.ensureMetricPlot(block.id);
            if (!el.gridstackNode) {
                dashGrid.makeWidget(el, { id: block.id, x: block.x, y: block.y, w: block.w, h: block.h, minW: UPL.minWFor(block.id) });
            }
            // Teleport: freeform collision resolution pushes overlaps to
            // new cells — which is exactly the "snaps to weird places"
            // users saw on re-apply. Positions in a saved layout are
            // trusted as-is; assign the node and redraw its box.
            const n = el.gridstackNode;
            // F-036: at the c=1 breakpoint a saved 24-col w means N× the
            // viewport width — clamp to the single column. The 24-col
            // geometry stays untouched in upLayout, so wide viewports
            // restore the user's exact layout.
            const narrow = dashGrid.getColumn() === 1;
            n.x = narrow ? 0 : block.x; n.y = block.y;
            n.w = narrow ? 1 : block.w; n.h = block.h;
            dashGrid._writePosAttr(el, n);   // this build's DOM-position writer
            if (!dashPlacedIds.includes(block.id)) dashPlacedIds.push(block.id);
        });
        dashGrid._updateContainerHeight();
    } finally {
        dashApplying = false;
    }
    dashGrid.setAnimation(true);
    applyWidth();
    renderTray();
    refitUpliftBlocks();   // aligns row heights once content is measurable
}
function collectUpliftLayout() {
    // NOT dashGrid.save(): this GridStack build's saveRemoveDefaults pass
    // deletes `w` whenever w === minW (and `h` when h === minH or 1) — our
    // stat tiles have minW 4 and default w 4, so save() returned
    // {w: undefined} for them and the normaliser's fallback silently
    // widened them to 24. Saving an untouched board "broke" it. Read the
    // live engine nodes instead — x/y/w/h are always present there.
    const blocks = dashGrid.engine.nodes
        .filter(n => n.el && n.el.dataset.block)
        .map(n => ({ id: n.el.dataset.block, x: n.x, y: n.y, w: n.w, h: n.h }));
    return UPL.normalizeLayout({ version: 1, width: dashDraft?.width ?? upLayout.width, blocks });
}
// TRAY-1: geometry of cards removed this edit session, keyed by block id.
// Re-adding must not exceed the width/height the card had when it left the
// board (a removed full-width card must not come back as a half-width one),
// but the live drop spot caps it — LAYOUT-SNAP lets cards land in narrower
// gaps, and then the gap wins. x/y always come from the drop.
const _trayGeo = new Map();
/* LAYOUT-SNAP (user 2026-09-29): the drop placeholder used to inherit the
   tray pill's fixed gs-w=12/gs-h=1 stub — an 8px-tall half-width dashed
   frame with no relation to the card ("placeholder has no real size").
   Pills now ship the card's real geometry through data-gs-widget, GridStack's
   native sidebar-drag contract: dropover parses it, nodeBoundFix clamps to
   minW, and every hover shows the card's true w×h. removeCard-stashed geo
   (TRAY-1) is the cap. */
function _pillGeo(id) {
    const geo = _trayGeo.get(id);
    if (geo) return { w: geo.w, h: geo.h };
    const def = UPL.defaultLayout().blocks.find(b => b.id === id);
    const hMin = String(id).startsWith('met-') ? 20 : 1;
    return { w: def ? def.w : 12, h: Math.max(def ? def.h : 20, hMin) };
}
/* True when the rect hits no real card. isAreaEmpty can't be used while a
   drag is in flight: the placeholder IS an engine node and collides with
   itself, which would shrink every preview to minW. */
function _freeOf(exclude, x, y, w, h) {
    const rect = { x, y, w, h };
    return !dashGrid.engine.nodes.some(m => m !== exclude && GridStack.Utils.isIntercepted(rect, m));
}
/* Live-fit + preview while an external tray drag is over the board.
   The placeholder node is GridStack's temp external node (never a real
   card), so narrowing it is always safe: take the widest collision-free
   width at/below the card width, down to the card's minW — a card snaps
   into gaps narrower than its preset instead of shoving neighbours.
   _orig is pinned too, else the next dragmove restores the wide w. Also
   paints a clone of the real card inside the frame so it shows content. */
let _previewId = null;
function _fitDropPreview() {
    const ph = dashGrid && dashGrid._placeholder;
    const n = ph && ph.gridstackNode;
    if (!n || !n._isExternal || !n.id) return;
    const id = String(n.id);
    if (!UPL.BLOCK_IDS.includes(id)) return;
    const geo = _pillGeo(id);
    const minW = UPL.minWFor(id);
    const h = Math.max(1, geo.h);
    let w = Math.min(geo.w, UPL.COLUMNS - n.x);
    while (w > minW && !_freeOf(n, n.x, n.y, w, h)) w--;
    if (n.w !== w || n.h !== h) {
        n.w = w; n.h = h;
        if (n._orig) { n._orig.w = w; n._orig.h = h; }
        delete n._lastTried;
        dashGrid._writePosAttr(ph, n);
        dashGrid._updateContainerHeight();
    }
    if (_previewId !== id) {
        const box = ph.querySelector('.placeholder-content');
        if (box) {
            box.textContent = '';
            const frame = _blockEl(id)?.querySelector('.card-frame');
            if (frame) {
                const copy = frame.cloneNode(true);
                copy.removeAttribute('id');
                copy.querySelectorAll('[id]').forEach(c => c.removeAttribute('id'));
                // .card rides along so the board's `main.grid-stack .card …`
                // header/padding rules style the clone like the real card.
                copy.classList.add('card', 'placeholder-preview');
                box.append(copy);
            }
        }
        _previewId = id;
    }
}
/* LAYOUT-SNAP: setupDragIn options shared by boot + renderTray rebinding.
   The drag callback fires on every mouse-move of a tray drag (GridStack's
   native sidebar hook) — that's where the live placeholder fit runs; the
   grid 'drag' event never fires for external drags. */
function _dragInOpts() {
    return {
        appendTo: 'body', helper: 'clone',
        drag: () => { if (dashEditing && !dashApplying) _fitDropPreview(); },
    };
}
/* LAYOUT-SNAP: gravity pass — every card slides straight up until it hits
   another card or the board top (x never changes, rows never reflow
   sideways). Closes the dead vertical bands float mode leaves behind after
   drops/removals — cards "snap together". Mirrors y into upLayout so the
   watchdog and saves agree with what's on screen. */
function _snapUp() {
    if (!dashGrid) return;
    const nodes = dashGrid.engine.nodes
        .filter(n => n.el && n.el.dataset.block)
        .sort((a, b) => (a.y - b.y) || (a.x - b.x));
    let moved = false;
    for (const n of nodes) {
        const y0 = n.y;
        while (n.y > 0 && _freeOf(n, n.x, n.y - 1, n.w, n.h)) n.y--;
        if (n.y !== y0) { n._dirty = true; moved = true; }
        const b = upLayout.blocks.find(bb => bb.id === n.el.dataset.block);
        if (b && b.y !== n.y) { b.y = n.y; moved = true; }
    }
    nodes.forEach(n => dashGrid._writePosAttr(n.el, n));
    dashGrid._updateContainerHeight();
    if (moved) dashGrid.engine.saveInitial();
    return moved;
}
function _onTrayDrop(node) {
    if (!dashGrid || !UPL || !node?.el) return;
    const id = node.el.dataset.block;
    // The dropped element is GridStack's clone of the tray pill.
    dashGrid.removeWidget(node.el, true, false);
    if (!UPL.BLOCK_IDS.includes(id) || !dashEditing) return;
    _previewId = null;   // LAYOUT-SNAP: next drag rebuilds the preview
    const geo = _trayGeo.get(id);
    _trayGeo.delete(id);
    // TRAY-1 cap + LAYOUT-SNAP: never wider than the card's stored width,
    // and the fitted placeholder (live gap) has final say when it's narrow.
    const w = geo ? Math.min(geo.w, node.w) : node.w;
    const h = geo ? geo.h : (node.h || undefined);
    _placeCard(id, { x: node.x, y: node.y, w }, h);
    // REGISTER the drop in the layout contract (user 2026-09-29 "the graphs
    // disappear"): _rowAlign plans rows from upLayout.blocks and the
    // watchdog snaps nodes back to it — a card that lives only in the
    // engine is invisible to both, so the next repack packed other rows
    // right over it. Tray cards were never written back until Save read
    // the engine (collectUpliftLayout), so any refit in between broke it.
    const rec = upLayout.blocks.find(b => b.id === id);
    const geoRec = { id, x: node.x, y: node.y, w, h: h || node.h || 10 };
    if (rec) Object.assign(rec, geoRec); else upLayout.blocks.push(geoRec);
    renderTray();   // F-035: the pill must leave the tray once its block is back
    _snapUp();      // LAYOUT-SNAP: close the gap the drop opened below it
    refitUpliftBlocks();
}
function removeCard(id) {
    const el = _blockEl(id);
    if (!dashGrid || !dashEditing || !el?.gridstackNode) return;
    _trayGeo.set(id, { w: el.gridstackNode.w, h: el.gridstackNode.h });
    _parkCard(el);
    dashPlacedIds = dashPlacedIds.filter(p => p !== id);
    // LAYOUT-SNAP: the gap a removed card leaves is NOT the user's gap —
    // everything under it snaps up.
    _snapUp();
    renderTray();
}

/* ---- tray: draggable pills for blocks not on the board ---- */
function blockLabel(id) {
    const span = _blockEl(id)?.querySelector('.card-handle span[data-i18n], .card-handle span:not(.hatch)');
    if (span) return span.textContent;
    // Gated metric cards never got a parked DOM stand-in (absence stays
    // silent), so derive their tray label from the catalogue + locale.
    const key = C.blockMetricKey && C.blockMetricKey(id);
    if (key) {
        const def = (C.EXPLORE_METRICS || []).find(d => d.key === key);
        const tk = (def && def.titleKey) || key;
        const lbl = t('uplift.metric.' + tk);
        return (lbl && lbl !== 'uplift.metric.' + tk) ? lbl : tk;
    }
    return id;
}
function renderTray() {
    const tray = $('layout-tray');
    if (!tray) return;
    tray.querySelectorAll('.dash-tray-pill').forEach(p => p.remove());
    const hint = tray.querySelector('.lt-hint'), label = tray.querySelector('.lt-label');
    for (const id of UPL.BLOCK_IDS) {
        if (dashPlacedIds.includes(id)) continue;
        // U24: a gated card whose data has never been seen stays silent in
        // the tray too — no half-truth "power draw" pill on a machine
        // without macmon. Once the probe has seen samples the pill appears
        // for boards that carry no slot for it (custom layouts).
        const gateKey = C.blockMetricKey(id);
        if (gateKey && CH.gatedSeen && !CH.gatedSeen(gateKey)) {
            const gdef = (C.EXPLORE_METRICS || []).find(d => d.key === gateKey);
            if (gdef && gdef.gated) continue;
        }
        const pill = document.createElement('div');
        pill.className = 'dash-tray-pill grid-stack-item';
        // LAYOUT-SNAP: real card geometry rides along in GridStack's native
        // sidebar attribute; the gs-* attrs are only the no-JS fallback.
        const g = _pillGeo(id);
        pill.setAttribute('gs-w', String(g.w)); pill.setAttribute('gs-h', '1');
        pill.setAttribute('gs-min-w', String(UPL.minWFor(id)));
        pill.setAttribute('data-gs-widget', JSON.stringify({ id, w: g.w, h: g.h }));
        pill.dataset.block = id;
        const inner = document.createElement('div');
        inner.className = 'grid-stack-item-content dash-tray-pill-content';
        const gripMark = document.createElement('span'); gripMark.className = 'hatch'; gripMark.dataset.icon = 'grip';
        const text = document.createElement('span'); text.textContent = blockLabel(id);
        inner.append(gripMark, text);
        pill.append(inner);
        tray.append(pill);   // pills after label/empty; hint sits last via CSS order
    }
    const empty = UPL.BLOCK_IDS.every(id => dashPlacedIds.includes(id));
    tray.querySelector('.lt-empty').hidden = !empty;
    // F-035b: setupDragIn binds ONCE to elements matching at call time (grid
    // init, line ~414) — pills created now would never be draggable, so
    // tray-restore was silently dead on every fresh page. Re-run it per
    // render; GridStack skips already-bound pills (isDraggable guard).
    GridStack.setupDragIn('.dash-tray-pill', _dragInOpts());
    void label;
}

/* ---- width presets (classic's max-w ladder, tokenised for our CSS) ---- */
function applyWidth() {
    document.documentElement.dataset.layoutWidth =
        UPL.widthClass(dashEditing && dashDraft ? dashDraft.width : upLayout.width);
}
function renderWidthSeg() {
    const seg = $('lt-widths');
    if (!seg) return;
    if (!seg.childElementCount) {
        for (const id of UPL.WIDTH_IDS) {
            const b = document.createElement('button');
            b.type = 'button'; b.dataset.width = id;
            b.textContent = C.tf(`uplift.layout.width_${id}`, id);
            b.onclick = () => {
                if (!dashEditing) return;
                dashDraft.width = id;
                renderWidthSeg(); applyWidth();
                requestAnimationFrame(() => { dashGrid?.onResize(); refitUpliftBlocks(); CH.resizeCharts(); });
            };
            seg.append(b);
        }
    }
    // U40 fix: the build-guard used to `return` outright, so the highlight
    // never followed the selection — 1280px stayed lit while 1440px applied.
    const active = dashEditing && dashDraft ? dashDraft.width : upLayout.width;
    seg.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.width === active));
}

/* ---- edit mode lifecycle (classic parity) ---- */
function _afterLayoutChange() {
    requestAnimationFrame(() => { dashGrid?.onResize(); refitUpliftBlocks(); CH.resizeCharts(); });
}
function startDashEdit() {
    if (!dashGrid || !upLayout || dashEditing || $('btn-customize').disabled) return;
    dashDraft = { width: upLayout.width };
    // DROP-REGISTRATION (2026-09-29): tray drops write into upLayout.blocks
    // so the row planner sees them — Cancel must therefore restore the
    // pre-edit contract, exactly like it reverts removed cards.
    dashPreEdit = JSON.parse(JSON.stringify(upLayout));
    $('lt-error').hidden = true;
    dashEditing = true;
    document.body.classList.add('layout-editing');
    $('btn-customize').hidden = true;
    $('layout-toolbar').hidden = false;
    $('layout-tray').hidden = false;
    dashGrid.enable();
    renderWidthSeg(); renderTray();
    _afterLayoutChange();
}
function cancelDashEdit() {
    if (!dashEditing) return;
    dashEditing = false; dashDraft = null;
    // DROP-REGISTRATION: restore the pre-edit contract (drops/re-adds made
    // this session wrote into upLayout.blocks; applyUpliftLayout below
    // would otherwise resurrect them).
    if (dashPreEdit) upLayout = dashPreEdit;
    dashPreEdit = null;
    $('lt-error').hidden = true;
    document.body.classList.remove('layout-editing');
    $('btn-customize').hidden = false;
    $('layout-toolbar').hidden = true;
    $('layout-tray').hidden = true;
    if (dashGrid) { dashGrid.disable(); applyUpliftLayout(upLayout); }
    _afterLayoutChange();
}
function resetDashLayout() {
    if (!dashEditing || !UPL) return;
    dashDraft.width = 'default';
    // STATUS-SPLIT: Reset restores the board of the VIEW the user is editing,
    // never the other one.
    applyUpliftLayout(UPL.defaultLayoutFor(appliedBoardView));
    renderWidthSeg();
    _afterLayoutChange();
}
function saveDashLayout() {
    if (!dashGrid || !dashEditing || dashSaving) return;
    const next = collectUpliftLayout();
    dashSaving = true;
    $('lt-error').hidden = true;
    try {
        persistBoardLayout(next);
        C.saveLayout(localStorage, layout);
        upLayout = next;
        dashEditing = false; dashDraft = null;
        document.body.classList.remove('layout-editing');
        $('btn-customize').hidden = false;
        $('layout-toolbar').hidden = true;
        $('layout-tray').hidden = true;
        dashGrid.disable();
        _afterLayoutChange();
    } catch (err) {
        console.error('Failed to save layout:', err);
        const e = $('lt-error');
        e.textContent = C.t('uplift.layout.save_failed'); e.hidden = false;
    } finally {
        dashSaving = false;
    }
}
$('btn-customize').onclick = startDashEdit;
$('lt-cancel').onclick = cancelDashEdit;
$('lt-save').onclick = saveDashLayout;
$('lt-reset').onclick = resetDashLayout;
for (const card of cards) {
    card.querySelector('.card-remove').onclick = () => removeCard(card.dataset.block);
}

/* ---- settings popover (window / interval / hide-debug / reset) ---- */
function fillSelect(sel, options, value) {
    sel.innerHTML = '';
    for (const [v, label] of options) {
        const o = document.createElement('option');
        o.value = v; o.textContent = label;
        if (String(v) === String(value)) o.selected = true;
        sel.append(o);
    }
}
function fillIntervalSelect() {
    fillSelect($('opt-interval'), C.LAYOUT_INTERVALS.map(ms => [ms, `${ms / 1000} s`]), layout.intervalMs);
}
fillIntervalSelect();
$('opt-interval').onchange = e => { layout.intervalMs = Number(e.target.value); C.saveLayout(localStorage, layout); restartPolling(); };
$('opt-hide-debug').checked = layout.logsHideDebug;
$('opt-hide-debug').onchange = e => { layout.logsHideDebug = e.target.checked; C.saveLayout(localStorage, layout); };
$('opt-live-feed').checked = layout.liveFeed;
$('opt-live-feed').onchange = e => {
    layout.liveFeed = e.target.checked; C.saveLayout(localStorage, layout);
    const LF = window.Uplift.livefeed;
    if (layout.liveFeed) {
        // re-arm the feed disable() latched, then the same source choice
        // as boot: the stream (its first frame replays the ring), or the
        // one-shot snapshot when EventSource is missing
        LF.enable();
        if (window.EventSource) LF.connect(); else LF.probe(fetchJson);
    }
    else { LF.disable(); }
    CH.redrawCharts(); CH.drawAllMetricCharts();
};
// SMOOTH-1: Throughput smoothing select (static options in index.html).
// Display rule only — no refetch; setTpsSmooth saves + redraws columns.
$('opt-tps-smooth').value = String(layout.tpsSmooth);
$('opt-tps-smooth').onchange = e => CH.setTpsSmooth(e.target.value);
/* Server-side retention (RL-0): reads/writes the uplift store, not localStorage. */
async function loadRetention() {
    try {
        const r = await fetchJson(`${API}/uplift/api/retention`);
        $('opt-retention-metrics').value = r.metrics_days;
        $('opt-retention-log').value = r.log_days;
        $('opt-retention-metrics').dataset.prev = r.metrics_days;
        $('opt-retention-log').dataset.prev = r.log_days;
    } catch (e) { /* endpoint absent on older servers — leave inputs blank */ }
}
async function saveRetention(which) {
    const m = $('opt-retention-metrics'), l = $('opt-retention-log');
    const body = which === 'm' ? { metrics_days: Number(m.value) } : { log_days: Number(l.value) };
    try {
        const r = await postJson(`${API}/uplift/api/retention`, body);
        m.value = r.metrics_days; l.value = r.log_days;
        m.dataset.prev = r.metrics_days; l.dataset.prev = r.log_days;
    } catch (e) { toast(C.tf('uplift.retention.fail', 'retention: ') + D.errText(e), 4000); loadRetention(); }
}
$('opt-retention-metrics').onchange = () => saveRetention('m');
$('opt-retention-log').onchange = () => saveRetention('l');
loadRetention();
$('btn-layout-reset').onclick = () => {
    // STATUS-SPLIT: this button is global (window, interval, smoothing AND the
    // board), and there are now two boards. A reset that silently cleared the
    // view the user is NOT looking at would eat work, so it says what goes.
    const ask = C.tf('uplift.layout.reset_both_confirm',
        'Reset both the Status and Detailed status dashboards to their default layout, including the chart window and poll interval?');
    if (window.confirm && !window.confirm(ask)) return;
    Object.assign(layout, C.LAYOUT_DEFAULTS);
    delete layout.boards; delete layout.boardsV1;
    appliedBoardView = statusBoardView(currentSub('status'));
    upLayout = currentBlockLayout(layout, appliedBoardView);
    persistBoardLayout(upLayout);
    layout.lastStatusView = appliedBoardView;
    C.saveLayout(localStorage, layout);
    if (dashGrid) applyUpliftLayout(upLayout);
    renderTray();
    CH.renderCardTsRows(true); CH.drawAllMetricCharts();
    fillIntervalSelect();
    $('opt-hide-debug').checked = layout.logsHideDebug;
    CH.markHistoryDirty();
    restartPolling();
    CH.resizeCharts();
};
$('btn-layout').onclick = e => {
    e.stopPropagation();
    $('layout-pop').hidden = !$('layout-pop').hidden;
};
document.addEventListener('click', e => {
    if (!$('layout-pop').hidden && !$('layout-pop').contains(e.target) && e.target !== $('btn-layout'))
        $('layout-pop').hidden = true;
});
/* Item 4 (user 2026-10-10): Escape must dismiss the settings surfaces that
   are NOT modal dialogs — the Layout popover first (outside-click already
   closed it; Escape is the keyboard twin of exactly that action), then
   dashboard EDIT mode (Escape = the toolbar's Cancel, the same
   frontmost-first order the global dialog handler uses). Same file already
   owns the dd-menu/theme-menu Escape listeners; the Request-feed popup IS
   a dialog overlay, so Escape there goes through the global handler in
   uplift_state.js + closeFeed. */
document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (!$('layout-pop').hidden) { $('layout-pop').hidden = true; return; }
    if (dashEditing) cancelDashEdit();
});

/* ---------------- animated counters (lightweight rAF tween) --------------- */
const counters = {};
/* SYNC-1 run 45 (upstream 25987f7e #5494): classic's Active Models footer
   carries a client-side 5-minute mean of the summed in-flight rates. Same
   rule mirrored here: sample per stats snapshot (only snapshots with
   traffic), keep a 5-min time window, average only the samples that had a
   positive value on that side. Painted in the Requests tile label, which is
   uplift's mirror of the classic Active/Waiting footer. */
const AVG5_WINDOW_MS = 5 * 60 * 1000;
const avg5Samples = [];
/* LOAD-4: html[data-load] 0..4 for skins = the busy share of recent time
   (C.loadAvg). Busy = a request in flight in the latest snapshot or tokens
   moving in the live columns. Nothing is stored; the old LOAD-1/LOAD-2
   peak keys are removed from localStorage once. The attribute is written
   only when it changes. */
const LOAD_SNAP_FRESH_MS = 12000;   // a dead poll must not pin the level on
const loadSnap = { active: 0, at: 0 };
let loadLive = false, loadState = null;
try {
    localStorage.removeItem('omlx-uplift-load-peak');
    localStorage.removeItem('omlx-uplift-load-peak-models');
} catch (_) { /* storage may be denied */ }
function setLoadLevel() {
    const now = Date.now();
    const active = now - loadSnap.at < LOAD_SNAP_FRESH_MS ? loadSnap.active : 0;
    loadState = C.loadAvg(loadState, active > 0 || loadLive, now);
    const de = document.documentElement;
    if (de.dataset.load !== String(loadState.level)) de.dataset.load = String(loadState.level);
}
// every stats snapshot: count the requests in flight
function updateLoadLevel(s) {
    loadSnap.active = C.activeRequests(s.models);
    loadSnap.at = Date.now();
    setLoadLevel();
}
/* SHORT-REQ-1 (user 2026-12-16): the in-flight lists ride a ~2 s stats
   snapshot, and a request that starts and ends between two snapshots never
   appears in them (measured: 0.4 s and 1.0 s requests were never seen; a
   2.4 s one once). The 2 Hz livefeed columns generation.tokens_s and
   prefill.tokens_s are event-fed by the request birth/cleanup hooks and
   count every token (measured: 5600 of 5600). While the stream is open,
   Avg 5m and data-load read those columns; the snapshot path stays as the
   fallback for a board without the stream. Window maths run on the server
   clock (livefeed.serverNow), never mixing clocks. */
const LIVE_GEN_KEY = 'generation.tokens_s';
const LIVE_BUSY_KEY = 'generation.busy_s';     // BUSY-1
const LIVE_PREFILL_BUSY_KEY = 'prefill.busy_s';
const LIVE_PREFILL_KEY = 'prefill.tokens_s';
const LOAD_SPAN_MS = 1500;      // last 3 live samples (C.liveRateNow)
function liveFeedOpen() {
    const LF = window.Uplift && window.Uplift.livefeed;
    return !!(LF && typeof LF.liveOpen === 'function' && LF.liveOpen());
}
function paintLiveRates() {
    if (!liveFeedOpen()) return false;
    const LF = window.Uplift.livefeed;
    const g = LF.liveCol(LIVE_GEN_KEY), p = LF.liveCol(LIVE_PREFILL_KEY);
    const now = LF.serverNow();
    // BUSY-1: tokens / busy seconds, generation and prefill alike (exact
    // for sub-window bursts); a server without a busy column keeps the
    // mean of window rates for that side
    const gb = LF.liveCol(LIVE_BUSY_KEY), pb = LF.liveCol(LIVE_PREFILL_BUSY_KEY);
    const avg5 = (col, bcol) => {
        const r = C.liveRateWhileBusy(col, bcol, AVG5_WINDOW_MS, now);
        return r !== null ? r : C.liveMeanNonZero(col, AVG5_WINDOW_MS, now);
    };
    const txt = avg5Label(avg5(g, gb), avg5(p, pb));
    const el = $('v-avg5m');
    if (el && el.textContent !== txt) el.textContent = txt;
    // LOAD-3: tokens moved in the last 1.5 s - catches a request that
    // starts and ends between two snapshots
    loadLive = C.liveRateNow(g, LOAD_SPAN_MS) > 0 || C.liveRateNow(p, LOAD_SPAN_MS) > 0;
    setLoadLevel();
    return true;
}
/* render(): the live columns when the stream is open, else the snapshot.
   The snapshot window keeps filling either way, so a stream drop hands
   over to a warm fallback. */
function paintRates(s) {
    const snapTxt = recordThroughputSample(s);
    if (!liveFeedOpen()) loadLive = false;
    updateLoadLevel(s);
    if (paintLiveRates()) return;
    $('v-avg5m').textContent = snapTxt;
}
if (window.Uplift.livefeed && window.Uplift.livefeed.onFrame)
    window.Uplift.livefeed.onFrame(paintLiveRates);
function avg5Label(g, p) {
    return C.tf('status.active_models.avg_window', 'Avg 5m') + ': '
        + (g > 0 ? g.toFixed(1) + ' '
            + C.tf('status.active_models.avg_gen', 'tok/s gen') : '—')
        + ' · '
        + (p > 0 ? p.toFixed(0) + ' '
            + C.tf('status.active_models.avg_prefill', 'tok/s prefill') : '—');
}
function recordThroughputSample(s) {
    let gen = 0, prefill = 0;
    for (const m of (s.models || [])) {
        for (const g of (m.generating || [])) gen += g.tps || 0;
        for (const p of (m.prefilling || [])) prefill += p.speed || 0;
    }
    const now = Date.now();
    if (gen > 0 || prefill > 0) avg5Samples.push({ t: now, gen, prefill });
    while (avg5Samples.length && avg5Samples[0].t < now - AVG5_WINDOW_MS) avg5Samples.shift();
    const avg = (key) => {
        const xs = avg5Samples.filter(x => x[key] > 0);
        return xs.length ? xs.reduce((a, x) => a + x[key], 0) / xs.length : 0;
    };
    return avg5Label(avg('gen'), avg('prefill'));
}
function counter(elId, format) {
    counters[elId] = { el: $(elId), format, value: null, raf: 0 };
}
/* INSTANT skips the tween: a value repainted every second would otherwise
   keep a 600 ms rAF animation running most of the time. */
function setCounter(elId, target, instant) {
    const c = counters[elId];
    if (!c) return;
    if (target === null) { cancelAnimationFrame(c.raf); c.el.textContent = '—'; c.value = null; return; }
    if (instant || c.value === null || motionOff() || c.value === target) {
        cancelAnimationFrame(c.raf);
        c.value = target;
        const txt = c.format(target);
        if (c.el.textContent !== txt) c.el.textContent = txt;
        return;
    }
    cancelAnimationFrame(c.raf);
    const from = c.value, start = performance.now(), dur = 600;
    const step = now => {
        const t = Math.min(1, (now - start) / dur);
        const eased = 1 - (1 - t) ** 3;               // easeOutCubic
        c.el.textContent = c.format(from + (target - from) * eased);
        if (t < 1) c.raf = requestAnimationFrame(step);
        else c.el.textContent = c.format(target);
    };
    c.value = target;
    c.raf = requestAnimationFrame(step);
}
counter('v-gentps',     v => v.toFixed(1));
counter('v-prefilltps', v => v.toFixed(0));
counter('v-requests',   v => C.fmtNumber(v));
// TOTAL TOKENS card: animated RAW numbers for in/out (owner 2026-11-22);
// the human-readable compact form rides the sub-line under each.
counter('v-tokens-in',  v => C.fmtNumber(v));
counter('v-tokens-out', v => C.fmtNumber(v));
counter('v-cacheeff',   v => v.toFixed(1) + '%');
counter('v-prompt-avg', v => C.fmtCompact(v));
counter('v-prompt-pct', v => C.fmtCompact(v));
counter('v-compl-avg',  v => C.fmtCompact(v));
counter('v-compl-pct',  v => C.fmtCompact(v));
counter('v-ttft',       v => C.fmtNumber(v));
counter('v-errrate',    v => v.toFixed(2) + '%');
counter('v-u-req',      v => C.fmtNumber(v));
counter('v-u-tok',      v => C.fmtCompact(v));
counter('v-u-prompt',   v => C.fmtCompact(v));
counter('v-u-compl',    v => C.fmtCompact(v));

/* ---- charts + timespans + metric cards: extracted to uplift_charts.js
   (PH2-1 stage 2); the window.Uplift.charts aliases live at the top. ---- */

/* ---- event feed / reactions: extracted to uplift_feed.js (PH2-1 stage 7);
   window.Uplift.feed aliases live at the top. ---- */

/* toast is shared: 40+ call sites here plus every extracted module's glue
   (modelmgr/gsys/usage/reqsearch/feed) resolve it through the glues below. */
/* ---------------- rendering ---------------- */
/* Generation and Prefill tiles: the big number is the CURRENT rate summed
   over every running request (generation.tokens_s / prefill.tokens_s, the
   same source as the header chip). Vanilla's avg_*_tps divide tokens by
   the SUM of each request's own duration, so with 4 parallel requests
   they read one request's speed, and they move only when a request
   finishes; they stay on the sub-line as the per-request average. Painted
   at 1 Hz from boot and on every stats snapshot. */
function rateSub(avg, digits, totalKey, totalFallback, total) {
    const bits = [];
    if (avg !== null && avg !== undefined)
        bits.push(C.tf('uplift.label.per_request', 'per request') + ' ' + avg.toFixed(digits));
    if (total !== null && total !== undefined)
        bits.push(C.tf(totalKey, totalFallback) + ' ' + C.fmtCompact(total));
    return bits.join(' · ');
}
function paintRateTiles() {
    const { inp, outp } = CH.liveTgs();
    setCounter('v-gentps', outp, true);
    setCounter('v-prefilltps', inp, true);
    const s = stats || {};
    const pairs = [['v-gen-sub', rateSub(s.genTps, 1, 'uplift.label.total_out', 'out', s.completionTokens)],
                   ['v-prefill-sub', rateSub(s.prefillTps, 0, 'uplift.label.total_in', 'in', s.promptTokens)]];
    for (const [id, txt] of pairs) {
        const el = $(id);
        if (el.textContent !== txt) el.textContent = txt;
    }
}
function render(s) {
    paintRateTiles();
    setCounter('v-requests', s.requests);
    setCounter('v-tokens-in', s.promptTokens);
    setCounter('v-tokens-out', s.completionTokens);
    $('v-tokens-in-c').textContent =
        s.promptTokens !== null ? C.fmtCompact(s.promptTokens) : '';
    $('v-tokens-out-c').textContent =
        s.completionTokens !== null ? C.fmtCompact(s.completionTokens) : '';
    setCounter('v-cacheeff', s.cacheEfficiency);
    // U27: all-time served count from the slow 30 s scope=alltime poll
    // (session-scope /admin/api/stats never carries it — see ticket verdict).
    // STATS-SSE: the stream's 'sa' field paints the same node (paintAlltimeSub).
    paintAlltimeSub();
    $('chip-uptime').textContent = C.tf('uplift.chip.uptime', 'up {duration}', { duration: C.fmtDuration(s.uptime) });
    // Exact current counts (owner 2026-12-15); the old 12-snapshot mean
    // took ~24 s to show one new request.
    $('v-active2').textContent = s.active !== null ? String(s.active) : '—';
    $('v-waiting2').textContent = s.waiting !== null ? String(s.waiting) : '—';
    paintRates(s);

    const dot = $('status-dot');
    dot.classList.toggle('bad', s.pressure === 'hard');

    const mem = $('meter-cache');
    // The bar under hit efficiency shows the hit efficiency itself (user
    // 2026-09-26: it was decorative-empty). warn/bad classes stay on the
    // memory-pressure thresholds they always used.
    mem.firstElementChild.style.width =
        s.cacheEfficiency != null ? Math.max(0, Math.min(100, s.cacheEfficiency)) + '%' : '0%';
    mem.classList.toggle('warn', s.memPercent !== null && s.memPercent >= 70);
    mem.classList.toggle('bad', s.memPercent !== null && s.memPercent >= 90);
    // U29: RAM (hot) cache size + free. U39: the disk half was dropped when
    // it counted only loaded models' blocks (a lie vs what's on disk). Now
    // re-added (user 2026-10-27) from the classic runtime_cache totals that
    // ride every stats poll — the SAME figures classic's own cache gauge
    // plots; the SSD note states what the number covers.
    // Free = budget − used; an unlimited/absent budget honestly shows
    // no free figure.
    const cacheSegs = [];
    if (s.hotCacheBytes !== null) {
        cacheSegs.push(`RAM ${C.fmtBytes(s.hotCacheBytes)}${s.hotCacheMaxBytes ? ' · ' + C.tf('uplift.label.free', 'free') + ' ' + C.fmtBytes(Math.max(0, s.hotCacheMaxBytes - s.hotCacheBytes)) : ''}`);
    }
    if (s.ssdUnavailable) {
        // classic's ssd_cache_unavailable banner, compact form: a size of
        // 0 is not an empty cache here, it is NO cache — say so
        cacheSegs.push(`SSD ${C.tf('uplift.card.cache.ssd_off', 'off')}`);
    } else if (s.ssdCacheBytes !== null) {
        cacheSegs.push(`SSD ${C.fmtBytes(s.ssdCacheBytes)}${s.ssdCacheMaxBytes ? ' · ' + C.tf('uplift.label.free', 'free') + ' ' + C.fmtBytes(Math.max(0, s.ssdCacheMaxBytes - s.ssdCacheBytes)) : ''}`);
    }
    const csub = $('cache-sub');
    csub.textContent = cacheSegs.join(' · ');
    csub.classList.toggle('warn', s.ssdUnavailable === true);
    // disclosure stays with the figure it qualifies (the tooltip is the
    // card's only free word budget; the RAM half needs none — it is exact)
    csub.title = s.ssdUnavailable
        ? C.tf('status.runtime_cache.ssd_unavailable',
               'SSD cache is off because {path} was not available when the '
             + 'server started. Restart the server after reconnecting the drive.',
               {path: s.ssdCacheDir || '—'})
        : (s.ssdCacheBytes !== null ? C.t('uplift.card.cache.ssd_note') : '');
    // #mem-label is owned by uplift_charts.js (renderMemLabel): the card
    // header shows the three absolute GiB figures the chart plots
    // (omlx memory / settings ceiling / iogpu wired limit), not the old
    // "XX% ok" percent-pressure readout (user 2026-10-02).

    renderLive(s);
    renderRequestStats(s);

    CH.pushStatusSample(s);   // buffers + redraw (uplift_charts.js)
}

/* IN-FLIGHT card (redesign): every loaded model gets a header line; each
   request gets ONE indented line that persists until page refresh — rows
   are reused across polls, never rebuilt, and keep their last data with a
   terminal badge (DONE/ABORTED/REFUSED) when the request leaves. Queued
   requests collapse into one expandable summary line per model whose child
   lines exist only while waiting. Clicking a request line opens INSPECT;
   ABORT sits at the line end (and in the inspector). */
// Terminal lines kept per model. 50 was a DOM cap that read as litter:
// an idle model kept its whole request history as DONE rows (user: "idle
// slots show DONE and accumulate"). 5 recent outcomes answer the only
// question a DONE row answers ("what just finished?"); older ones are
// dropped (never deleted elsewhere — the full record lives in the feed).
const IF_MAX_TERMINAL = 5;
/* ISSUE-4 (DONE rows on refresh): the ring buffer replay used to create a
   DONE line for every history row the server still remembers, so a page
   load painted 5 finished requests nobody watched and (worse) the newest
   of them looked live. Only requests THIS session saw arrive (a slot was
   created while they were queued/prefilling/generating) may end as DONE. */
const ifSawLive = new Set();     // rids observed active this page session
let ifSeq = 0;                   // ISSUE-5: monotonic birth order — a row's
                                 // place in the card is fixed at creation and
                                 // never changes when neighbours land/prune

function ifTerminal(rid) {
    const fr = S.reqFeedRows.get(rid);
    if (!fr) return null;
    const fin = String(fr.finish || '');
    if (fr.state === 'complete') return /abort/i.test(fin) ? 'aborted' : 'done';
    if (fr.state === 'error') {
        if (fr.errorCode) return 'refused';         // memory-guard refusal
        if (/abort/i.test(fin)) return 'aborted';
        return 'error';
    }
    return null;                                    // queued/generating = live
}

const IF_LINGER_MS = 5000;   // BUG-2 (user: "~5s"): how long a landed row stays readable
/* BUG-2: rids whose DONE row already left the card. The /requests poll
   replays them forever and the feed loop would re-create + re-land a fresh
   slot on every tick (row "never disappears, comes back"). Evicted = gone
   for the session. Bounded set (session-long idle pages don't grow it). */
const ifEvicted = new Set();
function ifMarkEvicted(rid) {
    ifEvicted.add(rid);
    if (ifEvicted.size > 500) ifEvicted.delete(ifEvicted.values().next().value);
}
/* U16-rework (user): the SPECPREFILL marker must sit on the REQUEST that is
   speculatively prefilling, not on the model header just because the setting
   is on. The engine reports the real per-request phase in the prefill
   tracker (specprefill_scoring/_sparse/_system — scheduler.py, draft.py),
   so the badge keys off the row's phase:
     scoring  -> SCORING        (draft scores token importance)
     sparse/system -> SPECPREFILL (target prefills the selected subset)
   DFlash decode speculation has no per-request row upstream — mirrored as
   the classic dashboard's model-level sub-row instead (same fields, same
   strings via the merged catalog). */
function ifPhaseBadge(p) {
    // 'Scoring'/'Specprefilling' are pseudo-states: badge class stays
    // Prefilling (same pulse), only the label changes.
    const ph = p.phase || '';
    if (ph === 'specprefill_scoring' || ph === 'specprefill_selected')
        return { state: 'prefilling', cls: 'Prefilling', key: 'uplift.inflight.scoring' };
    if (ph.startsWith('specprefill_'))
        return { state: 'prefilling', cls: 'Prefilling', key: 'uplift.inflight.specprefilling' };
    return { state: 'prefilling', cls: 'Prefilling', key: 'uplift.inflight.prefilling' };
}
function ifLand(sl, tstate, now) {
    // One path for every terminal transition: latch the badge, stamp the
    // landing time (eviction is timed from here), keep nothing else sticky.
    // BUG-2 (land-once): termAt is the time of FIRST landing for this
    // state. A RESURRECT→re-land flap (stats snapshot flickers the rid
    // live/absent) that lands in the SAME state keeps the original stamp,
    // so the 5 s window can never be stretched away by flapping. Only a
    // real state→different-state transition (done→aborted in the feed)
    // re-stamps.
    if (sl.terminal && sl.tstate === tstate) { ifPrune(sl.model); return; }
    sl.terminal = true; sl.tstate = tstate; sl.termAt = now;
    ifPrune(sl.model);       // burst guard: cap terminal rows per model
}

function ifGroup(model) {
    let g = S.ifModels.find(x => x.model === model);
    if (g) return g;
    const el = document.createElement('div'); el.className = 'if-group';
    const h = document.createElement('div'); h.className = 'if-model';
    const nm = document.createElement('span'); nm.className = 'if-name';
    nm.textContent = model; nm.title = model;
    h.append(nm);
    // U12: per-model memory line — hot-cache bytes only (user 2026-09-29:
    // per-model weights and SSD-cache display removed from the IN-FLIGHT
    // card, hot cache kept). No KV/prefill split exists per model (upstream
    // gap, see U12 ticket finding).
    const mm = document.createElement('span'); mm.className = 'if-mem-meta';
    h.append(mm);
    // UNLOAD (user 2026-10-17): right-aligned control in the model-name line.
    // Same endpoint the Manager's LOADED pill uses; the server aborts active
    // requests itself (202 unloading / immediate ok), so no client-side
    // confirm dance — the Manager precedent is a single informed click.
    const un = document.createElement('button');
    un.type = 'button'; un.className = 'se-btn act danger if-unload';
    un.textContent = C.tf('uplift.inflight.unload', 'UNLOAD');
    un.title = C.tf('uplift.inflight.unload_tip', 'Unload this model');
    un.onclick = async () => {
        if (un.disabled) return;
        un.disabled = true;           // busy for the whole write (no label change)
        try {
            await postModelAction(model, 'unload');
        } catch (err) {
            toast(C.t('uplift.toast.action_failed', { action: un.textContent, msg: D.errText(err) }));
            un.disabled = false;      // failure: the model stays, the button returns
        }
        // success needs no re-enable: renderLive evicts the group on the next
        // stats frame (the model is gone from s.models).
    };
    h.append(un);
    // U16-rework: DFlash speculation mirrors the classic dashboard's
    // model-level sub-row (upstream has no per-request DFlash row). Empty
    // for non-DFlash engines. Rendered by ifDflash() below renderLive.
    const df = document.createElement('div');
    df.className = 'if-dflash'; df.style.display = 'none';
    // VOICE-15: engine activity sub-row (transcribing / realtime /
    // synthesizing / embedding / …).
    const act = document.createElement('div');
    act.className = 'if-act'; act.style.display = 'none';
    // QUEUED requests are ordinary slot rows now (see renderLive): one line
    // per request with #position · in · wait, exactly like the classic
    // active-models card. The old "QUEUED ×N (+)" summary collapsed them
    // behind a toggle nobody noticed — the counts it hid were the point.
    const wrap = document.createElement('div');
    // Idle line: shown while the model has no request rows (see renderLive).
    const idle = document.createElement('div');
    idle.className = 'if-idle'; idle.style.display = 'none';
    idle.textContent = C.t('uplift.empty.idle');
    el.append(h, wrap, idle, df, act);
    const list = $('live-list');
    const ph = list.querySelector('.empty'); if (ph) ph.remove();
    list.append(el);
    g = { model, el, wrap, mm, df, act, idle, un };
    S.ifModels.push(g);
    return g;
}

/* Classic dashboard.js formatDFlashSessionStats verbatim (issue #2398),
   strings resolved through the merged catalog (classic keys are served by
   /uplift/api/locale; tf() carries the English fallback for viewer mode). */
/* VOICE-15: engine activity sub-row. Vanilla tracks every non-scheduler
   operation (STT files/streams/realtime sessions, TTS, audio processing,
   embedding, reranking, deciding) as activities with elapsed time; the
   server feed keeps them live at 2 Hz. Same detail labels group into one
   line with ×N and the OLDEST elapsed. Unknown details (an engine added
   upstream since) print the server string verbatim — honest, never blank.
   Realtime sessions get the steady accent (the session is the work). */
const IF_ACTIVITY_LABELS = {
    'Transcribing': 'uplift.audio.transcribing',
    'Streaming transcription': 'uplift.audio.transcribing',
    'Realtime transcription': 'uplift.audio.realtime',
    'Synthesizing speech': 'uplift.audio.synthesizing',
    'Streaming speech': 'uplift.audio.synthesizing',
    'Processing audio': 'uplift.audio.processing',
    'Embedding': 'uplift.audio.embedding',
    'Reranking': 'uplift.audio.reranking',
    'Deciding': 'uplift.audio.deciding',
};
const IF_ACTIVITY_FALLBACK = {
    'uplift.audio.transcribing': 'Transcribing',
    'uplift.audio.realtime': 'Realtime transcription',
    'uplift.audio.synthesizing': 'Synthesizing',
    'uplift.audio.processing': 'Processing audio',
    'uplift.audio.embedding': 'Embedding',
    'uplift.audio.reranking': 'Reranking',
    'uplift.audio.deciding': 'Deciding',
};
function ifActivity(g, m) {
    if (!g.act) return;
    const acts = m.activities || [];
    if (!acts.length) { g.act.style.display = 'none'; g.act.textContent = ''; return; }
    const byDetail = new Map();
    for (const a of acts) {
        const d = a.detail || a.kind;
        const cur = byDetail.get(d) || { n: 0, elapsed: null, kind: a.kind, total: 0, done: 0 };
        cur.n += 1;
        // Never show a partial sum as the whole batch. Older engines omit progress.
        if (cur.total != null && cur.kind === a.kind && a.total > 0) cur.total += a.total;
        else cur.total = null;
        if (cur.done != null && Number.isSafeInteger(a.completed)
                && a.completed >= 0 && a.completed <= a.total) cur.done += a.completed;
        else cur.done = null;
        if (a.elapsed != null && (cur.elapsed == null || a.elapsed > cur.elapsed))
            cur.elapsed = a.elapsed;
        byDetail.set(d, cur);
    }
    const parts = [];
    for (const [d, cur] of byDetail) {
        const key = IF_ACTIVITY_LABELS[d];
        let s = key ? C.tf(key, IF_ACTIVITY_FALLBACK[key] || d) : d;
        if (cur.n > 1) s += ' \u00d7' + cur.n;
        if (cur.total != null) {
            const label = cur.kind === 'embedding' ? C.tf('uplift.activity.inputs', 'Inputs')
                : cur.kind === 'reranking' ? C.tf('uplift.activity.documents', 'Documents')
                : cur.kind === 'decision' ? C.tf('uplift.activity.questions', 'Questions') : '';
            if (label) s += ` · ${label}: ${cur.done == null ? '' : cur.done + '/'}${cur.total}`;
        }
        if (cur.elapsed != null) s += ' \u00b7 ' + C.fmtDuration(Math.round(cur.elapsed));
        parts.push(s);
    }
    g.act.textContent = parts.join(' \u00b7 ');
    g.act.className = 'if-act'
        + (acts.some(a => (a.detail || a.kind).toLowerCase().includes('realtime'))
            ? ' live' : '');
    g.act.style.display = '';
}

function ifDflash(g, m) {
    const d = m.dflash;
    if (!g.df) return;
    if (!d || (!d.speculation && !d.pairing_warning)) {
        g.df.style.display = 'none'; g.df.textContent = ''; return;
    }
    const parts = [];
    const last = d.speculation && d.speculation.last;
    if (last) {
        if (last.fallback_ar) {
            parts.push(C.tf('status.active_models.dflash_fallback_ar',
                            'fallback AR')
                       + (last.fallback_reason ? ' · ' + last.fallback_reason : ''));
        } else {
            parts.push(Math.round((last.acceptance_ratio || 0) * 100) + '% '
                       + C.tf('status.active_models.dflash_draft_share', 'draft share'));
            if (last.accepted_draft_tokens_per_cycle != null)
                parts.push((last.accepted_draft_tokens_per_cycle || 0).toFixed(2) + ' '
                           + C.tf('status.active_models.dflash_accepted_draft_per_cycle',
                                  'accepted draft/cycle'));
            if (last.tokens_per_cycle != null)
                parts.push((last.tokens_per_cycle || 0).toFixed(2) + ' '
                           + C.tf('status.active_models.dflash_output_per_cycle',
                                  'output/cycle'));
            parts.push(C.fmtCompact(last.accepted_draft_tokens || 0) + ' '
                       + C.tf('status.active_models.dflash_draft_tokens_last_request',
                              'draft tok (last req)'));
        }
        const t = d.speculation.totals;
        if (t && t.requests > 1) {
            const tp = [];
            if (t.speculative_requests > 0) tp.push(
                Math.round((t.acceptance_ratio || 0) * 100) + '% '
                + C.tf('status.active_models.dflash_draft_share', 'draft share'),
                (t.accepted_draft_tokens_per_cycle || 0).toFixed(2) + ' '
                + C.tf('status.active_models.dflash_accepted_draft_per_cycle',
                       'accepted draft/cycle'),
                (t.tokens_per_cycle || 0).toFixed(2) + ' '
                + C.tf('status.active_models.dflash_output_per_cycle', 'output/cycle'),
                t.speculative_requests + ' '
                + C.tf('status.active_models.dflash_speculative_requests',
                       'speculative req'));
            if (t.fallback_requests > 0) tp.push(
                t.fallback_requests + ' '
                + C.tf('status.active_models.dflash_fallback_requests',
                       'fallback AR req'));
            if (tp.length) parts.push(
                C.tf('status.active_models.dflash_session', 'session') + ': '
                + tp.join(' · '));
        }
    }
    const label = C.tf('status.active_models.dflash_label', 'DFlash');
    let text = parts.length ? label + ': ' + parts.join(' · ') : '';
    if (d.pairing_warning) text += (text ? '  ' : '') + '⚠ ' + d.pairing_warning;
    g.df.textContent = text;
    g.df.style.display = text ? '' : 'none';
}

function ifSlot(model, rid) {
    let sl = S.ifSlots.get(rid);
    if (sl) return sl;
    const g = ifGroup(model);
    sl = { model, rid, state: null, terminal: false, tstate: null, bkey: null,
           prompt: null, out: null, tps: null, elapsed: null, eta: null,
           processed: null, total: null, cached: null, qpos: null,
           lastSeen: Date.now(),
           seq: ++ifSeq };        // ISSUE-5: fixed birth position (see ifPaint)
    const row = document.createElement('div'); row.className = 'if-row';
    row.dataset.ifseq = String(sl.seq);      // ISSUE-5: stable order key
    const badge = document.createElement('span'); badge.className = 'badge Idle';
    const pbar = document.createElement('div'); pbar.className = 'pbar'; pbar.style.display = 'none';
    const pc = document.createElement('div'); pc.className = 'p-cached';
    pc.title = C.t('uplift.inflight.cached_prefix');
    const pl = document.createElement('div'); pl.className = 'p-live';
    pbar.append(pc, pl);
    const meta = document.createElement('span'); meta.className = 'if-meta';
    const chip = document.createElement('span'); chip.className = 'spill miss if-loop';
    chip.textContent = C.tf('uplift.req.loop_chip', 'LOOP?'); chip.title = C.t('uplift.req.loop_hint'); chip.style.display = 'none';
    const idEl = document.createElement('span'); idEl.className = 'if-id';
    idEl.textContent = rid === 'rank0' ? 'rank0' : rid.slice(0, 8);
    idEl.title = rid;
    const abort = document.createElement('button');
    abort.type = 'button'; abort.className = 'se-btn act danger';
    abort.textContent = C.t('uplift.inflight.abort'); abort.title = C.t('uplift.req.cancel');
    abort.style.display = 'none';
    if (rid !== 'rank0') {
        abort.onclick = (e) => { e.stopPropagation(); ifAbort(rid, sl); };
        row.onclick = () => openInspector(rid);   // item 6: line -> INSPECT
        row.title = C.t('uplift.req.inspect_title');
    }
    const client = document.createElement('span'); client.className = 'if-client';
    row.append(badge, client, pbar, meta, chip, idEl, abort);
    Object.assign(sl, { el: row, badge, client, pbar, pc, pl, meta, chip, abort });
    S.ifSlots.set(rid, sl);
    g.wrap.append(row);
    ifPrune(model);
    return sl;
}

function ifPrune(model) {
    const term = [...S.ifSlots.values()].filter(x => x.model === model && x.terminal);
    if (term.length <= IF_MAX_TERMINAL) return;
    for (const sl of term.slice(0, term.length - IF_MAX_TERMINAL)) {
        sl.el.remove(); S.ifSlots.delete(sl.rid);
        ifMarkEvicted(sl.rid);   // BUG-2: pruned = gone, replay must not rebuild it
    }
}

function ifAbort(rid, sl) {
    sl.abort.disabled = true;
    postJson(`${API}/admin/api/requests/${encodeURIComponent(rid)}/cancel`, {})
        .then(() => { toast(C.t('uplift.toast.cancelled', { id: rid.slice(0, 6) })); })
        .catch(err => {
            if (err.status === 501) { toast(C.t('uplift.toast.no_cancel_route')); return; }
            toast(C.t('uplift.toast.cancel_failed', { msg: D.errText(err) }));
        })
        .finally(() => { sl.abort.disabled = false; });
}

function ifUpdateCount() {
    let active = 0;
    for (const sl of S.ifSlots.values()) if (!sl.terminal) active++;
    $('live-count').textContent = active ? String(active) : '';
}


function ifPaint(sl) {
    const b = sl.badge;
    // relabel locale strings every tick (slots created before the locale
    // catalog loaded would otherwise pin the raw key forever)
    sl.abort.textContent = C.t('uplift.inflight.abort');
    sl.abort.title = C.t('uplift.req.cancel');
    sl.pc.title = C.t('uplift.inflight.cached_prefix');
    let label, cls;
    if (sl.terminal)      { label = C.t('uplift.inflight.' + sl.tstate); cls = sl.tstate; }
    else if (sl.state === 'prefilling') {
        // U16-rework: engine-reported phase may relabel this row
        // SCORING / SPECPREFILL (bkey from ifPhaseBadge; cls unchanged)
        label = C.t(sl.bkey || 'uplift.inflight.prefilling'); cls = 'Prefilling';
    }
    else if (sl.state === 'generating') { label = C.t('uplift.inflight.generating'); cls = 'Generating'; }
    else                  { label = C.t('uplift.inflight.queued'); cls = 'Queued'; }
    b.className = 'badge ' + cls; b.textContent = label;
    sl.el.classList.toggle('term', !!sl.terminal);
    // PREFILLING box fills from the left; cached prefix and computed prefill
    // are separate fills (cached only known on spec-prefill rows — then the
    // rest of the bar is honest single-colour).
    if (!sl.terminal && sl.state === 'prefilling' && sl.total > 0) {
        const cached = Math.min(sl.cached || 0, sl.total);
        const doneToks = Math.max(sl.processed || 0, cached);
        sl.pbar.style.display = '';
        sl.pc.style.width = (cached / sl.total * 100).toFixed(1) + '%';
        sl.pl.style.width = ((doneToks - cached) / sl.total * 100).toFixed(1) + '%';
    } else {
        sl.pbar.style.display = 'none';
    }
    const bits = [];
    // QUEUED (classic active-models parity): position, prompt size and the
    // wait so far — the three numbers that answer "why hasn't it started?"
    if (!sl.terminal && sl.state === 'queued') {
        if (sl.qpos) bits.push(`#${sl.qpos}`);
        if (sl.prompt) bits.push(C.tf('uplift.label.total_in', 'in') + ' ' + C.fmtCompact(sl.prompt));
        if (sl.elapsed != null) bits.push(C.tf('uplift.inflight.wait', 'wait {t}', { t: C.fmtDuration(Math.round(sl.elapsed)) }));
    } else {
        if (sl.prompt) bits.push(C.tf('uplift.label.total_in', 'in') + ' ' + C.fmtCompact(sl.prompt));
        // U42 (user wording 2026-10-06): specprefill extras read
        // "(draft $selected / $generated)" — a deliberate divergence from
        // classic's "draft scored N · selected N (keep%)"; classic parity
        // must NOT be 'restored' here (recorded in the ticket).
        if (sl.selected) {
            bits.push('(' + C.tf('uplift.inflight.draft', 'draft') + ' ' + C.fmtCompact(sl.selected)
                + (sl.out ? ` / ${C.fmtCompact(sl.out)}` : '') + ')');
        }
        if (sl.out) bits.push(C.tf('uplift.label.total_out', 'out') + ' ' + C.fmtCompact(sl.out));
        if (sl.tps) bits.push(`${Math.round(sl.tps)} t/s`);
        if (!sl.terminal && sl.state === 'prefilling' && sl.total > 0)
            bits.push(`${Math.round((sl.processed || 0) / sl.total * 100)}%`);
        if (!sl.terminal && sl.eta != null) bits.push(C.tf('uplift.inflight.eta', 'eta {t}', { t: C.fmtDuration(Math.round(sl.eta)) }));
        if (sl.elapsed != null) bits.push(C.fmtDuration(Math.round(sl.elapsed)));
    }
    sl.meta.textContent = bits.join(' · ');
    const live = !sl.terminal && sl.rid !== 'rank0' && S.reqFeedRows.get(sl.rid);
    const peer = live && live.model === sl.model ? live.clientIp || '' : '';
    if (sl.client.textContent !== peer) sl.client.textContent = peer;
    sl.chip.style.display = live && live.loopHint ? '' : 'none';
    sl.abort.style.display = (!sl.terminal && sl.rid !== 'rank0') ? '' : 'none';
}

function renderLive(s) {
    const now = Date.now();
    const seen = new Set();
    const waitingBy = new Map();
    const cacheBy = new Map((s.cacheModels || []).map(cm => [cm.id, cm]));
    for (const m of s.models) {
        const g = ifGroup(m.id);             // item 1: every loaded model, always
        // ACT-SLEEP-2: the group's state feeds the idle-line label below
        // (a loading model must not read 'Idle' while it is loading).
        g.state = m.state;
        // U12: per-model memory meta — hot cache only (user 2026-09-29:
        // weights and SSD-cache display removed; hot cache kept).
        const cm = cacheBy.get(m.id);
        const parts = [];
        if (cm && cm.hotBytes) parts.push(C.t('uplift.inflight.mem_hot', { size: C.fmtBytes(cm.hotBytes) }));
        g.mm.textContent = parts.join(' · ');
        // U16-rework: DFlash speculation sub-row (classic mirror; the
        // engine only offers this per model, not per request).
        ifDflash(g, m);
        ifActivity(g, m);
        waitingBy.set(m.id, m.waiting || []);
        for (const p of m.prefilling) {
            seen.add(p.rid);
            ifSawLive.add(p.rid);       // ISSUE-4: birth observed this session
            const sl = ifSlot(m.id, p.rid);
            if (sl.terminal) { sl.terminal = false; sl.tstate = null; }  // RESURRECT: stats show it live again — a latched DONE must unlatch or the badge lies while counters run
            const pb = ifPhaseBadge(p);
            sl.state = pb.state; sl.bkey = pb.key;
            if (p.prompt != null) sl.prompt = p.prompt;
            if (p.processed != null) sl.processed = p.processed;
            if (p.total != null) sl.total = p.total;
            if (p.cached != null) sl.cached = p.cached;
            // U22: scoring extras ride through to ifPaint's draft line —
            // assigned EVERY tick so they vanish when the phase ends.
            sl.scored = p.scored ?? null;
            sl.selected = p.selected ?? null;
            sl.keepPct = p.keepPct ?? null;
            if (p.progress != null && sl.total == null) { sl.total = 1; sl.processed = p.progress; }
            if (p.eta != null) sl.eta = p.eta;
            if (p.elapsed != null) sl.elapsed = p.elapsed;
            sl.lastSeen = now;
        }
        for (const gg of m.generating) {
            seen.add(gg.rid);
            ifSawLive.add(gg.rid);      // ISSUE-4 (same as prefilling above)
            const sl = ifSlot(m.id, gg.rid);
            if (sl.terminal) { sl.terminal = false; sl.tstate = null; }  // RESURRECT (same as prefilling above)
            sl.state = 'generating'; sl.eta = null; sl.bkey = null;  // decode: phase label expired
            if (gg.prompt != null) sl.prompt = gg.prompt;
            if (gg.generated != null) sl.out = gg.generated;
            if (gg.tps != null) sl.tps = gg.tps;
            if (gg.elapsed != null) sl.elapsed = gg.elapsed;
            sl.lastSeen = now;
        }
    }
    // vanished active rows -> terminal label from the feed (exact when known,
    // else frozen last data + DONE after a grace window — spec: keep line)
    for (const [rid, sl] of S.ifSlots) {
        if (sl.terminal || seen.has(rid)) continue;
        const t = ifTerminal(rid);
        if (t) { ifLand(sl, t, now); }
        // A QUEUED row absent from the queue for 15 s drained without a
        // terminal feed event (client disconnect, server-side drop); its
        // feed row can sit at state='queued' forever, so it gets its own
        // stale window instead of pinning the row indefinitely.
        else if (sl.state === 'queued' && now - sl.lastSeen > 15000) {
            ifLand(sl, 'done', now);
        }
        // A feed row can outlive the request when the tab was hidden and the
        // poll response no longer carries it. The stats snapshot is the
        // authority for liveness; after the same grace window, land DONE.
        else if (now - sl.lastSeen > 15000) {
            ifLand(sl, 'done', now);
        }
    }
    // short requests only the SSE/poll feed ever saw: brief terminal line
    for (const [rid, fr] of S.reqFeedRows) {
        // BUG-2: once a row has been evicted, the ring-buffer replay must
        // not resurrect it — no slot lookup, no re-create, no re-land.
        if (ifEvicted.has(rid)) continue;
        const sl = S.ifSlots.get(rid);
        if (sl) {
            if (!sl.terminal && fr.state === 'complete') {
                ifLand(sl, ifTerminal(rid) || 'done', now);
            }
            continue;
        }
        // ISSUE-4: the /requests poll replays the server ring on every page
        // load — rows this session never saw arrive are history, not
        // in-flight outcomes. Never paint a terminal line for them.
        if (!ifSawLive.has(rid)) continue;
        const t = ifTerminal(rid);
        if (!t) continue;                    // live rows land via stats next tick
        const sl2 = ifSlot(fr.model || '?', rid);
        sl2.prompt = fr.prompt || null; sl2.out = fr.completion || null; sl2.tps = fr.tps || null;
        ifLand(sl2, t, now);
    }
    // ISSUE-4: the card shows IN-FLIGHT only. Terminal rows stay a few seconds
    // so the landing badge is readable, then leave — no DONE accumulation.
    for (const [rid, sl] of [...S.ifSlots]) {
        if (sl.terminal && now - sl.termAt > IF_LINGER_MS) {
            sl.el.remove(); S.ifSlots.delete(rid);
            ifMarkEvicted(rid);   // BUG-2: eviction is final for the session
        }
    }
    // one QUEUED slot row per model — #position · in · wait, visible
    // without any expand (one line per request, classic-style). Queued
    // requests ride the same slot machinery as prefilling/generating.
    for (const [model, wait] of waitingBy) {
        // U15 (user: "queued requests jump order with each refresh"): the
        // scheduler snapshot exposes the waiting list in arbitrary order,
        // and slot birth order IS display order (seq). Create slots in the
        // server's queue-position order so a refresh reproduces FIFO order
        // instead of re-drawing whatever order the snapshot happened to
        // iterate. Rows already born keep their seq (place never moves in
        // a live session — ISSUE-5 unchanged).
        const ordered = wait.slice(0, 30).sort((a, b) =>
            (a.pos ?? Infinity) - (b.pos ?? Infinity));
        for (const w of ordered) {
            seen.add(w.rid);
            ifSawLive.add(w.rid);
            const sl = ifSlot(model, w.rid);
            if (sl.terminal) { sl.terminal = false; sl.tstate = null; }  // RESURRECT (same as prefilling above)
            sl.state = 'queued';
            if (w.pos != null) sl.qpos = w.pos;
            if (w.prompt != null) sl.prompt = w.prompt;
            if (w.waited != null) sl.elapsed = w.waited;
            sl.lastSeen = now;
        }
    }
    // ISSUE-5 (random order after a landing): rows must keep their birth
    // slot in the card. DOM append order already equals seq order for rows
    // born live, but a pruned-then-recaptured row would re-append at the
    // bottom; re-sort by seq so the list order never changes on a landing.
    // UNLOAD button (user 2026-10-17): a model that left s.models (manual
    // unload, TTL eviction, external admin action) loses its group — until now
    // the header ghosted as 'Idle' forever (S.ifModels was append-only). Rows
    // and slots go with it; every rid is marked evicted so the /requests ring
    // replay cannot resurrect the group through ifSlot (same guard as BUG-2).
    const ifLoaded = new Set(s.models.map(m => m.id));
    for (const g of [...S.ifModels]) {
        if (ifLoaded.has(g.model)) continue;
        for (const [rid, sl] of [...S.ifSlots]) {
            if (sl.model !== g.model) continue;
            S.ifSlots.delete(rid);
            ifMarkEvicted(rid);
        }
        g.el.remove();
        S.ifModels.splice(S.ifModels.indexOf(g), 1);
    }
    for (const g of S.ifModels) {
        // Paint FIRST so the terminal state is on the row before ordering.
        for (const sl of S.ifSlots.values()) if (sl.model === g.model) ifPaint(sl);
        // Active rows above DONE rows (user 2026-09-26): a landed request
        // sinks below whatever is still running, without disturbing the
        // seq order within each band.
        const kids = [...g.wrap.children].sort((a, b) => {
            const ta = a.classList.contains('term') ? 1 : 0;
            const tb = b.classList.contains('term') ? 1 : 0;
            if (ta !== tb) return ta - tb;
            const sa = +a.dataset.ifseq || 0, sb = +b.dataset.ifseq || 0;
            return sa - sb;
        });
        // BUG-2: append() every child EVERY tick churns the DOM (hover,
        // scroll, transitions) and reads as constant reordering. Move nodes
        // only when the desired order actually differs from the DOM order —
        // a stable tick touches zero nodes.
        const cur = [...g.wrap.children];
        if (cur.length !== kids.length || kids.some((k, i) => k !== cur[i])) {
            for (const k of kids) g.wrap.append(k);   // append moves in order
        }
    }
    // Loaded models are ALWAYS listed (user 2026-09-30): an idle model
    // keeps its header with an 'Idle' line instead of vanishing when its
    // last row lands. The card is Activity — it shows what is loaded.
    for (const g of S.ifModels) {
        // Label re-resolved each tick: the locale catalog can load after
        // the group was created (same reason the card placeholder relabels).
        // ACT-SLEEP-2: a still-loading model labels its line 'Loading' —
        // the idle wording was a lie for exactly the window the user watches.
        g.idle.textContent = g.state === 'Loading'
            ? C.t('uplift.inflight.loading') : C.t('uplift.empty.idle');
        // VOICE-15: tracked engine work (audio, embedding, …) is work —
        // the Idle line must not sit next to a live activity row (those
        // engines own no request slots).
        g.idle.style.display =
            (g.wrap.children.length || (g.act && g.act.style.display !== 'none'))
                ? 'none' : '';
        // UNLOAD button relabels too (C.t literal = locale-sync gate coverage).
        g.un.textContent = C.t('uplift.inflight.unload');
        g.un.title = C.t('uplift.inflight.unload_tip');
    }
    for (const sl of S.ifSlots.values()) ifPaint(sl);
    // every live row (queued, prefilling, generating) counts — queued
    // requests are slots now, so no separate queue tally
    ifUpdateCount();
    // ISSUE-4: honest placeholder for the one empty case — NO models loaded.
    // Loaded-but-idle models render their own group with an Idle line.
    const list = $('live-list');
    let ph = list.querySelector('.empty');
    if (!s.models.length) {           // only when NOTHING is loaded — idle
                                      // models render their own group now
        if (!ph) {
            ph = document.createElement('div'); ph.className = 'empty';
            list.append(ph);
        }
        ph.textContent = C.t('uplift.empty.idle');   // relabel: catalog may load late
        ph.style.display = '';
    } else if (ph) ph.style.display = 'none';
}

/* Request sizes: prefer server-side full-population stats (gateway overlay);
   fall back to client-side session tracker when absent. */
/* U17 (user: percentile/completion/prompt tok and queue→first tok all read
   '—' while the model served): the client tracker only sees requests that
   COMPLETE inside a page-open session and resets on refresh. Pull full
   population stats from /uplift/api/requests/stats over the card's window,
   refetch on window change or every 15 s (percentile switches render from
   the cached response — it already carries p50..p99). */
let reqStatsCache = null, reqStatsAt = 0, reqStatsWin = '', reqStatsFetching = false;
function reqStatsParam() {
    // Same resolution as charts' cardWindow(): per-card override else global.
    const sec = layout.metricWin['reqstats'] ?? layout.chartWindowSec;
    const m = Math.max(1, Math.round(sec / 60));
    return m % 60 === 0 ? `${m / 60}h` : `${m}m`;
}
function reqStatsPoll() {
    // POLL-BATCH-2: the Request-sizes card lives on Status; off-tab frames
    // (the stats stream keeps flowing for tiles/events) must not feed it.
    if (document.hidden || document.documentElement.dataset.tab !== 'status') return;
    const w = reqStatsParam();
    const now = Date.now();
    if (reqStatsFetching || (w === reqStatsWin && now - reqStatsAt < 15_000)) return;
    reqStatsFetching = true;
    fetchJson(`${API}/uplift/api/requests/stats?window=${w}`)
        .then(d => {
            if (d && d.prompt_tokens) { reqStatsCache = d; reqStatsWin = w; }
        })
        .catch(() => { reqStatsCache = null; })   // honest: no overlay, tracker fallback
        .finally(() => { reqStatsFetching = false; reqStatsAt = Date.now(); });
}
/* the server names its sample source in English; localize the known form */
function storeSourceLabel(source) {
    const m = /^uplift store \((\d+) d retention\)$/.exec(source);
    return m ? C.tf('uplift.req.store_source', 'uplift store ({days} d retention)', { days: m[1] }) : source;
}
/* PCT-LABEL: the percentile prefix rides the LOCALIZED catalog string, so a
   non-English board reads its own wording instead of the English literal these
   two lines used to write. zh/zh-TW carry the prefix upper-case ('P95 提示词
   Token'), so mirror the case of the text we replace rather than forcing 'p99'.
   The keys exist in every locale; before this they were painted once by
   applyI18n and then overwritten on the next stats tick. */
const pctLabel = (key, fb) => {
    const s = C.t(key);
    return (s === key ? fb : s).replace(/p95/i,
        (m) => (m === 'P95' ? layout.percentile.toUpperCase() : layout.percentile));
};
function renderRequestStats(s) {
    fillSelectOnce();
    reqStatsPoll();
    const p = PERCENTILES[layout.percentile];
    const server = (reqStatsCache && reqStatsWin === reqStatsParam())
        ? reqStatsCache : (s && s.requestStats ? s.requestStats : null);
    const pick = (blk, key) => blk && blk[key] !== undefined && blk[key] !== null ? blk[key] : null;
    const pKey = layout.percentile;
    // Labels must follow the selector in BOTH paths (F-021: server-stats path
    // updated the values but left "p95 …" text under a p99 number).
    $('lbl-prompt-pct').textContent = pctLabel('uplift.label.p95_prompt',
        `${layout.percentile} prompt tok`);
    $('lbl-compl-pct').textContent = pctLabel('uplift.label.p95_completion',
        `${layout.percentile} completion tok`);

    if (server) {
        const pt = server.prompt_tokens || {}, ct = server.completion_tokens || {};
        setCounter('v-prompt-avg', pt.avg ?? null);
        setCounter('v-compl-avg', ct.avg ?? null);
        setCounter('v-prompt-pct', pick(pt, pKey));
        setCounter('v-compl-pct', pick(ct, pKey));
        const ft = server.first_token_ms || {};
        setCounter('v-ttft', pick(ft, pKey) ?? ft.avg ?? null);
        const n = (pt.n || 0), errs = server.errors_total || 0;
        setCounter('v-errrate', (n + errs) > 0 ? errs / (n + errs) * 100 : null);
        // The store never simulates — every sample is an observed request.
        // Sample size is capped by the store's retention (in the source),
        // not by a query limit.
        $('reqstats-note').textContent =
            C.tf('uplift.req.note_server', 'server stats \u00b7 {n} requests').replace('{n}', n) +
            (server.source ? ' \u00b7 ' + storeSourceLabel(server.source) : '');
        return;
    }
    const promptSamples = tracker.samples.prompt, complSamples = tracker.samples.completion;
    setCounter('v-prompt-avg', S.usageAvg ? S.usageAvg.prompt : (C.mean(promptSamples) ?? null));
    setCounter('v-compl-avg', S.usageAvg ? S.usageAvg.completion : (C.mean(complSamples) ?? null));
    setCounter('v-prompt-pct', C.percentile(promptSamples, p));
    setCounter('v-compl-pct', C.percentile(complSamples, p));
    setCounter('v-ttft', null);
    setCounter('v-errrate', null);
    $('lbl-prompt-pct').textContent = pctLabel('uplift.label.p95_prompt',
        `${layout.percentile} prompt tok`);
    $('lbl-compl-pct').textContent = pctLabel('uplift.label.p95_completion',
        `${layout.percentile} completion tok`);
    const n = Math.max(promptSamples.length, complSamples.length);
    $('reqstats-note').textContent =
        C.tf('uplift.req.note_session', 'avg: usage aggregates ({range}) \u00b7 p: session samples ({n}, cap 2000)')
            .replace('{range}', S.usageRange).replace('{n}', n) +
        (n === 0 ? ' \u2014 ' + C.tf('uplift.req.note_waiting', 'waiting for requests to complete while this page is open') : '');
}
let fillSelectDone = false;
function fillSelectOnce() {
    if (fillSelectDone) return;
    fillSelectDone = true;
    fillSelect($('opt-percentile'), Object.keys(PERCENTILES).map(k => [k, k.toUpperCase()]), layout.percentile);
    $('opt-percentile').onchange = e => { layout.percentile = e.target.value; C.saveLayout(localStorage, layout); renderRequestStats(stats); };
}

/* ---------------- polling ---------------- *//* ---- server settings-field discovery (version adaptation) ----
   The editor models the CURRENT upstream field names (62171bdf renamed
   mtp_num_draft_tokens -> mtp_adaptive_max_depth + mtp_fixed_depth). An
   older RUNNING omlx forbids extras (422 extra_forbidden) and the whole
   save dies. /openapi.json is same-origin, unauthenticated, and names
   exactly what the live server's PUT body accepts — cache its property
   set once per page. null (fetch failed / no schema, e.g. the mock) means
   "unknown" and the payload goes out as modeled. */
let _msFieldsP = null;
function modelSettingsFields() {
    if (!_msFieldsP) {
        _msFieldsP = fetchJson(`${API}/openapi.json`)
            .then(spec => {
                const m = ((spec.components || {}).schemas || {})
                    .ModelSettingsRequest;
                return m && m.properties
                    ? new Set(Object.keys(m.properties)) : null;
            })
            .catch(() => null);
    }
    return _msFieldsP;
}
async function putModelSettings(model, settings) {
    settings = window.UpliftModelSpec.adaptToServerPayload(
        settings, await modelSettingsFields());
    // FE-2: kit fetchJson + err.status. The classic PUT 404s for stored-only
    // (missing) models — uplift's POST upserts instead (round 4). success:false
    // on a 200 stays an error like before.
    const body = await S.trackWrite(async () => {
        try {
            return await fetchJson(`${API}/admin/api/models/${encodeURIComponent(model)}/settings`,
                { method: 'PUT', headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify(settings) });
        } catch (e) {
            if (e.status === 404) {
                return postJson(`${API}/uplift/api/models/${encodeURIComponent(model)}/settings`, settings);
            }
            throw e;
        }
    });
    if (body && body.success === false) throw new Error(JSON.stringify(body.detail || body));
    return body;
}
async function postModelAction(model, action) {
    const body = await S.trackWrite(() =>
        fetchJson(`${API}/admin/api/models/${encodeURIComponent(model)}/${action}`, { method: 'POST' }));
    if (body && body.success === false && body.deleted !== true)
        throw new Error(typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail || body));
    return body;
}
/* STATS-SSE: the stats lane has TWO sources feeding ONE pipeline:
   - the 's'/'sa' fields riding the 2 Hz livefeed frames (zero extra request)
   - the vanilla GET /admin/api/stats poll as fallback, at a tab-aware rate.
   consumeRaw is the single entry: normalize + events/milestones + tracker +
   render + feed reactions. A frame landing here clears the stale banner and
   failCount exactly like a successful fetch did — an arriving frame proves
   server reachability just as loudly as a 200. */
async function consumeRaw(raw) {
    const s = C.normalize(raw);
    failCount = 0;
    document.body.classList.remove('stale');
    $('banner').classList.remove('show');
    const events = C.eventsBetween(prevStats, s);
    const miles = C.milestonesBetween(prevStats, s);
    prevStats = stats; stats = s;
    if (S.milestoneFloor.requests === undefined && s.requests !== null)
        S.milestoneFloor.requests = C.milestoneFloorOf(s.requests);
    if (S.milestoneFloor.totalTokens === undefined && s.totalTokens !== null)
        S.milestoneFloor.totalTokens = C.milestoneFloorOf(s.totalTokens);
    tracker.observe(s);
    render(s);
    FE.reactTo(events);
    // milestones join the achievement system: >=10M rungs get the AWE
    // double pop; uplift_achievements owns the tone decision
    const AC = window.Uplift.achv;
    for (const mi of FE.gateMilestones(miles))
        FE.celebrate(FE.milestoneQuip(mi), AC ? AC.milestoneTone(mi.rung) : null);
}
let statsBusy = false;
/* True while the livefeed is carrying the stats lane itself (OPEN stream +
   a stats-bearing frame within its window). Bounded defensively so a page
   without uplift_livefeed.js (never in index.html order; the glue is
   defensive like the _…Glue objects) keeps the plain poll working. */
function statsStreamFresh() {
    const lf = window.Uplift.livefeed;
    return !!(lf && lf.statsFresh && lf.statsFresh());
}
async function pollStats() {
    if (document.hidden) return;
    if (statsStreamFresh()) return;   // the 's' frames ARE the poll
    if (statsBusy) return;            // one in-flight fallback poll at a time
    statsBusy = true;
    try {
        await consumeRaw(await fetchJson(`${API}/admin/api/stats`));
    } catch (err) {
        if (++failCount >= 2) {
            document.body.classList.add('stale');
            $('banner-text').textContent = C.tf('uplift.banner.api_unreachable', 'Cannot reach API at {url}: {msg}',
                { url: API || location.origin, msg: D.errText(err) });
            $('banner').classList.add('show');
        }
    } finally { statsBusy = false; }
    pollAlltime();   // throttled inside; U27 second-half readout
}
/* U27: the persisted all-time request count lives on the SAME route behind
   scope=alltime (upstream server_metrics persists _alltime_requests to
   ~/.omlx/stats.json and restores it at boot — see ticket verdict). The
   route rebuilds the full observability payload, so it is NOT worth a
   per-second poll: refresh every 30 s, silent on failure (last value
   stays; the sub-line simply keeps what it showed). STATS-SSE: the stream's
   'sa' field carries it — while the stream is fresh, zero requests. */
let alltimeRequests = null, alltimeAt = 0, alltimeFetching = false;
function paintAlltimeSub() {
    $('v-requests-sub').textContent = alltimeRequests !== null
        ? C.tf('uplift.label.all_time', 'all-time') + ' ' + C.fmtNumber(alltimeRequests) : '';
}
async function pollAlltime() {
    if (statsStreamFresh()) return;   // 'sa' rides the stream
    const now = Date.now();
    if (alltimeFetching || now - alltimeAt < 30_000) return;
    alltimeFetching = true;
    try {
        const raw = await fetchJson(`${API}/admin/api/stats?scope=alltime`);
        const v = raw && typeof raw.total_requests === 'number' && Number.isFinite(raw.total_requests) && raw.total_requests >= 0
            ? Math.round(raw.total_requests) : null;
        if (v !== null) { alltimeRequests = v; alltimeAt = now; }
    } catch (_) { /* keep last value; retry rides the next poll */ }
    finally { alltimeFetching = false; }
}
/* STATS-SSE: the livefeed stats lane feeds the SAME pipeline as the poll.
   Pinned 'sa'-without-'s' rule: the all-time count updates immediately and
   repaints the ONE sub-node it lives on — no full render() is faked without
   a stats snapshot (a frame with BOTH lets consumeRaw's render() paint the
   sub-line; see tests/stats-stream.test.cjs). Registered here (uplift.js
   owns this DOM) AFTER livefeed loads; livefeed tolerates zero
   registrations. */
function consumeStreamStats(frame) {
    if (!frame || typeof frame !== 'object') return;
    const hasSnap = frame.s !== undefined;
    const sa = typeof frame.sa === 'number' && Number.isFinite(frame.sa) && frame.sa >= 0
        ? Math.round(frame.sa) : null;
    // sa lands BEFORE the snapshot (consumeRaw runs its render synchronously
    // up to return): a frame carrying BOTH then paints the SAME frame's
    // all-time count, never one-frame-stale.
    if (sa !== null) { alltimeRequests = sa; alltimeAt = Date.now(); }
    // consumeRaw is async: a render throw must NOT surface as an unhandled
    // rejection (livefeed's dispatch catch only sees sync throws). Reachability
    // is already proven by the frame — a broken paint just waits for the poll.
    if (hasSnap) consumeRaw(frame.s).catch(() => {});
    else if (sa !== null) paintAlltimeSub();   // sa-only: repaint the ONE sub-node
}
if (window.Uplift.livefeed && window.Uplift.livefeed.onStats)
    window.Uplift.livefeed.onStats(consumeStreamStats);
/* STATS-SSE: tab-aware cadence for the FALLBACK chain (the stream carries
   stats itself while it is open). Off Status only the uptime chip / health
   dot / event feed consume stats — and an UNFOCUSED window has no stream at
   all (HANG-1 closes it), so it needs the slow heartbeat; a focused
   Settings tab keeps the stream OPEN and sees ZERO polls via the
   statsStreamFresh() guard. Self-rescheduling setTimeout (was a fixed
   setInterval chain): the delay is re-read per tick, so a tab switch
   retunes instantly and an in-flight poll never overlaps the next. */
const STATS_SLOW_MS = 20000;
function intervalForTab() {
    return currentTab() === 'status' ? layout.intervalMs : STATS_SLOW_MS;
}
function scheduleStats() {
    clearTimeout(timer);
    timer = setTimeout(() => { pollStats(); scheduleStats(); }, intervalForTab());
}
function restartPolling() {
    clearTimeout(timer);
    pollStats();
    scheduleStats();
}

/* ---------------- gateway status chip ---------------- */
// Native hosting writes go straight to real oMLX — same truth as LIVE mode.
let GW_LIVE = typeof NATIVE !== 'undefined' && NATIVE;   // true when the gateway runs in --live-writes mode
/* gsSavedAt -> S.gsSavedAt (shared cell, uplift_state.js; written by uplift_gsys.js save flow) */
/* Every page that claims 'shadow' must say so truthfully per gateway mode. */
function updateModeLabels() {
    const live = GW_LIVE;
    const dl = $('dl-mode'); if (dl) dl.textContent = live
        ? C.t('uplift.mode.dl_live') : C.t('uplift.mode.dl_shadow');
    const qz = $('qz-mode'); if (qz) qz.textContent = live
        ? C.t('uplift.mode.qz_live')
        : C.t('uplift.mode.qz_shadow');
    const up = $('up-mode'); if (up) up.textContent = live
        ? C.t('uplift.mode.up_live')
        : C.t('uplift.mode.up_shadow');
    const gs = $('gs-sub');
    // R10-2: this is the real dashboard now — live mode needs no banner.
    if (gs && Date.now() - S.gsSavedAt > 5000) gs.textContent = live
        ? '' : C.t('uplift.mode.gs_shadow');
    const hm = $('hm-sub');
    if (hm && hm.dataset.count) hm.textContent =
        C.t('uplift.mode.hm_sub', { n: hm.dataset.count, mode: live ? C.t('uplift.mode.live') : C.t('uplift.mode.shadow') });
}
async function pollGatewayInfo() {
    const chip = $('chip-gateway');
    // R11: native hosting = same-origin API, no gateway involved at all.
    if (NATIVE || API !== API_DEFAULT) {
        // 'direct' meant "talks to the server directly" — remnant of the old
        // mock-gateway era; in native mode the chip is meaningless, keep hidden
        if (chip) chip.hidden = true;
        if (NATIVE) updateModeLabels();   // labels must say the truth for real writes
        return;
    }
    if (chip) chip.hidden = false;
    try {
        const d = await fetchJson(`${API}/admin/api/mock/info`);
        GW_LIVE = !!d.live_writes;
        updateModeLabels();
        chip.textContent = d.ok
            ? (GW_LIVE ? 'gw↑LIVE' : `gw↑ok · r${d.observed_real}/s${d.simulated}`)
            : 'gw↑down';
        chip.classList.toggle('state-ok', !!d.ok);
        chip.title = `gateway → ${d.upstream}: ${d.ok ? C.t('uplift.gw.reachable') : (d.last_error || C.t('uplift.gw.unreachable'))}\n` +
                     (GW_LIVE ? ''
                              : `shadow overrides: ${Object.keys(d.overrides || {}).length} · `) +
                     `sim ${d.sim_rate}/s`;
    } catch (_) { chip.textContent = 'gw?'; chip.classList.remove('state-ok'); }
}

/* ---- request lifecycle feed: extracted to uplift_feed.js (PH2-1 stage 7). ---- */

/* Secondary tab modules load on demand in runSecondary above. */
/* PH2-1 stage 8: boot sequence (uplift_boot.js, loaded last) needs these
   hoisted internals + the tab readers. Function declarations — stable. */
window.Uplift._bootGlue = {
    fetchJson, applyPrefs, loadLocale, applyTab, restartPolling,
    pollStats, pollGatewayInfo, currentTab, currentSub, boardVisible, loadSkins,
    renderSkinsMenu, paintRateTiles, gateClusterFromServer,
    renderTasks: function () {
        return window.Uplift.downloader
            ? window.Uplift.downloader.renderTasks.apply(null, arguments)
            : undefined;
    },
};
})();
