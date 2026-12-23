/* Item 5 (user 2026-10-10): the Request feed is a popup opened from the
   Activity card header, not a board block. Text-level drift test (same
   approach as modal-escape.test.cjs): the contracts that silently break
   in the browser if edited wrong.

   1. #reqfeed-pop must NOT carry modal-overlay statically in index.html —
      the global Escape handler in uplift_state.js removes EVERY open
      .modal-overlay; a static class would let the first stray Escape
      destroy the popup DOM for the whole session. openFeed() adds the
      class while open and closeFeed() takes it off.
   2. The popup lives OUTSIDE #grid (GridStack claims any .card inside it
      and the `cards` bind loop expects a .card-remove per board card).
   3. renderReqFeed is a no-op while the popup is closed (the boot cost
      the user complained about) — the data path (reqFeedRows, SSE/poll,
      the in-flight card's terminal labels) must stay untouched.
   4. The Activity header carries the opener; the feed module binds it.
   5. First-open lazy boot: openFeed calls reqSearch.ensureBooted (or a
      refresh run), and the reqsearch boot at DOMContentLoaded binds the
      controls WITHOUT fetching anything.
   6. Item 7: the stored-history default window is 2 h (chip ladder +
      chip-selection fallback), a remembered chip still wins. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const { STATIC_DIR } = require('./static-src.cjs');

const html = fs.readFileSync(path.join(STATIC_DIR, 'index.html'), 'utf8');
const feed = fs.readFileSync(path.join(STATIC_DIR, 'uplift_feed.js'), 'utf8');
const rs = fs.readFileSync(path.join(STATIC_DIR, 'uplift_reqsearch.js'), 'utf8');

test('live feed reuses one local clock for starts and ends across redraws', () => {
    let clocks = 0;
    class Clock extends Intl.DateTimeFormat {
        constructor(...args) { super(...args); clocks++; }
    }
    const element = () => ({ children: [], append(...nodes) { this.children.push(...nodes); } });
    const list = { ...element(), style: {}, closest: () => null,
        insertBefore(el, ref) {
            if (this.children.includes(el)) this.removeChild(el);
            this.children.splice(ref ? this.children.indexOf(ref) : this.children.length, 0, el);
        },
        removeChild(el) { this.children.splice(this.children.indexOf(el), 1); },
        set innerHTML(_) { this.children.length = 0; } };
    const nodes = { reqfeed: list, 'reqfeed-sub': {},
        'reqfeed-pop': { classList: { add() {} }, addEventListener() {} } };
    const window = { UpliftCore: require('../omlx_uplift/static/core.js'),
        UpliftDom: { $: id => nodes[id] },
        Uplift: { state: { reqFeedRows: new Map() }, reqSearch: {} } };
    // Run only the checked-in feed module, with no network or remote scripts.
    require('node:vm').runInNewContext(feed, { window, Intl: { DateTimeFormat: Clock },
        addEventListener() {}, document: { createElement: element, addEventListener() {} } });
    const api = window.Uplift.feed;
    api.upsertReq('a', { state: 'complete', startedAt: 100, endedAt: 112 });
    assert.strictEqual(clocks, 0, 'closed popup needs no formatter');
    api.openFeed();
    api.renderReqFeed();
    const born = list.children[0].children.find(n => n.className === 'req-start');
    assert.strictEqual(born.textContent, new Date(100000).toLocaleTimeString('en-GB'));
    assert.ok(born.title.endsWith(new Date(112000).toLocaleTimeString('en-GB')));
    assert.strictEqual(clocks, 1);
    const a = list.children[0];
    api.upsertReq('a', {state:'complete', startedAt:100, endedAt:112});
    assert.strictEqual(list.children[0], a, 'poll replay does not replace an unchanged row');
    api.upsertReq('b', {state:'generating', startedAt:80, loopHint:true});
    assert.strictEqual(list.children[1], a);
    const updates = [];
    window.Uplift._feedGlue = { refreshClient: id => updates.push(id) };
    api.pushServerEvent({ type: 'request', id: 'b', state: 'generating', client_ip: 'peer' });
    assert.deepEqual(updates, ['b']);
    assert.equal(window.Uplift.state.reqFeedRows.get('b').clientIp, 'peer');
    api.upsertReq('b', {completion:42});
    assert.match(list.children[0].children[3].textContent, /out 42/);
    assert.strictEqual(list.children[1], a);
    api.pushServerEvent({type:'request', id:'b', state:'complete', loop_hint:false});
    assert.deepEqual(updates, ['b', 'b'], 'clear the client without waiting for another stats snapshot');
    assert.strictEqual(list.children[0], a);
    assert.strictEqual(list.children[1].children.length, 5, 'cancel and loop chip removed');
    api.upsertReq('b', {startedAt:120});
    assert.strictEqual(list.children[1], a, 'corrected server birth reorders rows');
    window.Uplift.reqSearch.searchOn = true;
    list.innerHTML = '';
    api.upsertReq('b', {state:'error', error:'stopped'});
    assert.strictEqual(list.children.length, 0);
    window.Uplift.reqSearch.searchOn = false;
    api.renderReqFeed();
    assert.match(list.children[0].children[2].textContent, /stopped/);
    assert.strictEqual(list.children.length, 2);
});

test('closed live upserts need no search script; opening loads it once', async () => {
    const calls = [];
    const pop = {classList:{add(){}}, addEventListener(){}};
    const window = {UpliftCore: require('../omlx_uplift/static/core.js'),
        UpliftDom: { $: id => id === 'reqfeed-pop' ? pop : null,
            loadScript: async file => {
                calls.push(file);
                window.Uplift.reqSearch = {ensureBooted() { calls.push('boot'); this.searchOn = true; }};
            } }, Uplift: { state: { reqFeedRows: new Map() } }};
    // Execute the checked-in feed only, without network access.
    require('node:vm').runInNewContext(feed, { window, addEventListener() {}, document: {} });
    window.Uplift.feed.upsertReq('id', {state:'queued'});
    assert.deepStrictEqual(calls, []);
    await window.Uplift.feed.openFeed();
    assert.deepStrictEqual(calls, ['./uplift_reqsearch.js', 'boot']);
});

test('popup wrapper carries no static modal-overlay class and sits outside #grid', () => {
    const pop = html.match(/<div id="reqfeed-pop"[^>]*>/);
    assert.ok(pop, '#reqfeed-pop exists');
    assert.ok(!/modal-overlay/.test(pop[0]),
        'modal-overlay must be added only while OPEN (global Escape handler ' +
        'removes every open overlay — a static class = destroyed popup)');
    const gridStart = html.indexOf('<main id="grid"');
    const gridEnd = html.indexOf('</main>');
    const popPos = html.indexOf('id="reqfeed-pop"');
    assert.ok(gridStart >= 0 && gridEnd > gridStart);
    assert.ok(popPos > gridEnd,
        'the popup must live outside #grid (GridStack would claim its .card)');
});

test('feed renders only while the popup is open; data path untouched', () => {
    assert.match(feed, /if \(!feedOpen\) return;[^\n]*\n\s*const list = \$\('reqfeed'\);/,
        'renderReqFeed must no-op while closed');
    assert.match(feed, /feedOpen = true;\n\s*pop\.classList\.add\('modal-overlay'\)/,
        'openFeed adds the dialog class + routes Escape through closeFeed');
    assert.match(feed, /pop\.__upliftModalClose = closeFeed/,
        'Escape must reach the real teardown (hide, not remove)');
    // the Map/poll/SSE paths never check feedOpen (in-flight card needs them)
    assert.match(feed, /function upsertReq\(id, patch\) \{[\s\S]*?reqFeedRows\.set\(/);
});

test('Activity header owns the opener; the feed module binds it once', () => {
    assert.match(html, /id="btn-reqfeed"[^>]*data-i18n="uplift\.req\.feed_btn"/);
    assert.match(feed, /function bindFeedOpener\(\)[\s\S]*?\$\('btn-reqfeed'\)/);
    assert.match(feed, /btn\.dataset\.bound/);
});

test('stored-history boot is lazy and refreshes on reopen', () => {
    assert.match(rs, /function ensureBooted\(\) \{[\s\S]*?initReqSearch\(\)\.then\(\(\) => runReqSearch\(\)\)/);
    // DOMContentLoaded path binds controls only — no fetches behind the flag
    assert.match(rs, /function bootReqSearch\(\) \{\s*\n\s*bindReqSearchControls\(\);/);
    // openFeed: first open boots, later opens refresh an active search
    assert.match(feed, /if \(RS\.searchOn\) RS\.run\(\);[\s\S]*?else RS\.ensureBooted\(\);/);
});

test('default history window is 2h; remembered chip still wins', () => {
    assert.match(rs, /const REQ_DEFAULT_WIN = 7200;/);
    assert.match(rs, /\['2h', 7200\]/, 'the 2h chip must exist in the ladder');
    assert.match(rs, /kids\.find\(x => \+x\.dataset\.secs === REQ_DEFAULT_WIN\)/,
        'fresh default = the 2h chip, not the last (retention-wide) chip');
    assert.match(rs, /const want = loadReqWinPref\(\);[\s\S]*?kids\.find\(x => \+\w+\.dataset\.secs === want\)/,
        'U14: the remembered window keeps priority');
});
