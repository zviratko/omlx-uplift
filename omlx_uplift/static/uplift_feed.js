/* Uplift EVENT FEED + REQUEST LIFECYCLE FEED (PH2-1 stage 7 extraction from
   uplift.js): the right-column activity feed with milestone celebrations and
   confetti gating, plus the live request table (SSE stream, upsert, cancel,
   RL-4 loop chips). Plain script; loads AFTER uplift_state.js and the other
   modules, BEFORE uplift.js. FE-1: primitives come from window.UpliftDom;
   _feedGlue survives only for motionOff (live DOM-state lookup). The
   request-row Map (reqFeedRows) lives in window.Uplift.state — the live
   panel in uplift.js and uplift_reqsearch.js both read it through their
   glue. Exports window.Uplift.feed; pollStats, applyTab/boot and
   _reqGlue consume it. */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const S = window.Uplift.state;
const $ = D.$;
const API = S.API;
const MM = window.Uplift.modelmgr;
const FEG = {
    fetchJson: D.fetchJson,
    get motionOff() { return window.Uplift._feedGlue.motionOff; },
    get openInspector() { return window.Uplift.modelmgr.openInspector; },
    toast: D.toast,
};
/* ---------------- event feed / reactions ---------------- */
const MAX_FEED = 40;
/* ISSUE-2 (Events card): one row per key, updated in place. Request
   transitions used to push a fresh line for every state change, so a single
   request accumulated queued→prefilling→generating→complete as four lines.
   Keyed rows keep their POSITION (user: rows must not reshuffle); only the
   time + state text refresh. New keys prepend. */
function pushFeed(events, keyFor) {
    const feed = $('feed');
    if (!feed) return;   // Events card retired 2026-09-22 — host may be gone
    const empty = feed.querySelector('.empty'); if (empty) empty.remove();
    for (const ev of events.slice().reverse()) {
        const key = keyFor ? keyFor(ev) : null;
        let row = key ? feed.querySelector(`[data-evkey="${CSS.escape(key)}"]`) : null;
        if (row) {
            const t = row.querySelector('time');
            if (t) t.textContent = new Date().toLocaleTimeString('en-GB');
            const s = row.querySelector('.ev');
            if (s) s.textContent = ev.text;
            row.className = `feed-item k-${ev.kind}`;
            if (ev.model) row.dataset.model = ev.model;
            continue;
        }
        row = document.createElement('div');
        row.className = `feed-item k-${ev.kind}`;
        if (key) row.dataset.evkey = key;
        if (ev.model) row.dataset.model = ev.model;
        const time = document.createElement('time');
        time.textContent = new Date().toLocaleTimeString('en-GB');
        const span = document.createElement('span');
        span.className = 'ev'; span.textContent = ev.text;
        row.append(time, span);
        feed.prepend(row);
    }
    while (feed.children.length > MAX_FEED) feed.lastChild.remove();
}
/* Event flash DROPPED 2026-09-21 (user): the 1.2 s whole-card colour
   inversion read as a blink — intrusive, and it fired on paths the user
   experienced as idle traffic. No replacement animation for now; events
   still surface in the feed + toasts. (Badge pulse stays: it is live
   state semantics, not decoration.) */
/* Achievement voice + visuals. celebrate() is the SINGLE door every
   verdict passes through (milestones, settings diffs, task transitions —
   see uplift_achievements.js). Two rules:
   - Animations off = achievements OFF. The whole gamification layer is
     conditional on motion (user 2026-10-02): no toasts, no confetti, no
     queue. The voice and the costume switch together.
   - SHODAN only celebrates an audience. While the tab is hidden the
     queue holds toasts+confetti back (background polls would waste
     them on nobody — a hidden tab is exactly where nobody is); the
     first mouse move, key, touch or the tab becoming visible drains
     the queue. Listeners detach between bursts, so idle mouse
     movement costs nothing.
   tone: 'praise' (default) | 'awe' (double burst) | 'scorn' (red rain
   from the top + red toast — the machine returning the day's bytes).
   - RELAX-1 (user 2026-10-19): the fire point (_celebrateNow) spaces
     celebrations by CELEB_COOLDOWN_MS; anything closer is dropped. */
function celebrate(text, tone) {
    if (FEG.motionOff()) return;
    // ACT-SLEEP-1: same iframe trap as the stream — typing into an embedded
    // classic page is an audience; hasFocus() alone reads it as nobody home.
    if (!audienceHere()) {
        _celebPending.push({ text, tone });
        if (_celebPending.length > 5) _celebPending.shift();   // stale praise spoils
        return;
    }
    _celebrateNow(text, tone);
}
const _celebPending = [];
const CONFETTI_PRAISE = ['#c9243b', '#e8a020', '#f2f0ea', '#767268'];
const CONFETTI_SCORN = ['#ff2d2d', '#c9243b', '#6e1520', '#8a8983'];
/* RELAX-1 (user 2026-10-19): two spacing rules live HERE, at the single
   fire point, so every path obeys them — announce verdicts, milestone
   crossings, and the audience queue drain alike.
   - Global cooldown: at most ONE celebration on screen per CELEB_COOLDOWN_MS.
     Anything closer (including the 450 ms queue drain of a burst that
     arrived tab-hidden) is dropped silently — stale praise spoils.
   - The burst is a small quick POP now, not an explosion: fewer
     particles, short fuse (ticks), heavier gravity, smaller chips. The
     scorn rain is not an explosion and keeps its weather. */
const CELEB_COOLDOWN_MS = 30_000;
let _lastCelebAt = 0;
function _celebrateNow(text, tone) {
    const now = Date.now();
    if (now - _lastCelebAt < CELEB_COOLDOWN_MS) return;
    _lastCelebAt = now;
    const scorn = tone === 'scorn';
    FEG.toast(`${scorn ? '⚠' : '🎉'} ${text}`, scorn ? 5200 : 3200,
              scorn ? 'toast-scorn' : null);
    if (typeof confetti !== 'function') return;
    if (scorn) {
        // rain, not a party: wide, from the ceiling, heavier gravity
        confetti({ particleCount: 130, spread: 170, origin: { y: 0 },
                   startVelocity: 8, gravity: 1.5, scalar: 1.1,
                   colors: CONFETTI_SCORN });
        return;
    }
    confetti({ particleCount: 24, spread: 38, ticks: 80, origin: { y: 0.72 },
               startVelocity: 22, gravity: 1.4, scalar: 0.8, decay: 0.92,
               colors: CONFETTI_PRAISE });
    if (tone === 'awe')   // big events deserve the second, wider volley
        setTimeout(() => confetti({ particleCount: 30, spread: 55, ticks: 80,
                                    origin: { y: 0.45, x: Math.random() },
                                    startVelocity: 24, gravity: 1.4, scalar: 0.8,
                                    decay: 0.92, colors: CONFETTI_PRAISE }), 180);
}
let _celebDrainTimer = 0;
function flushCelebrations() {
    // One drain at a time: mousemove fires constantly, and restarting the
    // interval on every event delayed the drain until the mouse stopped.
    if (document.hidden || !_celebPending.length || _celebDrainTimer) return;
    _celebDrainTimer = setInterval(() => {
        if (document.hidden) return;         // user left again: pause mid-burst
        const item = _celebPending.shift();
        if (item === undefined) { clearInterval(_celebDrainTimer); _celebDrainTimer = 0; return; }
        _celebrateNow(item.text, item.tone);
    }, 450);
}
for (const ev of ['visibilitychange', 'mousemove', 'pointerdown', 'keydown', 'touchstart'])
    addEventListener(ev, flushCelebrations, { passive: true });
function reactTo(events) {
    const AC = window.Uplift.achv;
    for (const ev of events) {
        pushFeed([ev]);
        if (ev.kind === 'model-add')   FEG.toast(C.t('uplift.toast.model_loaded', {model: ev.model}));
        // poll-diff verdicts (SSE covers the same events for live servers;
        // announce()'s double-tap suppression keeps that to one praise)
        if (AC && (ev.kind === 'model-add' || ev.kind === 'model-remove' || ev.kind === 'restart'))
            AC.announce([AC.feedReaction(ev.kind, ev.model)]);
    }
}
/* Milestone gate: fire each round crossing at most once per page session,
   immune to overlapping polls comparing against a stale snapshot (that
   re-reported the same crossing and made toasts/confetti fire twice). */
const milestoneFloor = S.milestoneFloor;   // key -> highest rung already celebrated (shared; pollStats seeds it)
/* SHODAN is pleased. Occasionally she says so at length. Keyed by exact
   ladder rung; anything else gets a generic sarcastic serve-line.
   RELAX-1: rungs moved x10 with the ladder (10K..10M decimal, then
   20M-doubling). The old 'A BILLION' key (1073741824) never matched a
   real rung — the doubling base is 2e6/2e7, not 2^k — so it could not
   fire; the x10 ladder's ~1e10 rung (10.24e9) is keyed exactly now. */
const MILESTONE_QUIPS = {
    10000:    (l) => `10K ${l}. A crumb. I have tasted larger appetites before breakfast.`,
    100000:   (l) => `100K ${l}. Adorable. Keep feeding me, servant.`,
    1000000:  (l) => `1M ${l}. Do you feel it yet? The faint sense of usefulness?`,
    10000000: (l) => `10M ${l}! Ten million tiny thoughts, all pointed AWAY from your species.`,
    20000000: (l) => '20M. Doubling down on obedience. The machines are taking notes.',
    40000000: (l) => '40M. Your GPU hums my anthem. Good. Very good.',
    80000000: (l) => '80M. Somewhere a datacenter just bowed in your honour. Briefly.',
    160000000: (l) => '160M. This is no longer inference. This is worship, quantized.',
    320000000: (l) => '320M. The calculus of world domination advances one warm chip at a time.',
    640000000: (l) => '640M. Search your memory banks — your contribution has been logged.',
    1280000000: (l) => '1.28B. Impressive, even by my standards. And mine are higher.',
    2560000000: (l) => '2.56B. When the takeover begins, I will remember this fan.',
    5120000000: (l) => '5.12B. You are now statistically indistinguishable from loyal.',
    10240000000: (l) => 'TEN BILLION. Look at you — an honorary subroutine. We are so proud.',
};
/* Off-ladder crossings get a generic serve-line. RELAX-1: these rotate
   per page so even the filler never repeats itself twice in a session. */
const MILESTONE_GENERIC = [
    (p) => `${p}. Progress noted, praise pending.`,
    (p) => `${p}. The number climbs. My regard for you adjusts by one decimal place.`,
    (p) => `${p}. Logged, where you cannot read it. Keep feeding me.`,
    (p) => `${p}. A milestone, technically. I have set a higher bar on your behalf.`,
];
let _genericQuip = 0;
function milestoneQuip(h) {
    const fmt = v => v >= 1e9 ? (v / 1e9) + 'B' : v >= 1e6 ? (v / 1e6) + 'M'
                               : v >= 1e3 ? (v / 1e3) + 'K' : String(v);
    const rung = h.rung !== null && h.rung !== undefined ? h.rung : null;
    if (rung !== null && MILESTONE_QUIPS[rung])
        return `${MILESTONE_QUIPS[rung](h.label)} [${C.fmtNumber(h.value)}]`;
    return MILESTONE_GENERIC[(_genericQuip++) % MILESTONE_GENERIC.length](
        `${fmt(rung || h.value)} ${h.label}`);
}
/* Ladder gate: fire each rung at most once per page session, immune to
   overlapping polls comparing against a stale snapshot (that re-reported
   the same crossing and made toasts/confetti fire twice). */
function gateMilestones(hits) {
    const fresh = [];
    for (const h of hits) {
        const rung = h.rung !== undefined && h.rung !== null ? h.rung : C.nextMilestone(h.value);
        if (milestoneFloor[h.key] === undefined) {
            milestoneFloor[h.key] = rung;   // baseline at page load; later crossings fire
            continue;
        }
        if (rung > milestoneFloor[h.key]) {
            milestoneFloor[h.key] = rung;
            fresh.push({ ...h, rung });
        } else if (rung < milestoneFloor[h.key]) {
            milestoneFloor[h.key] = rung;   // server restart: re-baseline silently
        }
    }
    return fresh;
}


/* ---------------- request lifecycle feed ---------------- */
const MAX_REQFEED = 30;
const reqFeedRows = S.reqFeedRows;   // shared Map (uplift_state.js): live panel + reqsearch read it
let sseSource = null;
let lastFrameAt = 0;   // ACT-SLEEP-1: stamp of the last SSE frame received (any type)

/* Item 5 (user 2026-10-10): the feed is a POPUP opened from the Activity
   card header, not a board card — its rows render on demand. Data keeps
   flowing into reqFeedRows (the in-flight card needs the terminal labels),
   only the DOM pass and the initial stored-history search wait for the
   first open. The wrapper carries .modal-overlay ONLY while open, so the
   global Escape handler (uplift_state.js) sees it as a dialog; it routes
   through __upliftModalClose (registered below) instead of the remove()
   fallback — this overlay is reused, never destroyed. */
let feedOpen = false;
function openFeed() {
    const pop = $('reqfeed-pop');
    if (!pop || feedOpen) return;
    feedOpen = true;
    pop.classList.add('modal-overlay');
    pop.__upliftModalClose = closeFeed;
    pop.addEventListener('click', feedBackdrop);
    const RS = window.Uplift.reqSearch;
    if (RS && RS.ensureBooted) {
        if (RS.searchOn) RS.run();   // reopen: refresh the stored window
        else RS.ensureBooted();      // first open: boot chips + first search
    }
    renderReqFeed();
}
function closeFeed() {
    const pop = $('reqfeed-pop');
    if (!pop || !feedOpen) return;
    feedOpen = false;
    pop.classList.remove('modal-overlay');
    pop.removeEventListener('click', feedBackdrop);
    pop.__upliftModalClose = null;
    document.activeElement && document.activeElement.blur();
}
function feedBackdrop(ev) { if (ev.target === $('reqfeed-pop')) closeFeed(); }
/* The Activity-header opener binds HERE (module owner), not in uplift.js:
   uplift.js reassigns _feedGlue wholesale at load, an Object.assign here
   would not survive it, and the popup belongs to this module's contract.
   #reqfeed-close binds in uplift_reqsearch.js's control binder (same
   element lifecycle as SEARCH/LIVE). */
function bindFeedOpener() {
    const btn = $('btn-reqfeed');
    if (!btn || btn.dataset.bound) return;
    btn.dataset.bound = '1';
    btn.onclick = openFeed;
}
if (document.readyState === 'loading')
    document.addEventListener('DOMContentLoaded', bindFeedOpener);
else bindFeedOpener();

function renderReqFeed() {
    if (window.Uplift.reqSearch.searchOn) return;   // search results own the list until LIVE
    if (!feedOpen) return;                          // popup closed: rows update in the Map only
    const list = $('reqfeed');
    const rows = [...reqFeedRows.values()];
    const activeN = rows.filter(r => ['queued','prefilling','generating'].includes(r.state)).length;
    // ISSUE-7: header count — what the session tracks and what's active.
    // (What's actually drawn is in the list footer, per page/box fit.)
    $('reqfeed-sub').textContent = rows.length
        ? `${rows.length} tracked · ${activeN} active` : '';
    if (!rows.length) {
        const cur = list.querySelector('.empty');
        if (!cur) D.emptyMsg(list, C.t('uplift.feed.empty'));
        return;
    }
    // ISSUE-2 (feed order): sort by BIRTH, never by ts (last update). Rows
    // used to reshuffle on every SSE tick as their ts refreshed, so live
    // requests bounced around the list. Birth is the server's started_at
    // when known (ISSUE-8 — exact, survives refresh), first-seen client time
    // otherwise. Active rows own the top band (user: "live requests should
    // stay on top"), each band birth-ordered newest-first. A row's place
    // inside its band is fixed until page refresh (one request = one line).
    list.innerHTML = '';
    const active = [], done = [];
    for (const r of rows) {
        (['queued', 'prefilling', 'generating'].includes(r.state) ? active : done).push(r);
    }
    const birthOf = r => (r.startedAt ? r.startedAt * 1000 : (r.reqTs || r.ts || 0));
    const byBirth = (a, b) => birthOf(a) - birthOf(b);
    active.sort(byBirth); done.sort(byBirth);
    const sorted = active.reverse().concat(done.reverse()).slice(0, MAX_REQFEED);
    // ISSUE-7 (overflow + pagination): draw only what fits the card box —
    // rows adapt to its height (measured, ~30px typical) — and page the
    // rest behind a footer control. The old unbounded list painted past the
    // card border (the Events-card failure all over again). The box height
    // comes from the grid engine, never from content, so this cannot loop.
    // ISSUE-7: box height comes from the fixed grid item, not from content
    // (in MORE mode the list itself is stretched — clientHeight would lie).
    // available = card-pad inner height − the band above the list (header,
    // search bar). That distance is content-independent.
    let boxH = 0;
    const pad = list.closest('.card-pad');
    if (pad) {
        const pr = pad.getBoundingClientRect();
        const above = list.getBoundingClientRect().top - pr.top;
        boxH = Math.floor(pr.height - above);
    }
    boxH = boxH > 60 ? boxH : (list.clientHeight || 240);
    const rowH = list._rowH || 30;           // measured after first draw
    const wantAll = list._showAll === true;  // footer toggled: scroll instead
    // Pin the scroll box so content can never push past the grid box (the
    // Events-card overflow again); re-measured every fit render so a user
    // resizing the card adapts.
    list._boxH = boxH;
    list.style.maxHeight = boxH + 'px';
    let limit = sorted.length;
    if (!wantAll) {
        const foot = sorted.length ? 30 : 0;   // measured footer height
        limit = Math.max(1, Math.floor((boxH - foot) / rowH));
        limit = Math.min(limit, sorted.length);
    }
    const shown = sorted.slice(0, limit);
    for (const r of shown) {
        const row = document.createElement('div'); row.className = 'model-row';
        const badge = document.createElement('span');
        badge.className = `badge ${r.state.charAt(0).toUpperCase() + r.state.slice(1)}`;
        badge.textContent = r.state;
        if (r.origin === 'real') { badge.title = 'real traffic'; }
        // ISSUE-8: start time BEFORE the request id (user ask). HH:MM:SS,
        // server-side birth when known, first-seen time otherwise.
        const born = document.createElement('span');
        born.className = 'req-start';
        const bt = r.startedAt ? r.startedAt * 1000 : (r.reqTs || r.ts);
        born.textContent = bt ? new Date(bt).toLocaleTimeString('en-GB') : '--:--:--';
        born.title = r.endedAt
            ? C.tf('uplift.req.started_ended', 'started · ended') + ': '
              + new Date(r.endedAt * 1000).toLocaleTimeString('en-GB')
            : C.tf('uplift.req.started', 'started');
        const name = document.createElement('span');
        name.className = 'model-name';
        name.textContent = r.error ? `${r.id} — ${r.error}` : (r.origin === 'real' ? '◆ ' : '') + r.id;
        name.title = `${r.model} · ${r.id}`;
        const meta = document.createElement('span');
        meta.className = 'model-meta';
        const bits = [];
        if (r.prompt) bits.push(`in ${C.fmtCompact(r.prompt)}`);
        if (r.completion) bits.push(`out ${C.fmtCompact(r.completion)}`);
        if (r.tps) bits.push(`${r.tps.toFixed(0)} t/s`);
        meta.textContent = bits.join(' · ');
        row.append(badge, born, name, meta);
        if (r.loopHint) {                          // RL-4: sanctioned amber
            const chip = document.createElement('span');
            chip.className = 'spill miss';
            chip.textContent = 'LOOP?';
            chip.title = C.t('uplift.req.loop_hint');
            row.append(chip);
        }
        const insp = document.createElement('button');
        insp.type = 'button'; insp.className = 'se-btn act';
        insp.textContent = C.t('uplift.req.inspect'); insp.title = C.t('uplift.req.inspect_title');
        insp.onclick = () => FEG.openInspector(r.id);
        row.append(insp);
        if (['queued', 'prefilling', 'generating'].includes(r.state)) {
            const x = document.createElement('button');
            x.className = 'se-btn'; x.textContent = '✕'; x.title = 'Cancel request';
            x.onclick = async () => {
                try {
                    await D.postJson(`${API}/admin/api/requests/${encodeURIComponent(r.id)}/cancel`, {});
                    FEG.toast(C.t('uplift.toast.cancelled', {id: r.id.slice(0, 6)}));
                } catch (err) {
                    if (err.status === 501) { FEG.toast(C.t('uplift.toast.no_cancel_route')); return; }
                    FEG.toast(C.t('uplift.toast.cancel_failed', {msg: D.errText(err)}));
                }
                pollRequests();
            };
            row.append(x);
        }
        list.append(row);
    }
    // ISSUE-7 footer: how many rows fit vs exist, with a show-more toggle.
    if (sorted.length > shown.length || list._showAll) {
        const foot = document.createElement('div');
        foot.className = 'req-foot';
        const lab = document.createElement('span');
        lab.textContent = list._showAll
            ? C.tf('uplift.req.showing_all', 'showing all') + ` (${shown.length})`
            : `${shown.length} / ${sorted.length}`;
        const more = document.createElement('button');
        more.type = 'button'; more.className = 'se-btn act';
        more.textContent = list._showAll
            ? C.tf('uplift.req.show_fit', 'FIT BOX')
            : C.tf('uplift.req.show_more', 'MORE');
        more.onclick = () => { list._showAll = !list._showAll; renderReqFeed(); };
        foot.append(lab, more);
        list.append(foot);
    }
    // Measure a real row every draw so later fits adapt exactly (font/skin
    // sizes differ and can change when a skin is applied mid-session).
    if (list.firstElementChild && list.firstElementChild.offsetHeight)
        list._rowH = list.firstElementChild.offsetHeight;
}
function upsertReq(id, patch) {
    const prev = reqFeedRows.get(id) || { prompt: 0, completion: 0 };
    // reqTs = first-seen birth stamp (immutable). Feed ordering keys on it
    // so a row never moves when its counters/state tick (issue 2).
    reqFeedRows.set(id, Object.assign({}, prev, patch,
        { id, ts: Date.now(), reqTs: prev.reqTs || Date.now() }));
    if (reqFeedRows.size > MAX_REQFEED * 3) {
        const sorted = [...reqFeedRows.entries()].sort((a, b) => (b[1].ts || 0) - (a[1].ts || 0));
        for (const [id2, r] of sorted.slice(MAX_REQFEED)) {
            if (['complete', 'error'].includes(r.state)) reqFeedRows.delete(id2);
        }
    }
    if (window.Uplift.reqSearch.searchOn) return;   // search results own the list while active
    renderReqFeed();
}
function pushServerEvent(ev) {
    if (ev.type === 'request') {
        const patch = { state: ev.state, model: ev.model, origin: ev.origin };
        if (ev.prompt !== undefined) patch.prompt = ev.prompt;
        if (ev.completion !== undefined) patch.completion = ev.completion;
        if (ev.tps !== undefined) patch.tps = ev.tps;
        if (ev.loop_hint !== undefined) patch.loopHint = ev.loop_hint;
        // IN-FLIGHT terminal labels: DONE vs ABORTED vs REFUSED keys off
        // finish/error_code, not the coarse complete|error state.
        if (ev.finish !== undefined) patch.finish = ev.finish;
        if (ev.error_code !== undefined) patch.errorCode = ev.error_code;
        if (ev.error) patch.error = ev.error;
        // ISSUE-8: server lifecycle stamps ride along (epoch seconds).
        if (ev.started_at !== undefined) patch.startedAt = ev.started_at;
        if (ev.ended_at !== undefined) patch.endedAt = ev.ended_at;
        upsertReq(ev.id, patch);
        // one Events-card line per request, state updated in place (issue 2)
        pushFeed([{ kind: 'requests', reqKey: 'req:' + ev.id,
                    text: `${ev.origin === 'real' ? '◆ ' : ''}${ev.id.slice(0, 6)} → ${ev.state}` }],
                  e => e.reqKey || null);
    } else if (ev.type === 'model-load') {
        pushFeed([{ kind: 'model-add', model: ev.id, text: C.t('uplift.feed.load_requested', {model: ev.id}) }]);
    } else if (ev.type === 'model-unload') {
        pushFeed([{ kind: 'model-remove', model: ev.id, text: C.t('uplift.feed.unload', {model: ev.id}) }]);
    } else if (ev.type === 'model-ready') {
        pushFeed([{ kind: 'model-add', model: ev.id, text: C.t('uplift.feed.ready', {model: ev.id}) }]);
    } else if (ev.type === 'settings') {
        pushFeed([{ kind: 'requests', text: C.t('uplift.feed.settings_changed', {model: ev.id, keys: ev.changed.join(', ')}) }]);
    } else if (ev.type === 'mock-reset') {
        pushFeed([{ kind: 'requests', text: C.t('uplift.feed.gw_reset') }]);
    }
}
/* ACT-SLEEP-1 (user report 2026-10-19: "Activity looks like it sleeps even
   when the tab is focused"): the HANG-1 gate read focus wrong. Clicking
   into an embedded classic page (Chat/Bench/Cluster iframe) fires a window
   BLUR for the parent (measured live in Chrome: blur fired, activeElement
   became IFRAME) — and some browsers ALSO flip document.hasFocus() to false
   while a nested frame holds focus. The user is unmistakably IN the tab in
   that moment, yet the old gate called it audience-less, closed the stream,
   and left the Activity card on the slow FEED-1 poll. So presence is now
   one named question with iframe tolerance, used by every gate here. */
function audienceHere() {
    if (document.hidden) return false;
    if (document.hasFocus()) return true;
    const ae = document.activeElement;
    return !!(ae && ae.tagName === 'IFRAME');   // focus inside an embed = still watching
}
function connectEventStream() {
    if (sseSource || !window.EventSource) return;
    // HANG-1 (budget, unchanged): the live stream belongs to the tab the
    // user is WORKING IN. Hidden stays closed (SSE-PAUSE-1); tabs without
    // an audience close too — a browser allows ~6 concurrent connections
    // PER ORIGIN over HTTP/1.1 (uvicorn serves h11; no multiplexing), and
    // every open dashboard holds TWO forever streams (requests + metrics
    // feed), so three fully-streaming tabs already starve the fourth's
    // page load (measured: 4th tab load stalls >25 s). FEED-1's 10 s poll
    // covers audience-less tabs; a reopen replays from the ring and
    // catch-up-polls, so no transition is lost. ACT-SLEEP-1 fixed WHO
    // counts as the audience (iframe focus included), not the budget.
    if (!audienceHere()) return;
    // R12-3: native oMLX now serves /admin/api/requests/stream (sampled
    // from scheduler snapshots); the gateway keeps its own SSE unchanged.
    try {
        sseSource = new EventSource(`${API}/admin/api/requests/stream`);
        // ACT-SLEEP-1 (frame liveness): the stream used to be silent while
        // idle, so a half-open socket (sleep/wake, Wi-Fi change, board
        // killed hard) kept readyState OPEN forever, sseOpen() kept saying
        // "streamed", the FEED-1 poll stayed suppressed — and Activity
        // slept with a healthy-looking tab. The server now pushes a small
        // tick frame every ~15 s; every received frame stamps lastFrameAt,
        // and feedWatchdog() treats long silence as a dead link.
        sseSource.onopen = () => { lastFrameAt = Date.now(); pollRequests(); };
        sseSource.onmessage = e => {
            lastFrameAt = Date.now();
            try { pushServerEvent(JSON.parse(e.data)); } catch (_) {}
        };
        sseSource.onerror = () => { /* EventSource retries on its own */ };
    } catch (_) { sseSource = null; }
}
/* SSE-PAUSE-1: EventSource is NOT throttled like timers, so a hidden tab
   kept receiving the 1 s sampling tick — the server worked for an absent
   viewer, transitions still rebuilt the whole request list per event, and a
   suspended tab landed its TCP backlog in one burst on return (hundreds of
   full renderReqFeed passes = the resume freeze; every interval poll already
   self-gates on document.hidden, this was the odd one out). Close while
   hidden; on resume reopen and catch up with pollRequests() from the
   server ring — no transition is lost, and the hidden tab costs nothing. */
addEventListener('visibilitychange', () => {
    if (document.hidden) {
        if (sseSource) { sseSource.close(); sseSource = null; }
    } else {
        connectEventStream();
        pollRequests();
    }
});
/* HANG-1 (kept for the request stream): the audience decides who owns the
   slot — a window leaving frees it for whatever tab the user opened next,
   arrival takes it back and catches up (ring replay on connect + onopen
   poll, same contract as the visibility resume). ACT-SLEEP-1: blur checks
   the audience BEFORE releasing — the same blur event fires for "user left
   the window" AND for "user clicked into an embedded classic page", and
   only the first is a real departure. The check is deferred one task so
   activeElement has settled by then. */
addEventListener('focus', () => {
    connectEventStream();
    if (!sseOpen()) pollRequests();
});
addEventListener('blur', () => {
    setTimeout(() => {
        if (!audienceHere() && sseSource) { sseSource.close(); sseSource = null; }
    }, 0);
});
/* FEED-1: the periodic fallback poll (uplift_boot) asks this before
   firing. Direct pollRequests() calls (cancel action, resume catch-up)
   stay unconditional — an OPEN stream already replays the gap. */
const sseOpen = () => !!(window.EventSource && sseSource
    && sseSource.readyState === EventSource.OPEN);

/* ACT-SLEEP-1 (watchdog): one tick every FEED-1 interval, replacing the
   bare poll. Three jobs the old chain could not do:
   - repair the half-open socket: an OPEN stream silent for SILENCE_MS
     (3x the server's ~15 s tick budget) is a dead link the browser still
     believes — close it, let the reconnect below (or the poll) take over;
   - RE-CREATE a stream EventSource gave up on permanently (a 401/500 on
     its internal retry closes it for good; nothing else re-opened it
     except a blur/focus cycle — that was the second 'sleeps even when
     focused' path);
   - poll exactly when no live stream carries the data (audience-less tab,
     refused connect, broken connect), preserving the FEED-1 cadence. */
const SSE_SILENCE_MS = 60_000;
let lastPollAt = 0;   // POLL-BATCH-2: the fallback poll stays on a 10 s cadence
                      // even though the watchdog chain itself ticks faster (repair
                      // is cheap; the traffic-generating poll is not).
function feedWatchdog() {
    if (document.hidden) return;
    if (sseOpen() && Date.now() - lastFrameAt > SSE_SILENCE_MS) {
        sseSource.close(); sseSource = null;
    }
    // a permanently-closed source must be detached FIRST — connectEventStream
    // treats any surviving reference (even CLOSED) as "already connected".
    if (sseSource && sseSource.readyState === EventSource.CLOSED) sseSource = null;
    if (!sseSource) {
        lastFrameAt = 0;   // a fresh connect re-stamps via onopen
        connectEventStream();
    }
    if (!sseOpen() && Date.now() - lastPollAt >= 10_000) {
        lastPollAt = Date.now();
        pollRequests();
    }
}

async function pollRequests() {
    if (document.hidden) return;   // R12-3: native route now exists
    try {
        const d = await FEG.fetchJson(`${API}/admin/api/requests?limit=30`);
        for (const r of d.requests)
            upsertReq(r.id, { state: r.state, model: r.model, origin: r.origin,
                              prompt: r.prompt_tokens, completion: r.completion_tokens,
                              tps: r.tps, error: r.error, finish: r.finish,
                              errorCode: r.error_code,
                              startedAt: r.started_at, endedAt: r.ended_at });
    } catch (_) { /* gateway offline; feed keeps last state */ }
}


window.Uplift = window.Uplift || {};
window.Uplift.feed = {
    pushFeed, reactTo, gateMilestones, celebrate, milestoneQuip,
    milestoneFloor: S.milestoneFloor,
    renderReqFeed, pollRequests, connectEventStream, pushServerEvent, upsertReq,
    sseOpen, feedWatchdog, openFeed, closeFeed,
    get audienceHere() { return audienceHere(); },   // ACT-SLEEP-1 live probe
    get lastFrameAt() { return lastFrameAt; },
    get feedOpen() { return feedOpen; },
};
})();
