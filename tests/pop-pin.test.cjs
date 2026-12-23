/* POP-PIN + STALL-FREEZE (user 2026-10-10).

   POP-PIN ("values in some graphs do not draw current value for a while,
   then it pops into place - probably those that don't have a 2hz refresh?").
   Correct diagnosis: cards OUTSIDE the 2 Hz live ring (rate.*, and
   everything on >5m windows) draw from the stored series fetch, and two
   cache bugs made that path batch:

   1. TTL 10 s > the 5 s collector tick -> every refetch landed TWO new
      samples at once: the drawn tail sat up to 10 s in the past under a
      pinned x-range, drifted, then JUMPED.
   2. freshness stamped at RESPONSE time -> a slow query re-added its RTT
      to every cycle (measured 6.9 s fetch gaps even at TTL 4.5 s).
   3. (found by the 21:05 live case) a fetch whose promise never settles
      held the _fetching dedupe slot forever: cards froze at one tail for
      12+ minutes in a VISIBLE tab. Lease now carries a timestamp + seq.

   STALL-FREEZE (user 2026-10-10: "it would be better for the graphs not
   to move if they don't have data"): the x-range right edge and the
   union cutoff anchor to the NEWEST DRAWN point, not to Date.now().
   Motion only ever means "new data arrived"; a stalled chart holds
   still instead of sliding left into emptiness.

   Contracts (text-level, the module is a browser IIFE):
   - short-window TTL stays STRICTLY BELOW the 5 s collector tick;
   - cache.at is stamped before fetchJson fires; the success handler does
     not re-stamp; the failure handler keeps its response-time backoff;
   - the in-flight lease is timestamped (retriable after 20 s) and the
     release is ownership-checked (l.seq === seq);
   - pinnedXRange reads u.data (the instance uPlot passes to range
     callbacks), falling back to Date.now() only with no columns;
   - metricUnionCols derives its cutoff from the newest sample (seconds
     -> ms conversion present) and filters NON-destructively. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const { STATIC_DIR } = require('./static-src.cjs');

const src = fs.readFileSync(path.join(STATIC_DIR, 'uplift_charts.js'), 'utf8');
const TICK_MS = 5000;   // collector.py TICK_S

test('TAIL-1: fine windows stay live at POP-PIN cadence via incremental tails', () => {
    // (user 2026-10-14: "74 KB every 5 s — unacceptable") The old 4.5 s
    // TTL re-fetched the FULL window on nearly every livefeed draw tick —
    // that was the real 5 s clock. POP-PIN freshness (max one collector
    // sample per fetch) is now bought with a TAIL, not with bytes: the
    // fine windows keep ~4.5 s TTL but send after=<newest ts> and
    // merge-append the response; downsampled windows (server avg-buckets)
    // must re-fetch whole — slower.
    assert.match(src, /const ttl = tailOk \? (\d+)/,
        'tail (fine) windows keep an explicit short TTL');
    const m = src.match(/const ttl = tailOk \? (\d+)/);
    assert.ok(Number(m[1]) < 2 * TICK_MS,
        `tail TTL ${m[1]} must stay near the ${TICK_MS}ms collector period (that is the point of the tail)`);
    assert.match(src, /cardWindow\(id\) >= 604800 \? 60000 : 15000/,
        'non-tail windows: 7 d/30 d at 60 s, downsampled ones at 15 s');
    assert.match(src, /tailOk = cache\.full && cache\.maxTs > 0 && !cache\.tailBreak/,
        'tail must require a completed FULL fetch and no detected hole');
    assert.match(src, /&after=\$\{cache\.maxTs\.toFixed\(3\)\}/,
        'tail request must carry after=<newest held ts>');
    assert.match(src, /if \(d\.after !== undefined\)/,
        'response with after= must MERGE-APPEND, never Object.assign over the columns');
    assert.match(src, /tailBreak/,
        'a detected hole must trip tailBreak so the next fetch repairs with a full window');
});

test('GATED-TAIL: a full cache missing the requested key fetches the whole window', () => {
    // (handoff 2026-12-23) Gated cards (Power Draw, Temperature) are
    // fetched by probeGatedCards() AFTER the /latest round-trip, so on a
    // full-screen board the other cards' keys already filled
    // metricCache[w]. Tailing from maxTs then returned only points newer
    // than now: the card started empty and accumulated one point per
    // 5 s tick. after= is only valid when NOTHING the card asked for is
    // missing from the cache.
    const m = src.match(/const url = [\s\S]*?;\n/);
    assert.ok(m, 'the series URL construction must be present');
    const mk = new Function('API', 'key', 'w', 'tailOk', 'missing', 'cache',
                            m[0] + ' return url;');
    const cache = { maxTs: 1798016464.123 };
    const full = mk('API', 'k', '15m', true, true, cache);
    assert.ok(!full.includes('after='),
        'cache full but the requested key missing -> NO after= (full window)');
    const tail = mk('API', 'k', '15m', true, false, cache);
    assert.ok(tail.includes('after=1798016464.123'),
        'cache holds every requested key -> the tail still rides');
    const cold = mk('API', 'k', '15m', false, true, cache);
    assert.ok(!cold.includes('after='),
        'no completed full fetch -> no after=');
});

test('freshness stamps at REQUEST issue, not at response', () => {
    const fetchSite = src.slice(src.indexOf('_fetching.set(sk, { t: Date.now(), seq });'),
                                src.indexOf('_fetching.set(sk, { t: Date.now(), seq });') + 4500);   // TAIL-1: merge block grew the handler
    assert.ok(fetchSite.indexOf('cache.at = Date.now();')
              < fetchSite.indexOf('fetchJson('),
        'cache.at must be stamped BEFORE the request fires');
    const okHandler = fetchSite.slice(fetchSite.indexOf('.then('),
                                      fetchSite.indexOf('.catch('));
    assert.ok(!okHandler.includes('cache.at'),
        'the success handler must not re-stamp (that re-adds the RTT)');
    const catchHandler = fetchSite.slice(fetchSite.indexOf('.catch('));
    assert.match(catchHandler, /cache\.fails\+\+; cache\.at = Date\.now\(\);/,
        'failures still back off from the RESPONSE time (retry gap is real)');
});

test('in-flight lease is timestamped and ownership-released (STALE-LEASE)', () => {
    assert.match(src, /const _fetching = new Map\(\)/,
        '_fetching must be a Map (a bare Set cannot carry a lease time)');
    assert.match(src, /Date\.now\(\) - inflight\.t < \d+/,
        'an old lease must stop blocking retries');
    assert.match(src, /if \(l && l\.seq === seq\) _fetching\.delete\(sk\)/,
        'finally must release only its OWN lease');
});

test('pinnedXRange anchors on the newest DRAWN point, not the clock', () => {
    const m = src.match(/function pinnedXRange\(cardId\) \{[\s\S]*?\n\}/);
    assert.ok(m, 'pinnedXRange present');
    const body = m[0];
    assert.ok(body.includes('(u)'), 'range callback must take the uPlot instance');
    assert.ok(/u\.data/.test(body), 'must read u.data for the edge');
    assert.ok(body.indexOf('Date.now()') < body.indexOf('edge = d[d.length - 1]'),
        'Date.now() is the fallback; the drawn tail is the anchor');
    assert.ok(/return \[edge - w, edge\]/.test(body),
        'window keeps its width; only the edge moves');
});

test('metricUnionCols reuses alignment only for the same window, revision, live samples and cutoff', () => {
    // Run only the checked-in chart function, with a controllable wall clock.
    let now = 12000;
    const fn = src.match(/function metricUnionCols[\s\S]*?\n\}/)[0];
    const union = require('node:vm').runInNewContext(`(${fn})`, {
        metricServes: d => d.series, Date: { now: () => now },
    });
    const entry = {}, def = { series: [{key:'a'}, {key:'b'}] };
    const data = { a: [{ts:2,v:1},{ts:8,v:2}], b: [{ts:9,v:3}] };
    const draw = (win = 8000, ver = 1, live = {}) => union(def, data, win, entry, ver, live);
    const first = draw();
    first[1] = [99]; // smoothing/stacking replaces outer slots
    assert.strictEqual(draw()[0], first[0]);
    assert.deepStrictEqual([...draw()[1]], [1,2,null]);
    assert.deepStrictEqual([...draw(5000)[0]], [8000,9000]);
    data.a[1].v = 4;
    assert.deepStrictEqual([...draw(5000,2)[1]], [4,null]);
    const live = {a:{ts:[6000,10000],v:[5,6]}};
    const liveDraw = () => draw(5000,2,live);
    const x = liveDraw()[0];
    assert.deepStrictEqual([...x], [6000,9000,10000]);
    assert.strictEqual(liveDraw()[0], x);
    live.a.ts.shift(); live.a.ts.push(15000); live.a.v.splice(0,2,6,7);
    assert.deepStrictEqual([...liveDraw()[1]], [null,6,7]);
    now = 15000; // clock catches up: cutoff moves from 7s to 10s
    assert.deepStrictEqual([...liveDraw()[0]], [10000,15000]);
    live.a.v[0] = 8;
    assert.deepStrictEqual([...liveDraw()[1]], [8,7]);
    assert.deepStrictEqual([...draw(5000,2)[0]], [8000,9000]);
    def.series.reverse();
    draw(5000,2);
    def.series.pop();
    assert.strictEqual(draw(5000,2).length, 2);
});

test('metricUnionCols cutoff anchors on data and filters non-destructively', () => {
    const m = src.match(/function metricUnionCols\(def, data, winMs, entry, ver, live\) \{[\s\S]*?\n\}/);
    assert.ok(m, 'metricUnionCols present');
    const body = m[0];
    assert.match(body, /Math\.min\(newest \* 1000, Date\.now\(\)\)/,
        'edge = newest sample in MS (the s->ms conversion is the whole point)');
    assert.ok(!body.includes('.shift('),
        'cache arrays are SHARED across cards of one window group — no in-place trim');
    assert.match(body, /const cut = cols0\.map\(c => c\.filter/,
        'filter into a fresh array');
});
