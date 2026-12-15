/* UX 2026-12 (board + settings): source-shape pins for the board-wide chart
window bar, the hover-revealed per-card chips, the gear popover cleanup and
the Server Settings find box with the sticky save bar. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const rd = f => fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', f), 'utf8');
const HTML = rd('index.html'), CH = rd('uplift_charts.js'), CSS = rd('uplift.css'),
      GS = rd('uplift_gsys.js'), UJ = rd('uplift.js');

test('board bar: one chip row bound to the global window, rendered with the card rows', () => {
    assert.match(HTML, /<div id="board-bar" role="toolbar">[\s\S]*?<div class="bb-chips" id="board-window"><\/div>/);
    assert.match(CH, /b\.onclick = \(\) => setGlobalWindow\(sec\);/);
    assert.match(CH, /function renderCardTsRows\(force\) \{\s*renderBoardBar\(\);/);
    // the bar must not carry .ts-row, or the card-row loop would treat it as a card
    assert.doesNotMatch(HTML, /id="board-window"[^>]*ts-row|class="[^"]*ts-row[^"]*" id="board-window"/);
});

test('per-card chips fade in on hover; a card with its own window keeps them shown', () => {
    assert.match(CH, /row\.classList\.toggle\('ts-own', layout\.metricWin\[id\] !== undefined \|\| !!cardZoom\[id\]\);/);
    assert.match(CSS, /@media \(hover: hover\) \{\s*html\[data-tab="status"\] \.card h2 \.ts-row:not\(\.ts-own\) \{\s*opacity: 0;/);
    assert.match(CSS, /html\[data-tab="status"\] \.card:focus-within h2 \.ts-row \{ opacity: 1; \}/);
});

test('gear popover keeps view preferences only', () => {
    const pop = HTML.slice(HTML.indexOf('<div class="popover" id="layout-pop"'), HTML.indexOf('<div class="banner"'));
    for (const id of ['opt-window', 'opt-hide-debug', 'opt-retention-metrics', 'opt-retention-log'])
        assert.ok(!pop.includes(`id="${id}"`), `${id} left the popover`);
    assert.doesNotMatch(UJ, /\$\('opt-window'\)/);
    // moved, not dropped
    const logs = HTML.slice(HTML.indexOf('data-id="logs-page"'), HTML.indexOf('data-id="voices-page"'));
    assert.ok(logs.includes('id="opt-hide-debug"'), 'Hide DEBUG sits in the Logs filter bar');
    const usage = HTML.slice(HTML.indexOf('data-id="usage-page"'), HTML.indexOf('data-id="logs-page"'));
    assert.ok(usage.includes('id="opt-retention-metrics"') && usage.includes('id="opt-retention-log"'),
        'retention sits on the Usage page');
});

test('settings find box survives re-renders and the save bar is sticky', () => {
    assert.match(GS, /for \(const old of \[\.\.\.bar\.querySelectorAll\('\.se-tab'\)\]\) old\.remove\(\);/);
    assert.match(GS, /bar\.insertBefore\(b, search\);/);
    assert.match(GS, /if \(gsQuery\) gsApplySearch\(\);/);
    assert.match(GS, /if \(had && !gsQuery\) renderGlobalSettings\(\); else gsApplySearch\(\);/);
    assert.match(CSS, /#gs-savebar \{ position: sticky; bottom: 0;/);
});
