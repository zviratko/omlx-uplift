'use strict';
// SYNC-1 run 52 (upstream ec8ba8e1 #5835): HTTPS listener with TLS settings.
//
// The schema half (GS_MAP entries, GS_LABELS literals, restart fields) is
// pinned in globalspec.test.cjs. This file pins the two behaviour mirrors the
// schema cannot see and the spec-box shape:
//
// (a) /admin/api/stats gained `scheme` and its `port` now SWITCHES to the
//     TLS port when the listener is on (get_server_stats). Classic renders
//     its API-endpoint rows and the Claude Code ANTHROPIC_BASE_URL from
//     stats.scheme + stats.port; uplift re-implements both surfaces, so a
//     TLS-on server must not keep advertising http://host:8000.
//
// (b) the GS_SPEC TLS box: four restart rows + the SAN note, ordered like
//     classic's card (enabled, port, cert_file, key_file, san_hint).
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const STATIC = path.join(__dirname, '..', 'omlx_uplift', 'static');
const GSPEC = require(path.join(STATIC, 'uplift_gspec.js'));
const read = (n) => fs.readFileSync(path.join(STATIC, n), 'utf8');
const UPLIFT = read('uplift.js');
const HELPER = read('uplift_helper.js');
const GSYS = read('uplift_gsys.js');

// ---- (a) Claude Code command: scheme from conn, fallback http -------------
test('run 52: claudeCodeCommand carries stats.scheme into ANTHROPIC_BASE_URL', () => {
    const https = GSPEC.claudeCodeCommand({ mode: 'local' },
        { host: '192.0.2.10', port: 8443, scheme: 'https', apiKey: 'k' });
    assert.ok(https.includes("ANTHROPIC_BASE_URL='https://192.0.2.10:8443'"), https);
    // pre-#5835 servers send no scheme: the old http shape must survive
    const http = GSPEC.claudeCodeCommand({ mode: 'local' },
        { host: 'h.example', port: 8000, apiKey: 'k' });
    assert.ok(http.includes("ANTHROPIC_BASE_URL='http://h.example:8000'"), http);
});
test('run 52: the helper card feeds stats.scheme into the Claude conn', () => {
    // ccConn is built from the polled stats - scheme must ride with host/port
    assert.match(HELPER,
        /const ccConn = \{ host: stats\.host, port: stats\.port,\s*\n?\s*scheme: stats\.scheme,/);
});
test('run 52: the API-endpoints card paints scheme + TLS-aware port from stats', () => {
    // server-info stays the plain HTTP port; the rows must prefer stats
    assert.match(UPLIFT, /let info = null, alias = '', conn = null;/);
    assert.match(UPLIFT,
        /const base = \(\(conn && conn\.scheme\) \|\| 'http'\) \+ ':\/\/'\s*\n\s*\+ dispHost\(\) \+ ':' \+ \(\(conn && conn\.port\) \|\| info\.port \|\| ''\)/);
    // the stats poll stores {scheme, port} and re-paints the rows
    assert.match(UPLIFT, /if \(d\) \{ conn = \{ scheme: d\.scheme, port: d\.port \}; paint\(\); \}/);
});

// ---- (b) the GS_SPEC TLS box ----------------------------------------------
test('run 52: GS_SPEC carries the TLS box between Auth and Models', () => {
    const hdr = [...GSYS.matchAll(/\{t: '(\w[\w ]*)'\}/g)].map(m => m[1]);
    assert.ok(hdr.includes('TLS'), 'TLS header missing: ' + hdr.join(','));
    assert.ok(hdr.indexOf('TLS') < hdr.indexOf('Models'), 'TLS must precede Models (classic nav order)');
    const box = GSYS.slice(GSYS.indexOf("{t: 'TLS'}"), GSYS.indexOf("{t: 'Models'}"));
    // classic's row order: enabled, port, cert_file, key_file + SAN note
    const flats = [...box.matchAll(/flat: '(tls_\w+)'/g)].map(m => m[1]);
    assert.deepStrictEqual(flats, ['tls_enabled', 'tls_port', 'tls_cert_file', 'tls_key_file']);
    for (const m of box.matchAll(/flat: '(tls_\w+)'[\s\S]{0,120}?opts: \{badge: true\}/g))
        assert.ok(m[1], m[1] + ' restart chip');
    assert.strictEqual((box.match(/opts: \{badge: true\}/g) || []).length, 4,
        'every TLS row carries the restart chip (classic badges the section)');
    // the port control mirrors classic's <input type=number min=1 max=65535>
    assert.match(box, /k: 'num', field: 'port', flat: 'tls_port', min: 1, max: 65535/);
    // SAN note row localizes through GS_LABELS.tls.san_hint
    assert.match(box, /L\.tls\.san_hint/);
});

// ---- locale batch ----------------------------------------------------------
test('run 52: uplift.gs.tls.* keys exist in all 11 locale files', () => {
    const dir = path.join(__dirname, '..', 'omlx_uplift', 'locales');
    const locs = fs.readdirSync(dir).filter(f => f.endsWith('.json'));
    assert.strictEqual(locs.length, 11);
    const KEYS = ['uplift.gs.title.tls', 'uplift.gs.tls.enabled', 'uplift.gs.tls.enabled_hint',
        'uplift.gs.tls.port', 'uplift.gs.tls.port_hint', 'uplift.gs.tls.cert_file',
        'uplift.gs.tls.cert_file_hint', 'uplift.gs.tls.key_file', 'uplift.gs.tls.key_file_hint',
        'uplift.gs.tls.san_hint'];
    for (const f of locs) {
        const d = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
        for (const k of KEYS)
            assert.ok(typeof d[k] === 'string' && d[k].length, f + ' missing ' + k);
    }
});
