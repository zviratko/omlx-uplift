/* UP-26 items 2+3 (FEAT-1 parity): Applications launch commands + the
   new-omlx-release nudge. Command templating and the update-check verdict
   are pure (uplift_gspec.js, required directly); the rendering/clipboard
   half in uplift_helper.js is source-shape-pinned. Classic refs:
   templates/dashboard/blocks/_applications.html, dashboard.js:3816-3849
   (shellQuote/claudeCodeCommand), 4230-4281 (_launchCmd + getters),
   1163-1186 (checkForUpdate + hourly timer), _navbar.html:11-22 (badge). */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { STATIC_DIR } = require('./static-src.cjs');

const G = require(path.join(STATIC_DIR, 'uplift_gspec.js'));
const helper = fs.readFileSync(path.join(STATIC_DIR, 'uplift_helper.js'), 'utf8');
const css = fs.readFileSync(path.join(STATIC_DIR, 'uplift.css'), 'utf8');
const boot = fs.readFileSync(path.join(STATIC_DIR, 'uplift_boot.js'), 'utf8');

/* ---- item 2: shellQuote / launch templating (classic 3816/4230) ------- */
test('shellQuote is POSIX-safe (classic verbatim)', () => {
    assert.strictEqual(G.shellQuote('plain'), "'plain'");
    assert.strictEqual(G.shellQuote(''), "''");
    assert.strictEqual(G.shellQuote(null), "''");
    assert.strictEqual(G.shellQuote("it's"), `'it'"'"'s'`);
    assert.strictEqual(G.shellQuote('a/b c'), "'a/b c'");
});
test('launchCommand: omlx prefix unquoted, custom prefix quoted', () => {
    assert.strictEqual(G.launchCommand('claude', {}), 'omlx launch claude');
    assert.strictEqual(G.launchCommand('codex'), 'omlx launch codex');
    assert.strictEqual(G.launchCommand('codex_app', {}), 'omlx launch codex_app');
    assert.strictEqual(
        G.launchCommand('hermes', { cliPrefix: '/usr/local/bin/omlx dev' }),
        "'/usr/local/bin/omlx dev' launch hermes");
});
test('launchCommand: openclaw rides the tools profile, vibe the model', () => {
    assert.strictEqual(G.launchCommand('openclaw', {}),
        'omlx launch openclaw --tools-profile coding');       // classic default
    assert.strictEqual(G.launchCommand('openclaw', { toolsProfile: 'messaging' }),
        'omlx launch openclaw --tools-profile messaging');
    assert.strictEqual(G.launchCommand('vibe', {}), 'omlx launch vibe'); // no model
    assert.strictEqual(G.launchCommand('vibe', { model: "big'model" }),
        `omlx launch vibe --model 'big'"'"'model'`);
});

/* ---- item 2: claudeCodeCommand (classic dashboard.js:3826) ------------ */
test('claudeCodeCommand cloud mode unsets the env (classic literal)', () => {
    const c = G.claudeCodeCommand({ mode: 'cloud' }, {});
    assert.ok(c.startsWith('env -u ANTHROPIC_BASE_URL -u ANTHROPIC_AUTH_TOKEN'));
    assert.ok(c.endsWith('-u CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC claude'));
});
test('claudeCodeCommand local mode: host/port + assigned models + LSP deny', () => {
    const c = G.claudeCodeCommand(
        { mode: 'local', opus_model: 'o', sonnet_model: 's', haiku_model: 'h' },
        { host: '192.0.2.20', port: 8000, apiKey: 'omlx-key' });
    assert.ok(c.includes("ANTHROPIC_BASE_URL='http://192.0.2.20:8000'"), c);
    assert.ok(c.includes("ANTHROPIC_AUTH_TOKEN='omlx-key'"));
    assert.ok(c.includes("ANTHROPIC_DEFAULT_OPUS_MODEL='o'"));
    assert.ok(c.includes("ANTHROPIC_DEFAULT_SONNET_MODEL='s'"));
    assert.ok(c.includes("ANTHROPIC_DEFAULT_HAIKU_MODEL='h'"));
    assert.ok(c.includes('API_TIMEOUT_MS=3000000'));
    assert.ok(c.includes('CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1'));
    assert.ok(c.endsWith('claude --disallowedTools LSP'));    // #2349 deny
});
test('claudeCodeCommand edges: default port, model placeholders, no key', () => {
    const c = G.claudeCodeCommand({}, { host: '0.0.0.0' });
    // 0.0.0.0 bind -> classic's displayHost placeholder (dashboard.js:3666)
    assert.ok(c.includes("ANTHROPIC_BASE_URL='http://your-ip-address:8000'"));
    assert.ok(c.includes("ANTHROPIC_DEFAULT_OPUS_MODEL='select-a-model'"));
    assert.ok(!c.includes('ANTHROPIC_AUTH_TOKEN'), 'unset key is omitted');
});
/* SYNC-1 fire 18 (upstream 579db64 #5055): the rendered command must never
   carry the API key — classic shows bullets on screen and copies the real
   thing. Uplift had the same exposure on its Claude Code row. */
test('f18: claudeCodeCommand mask variant hides the key, keeps the shape', () => {
    const conn = { host: '198.51.100.5', port: 8000, apiKey: 'omlx-secret-key' };
    const real = G.claudeCodeCommand({ mode: 'local' }, conn);
    const shown = G.claudeCodeCommand({ mode: 'local' }, conn, { mask: true });
    assert.ok(real.includes("ANTHROPIC_AUTH_TOKEN='omlx-secret-key'"));
    assert.ok(!shown.includes('omlx-secret-key'), 'the screen copy must be key-free');
    assert.ok(shown.includes("ANTHROPIC_AUTH_TOKEN='\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022'"),
        shown);
    // same command apart from the token: nothing else may drift
    assert.strictEqual(shown.replace("'\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022'",
        "'omlx-secret-key'"), real);
    const noKey = G.claudeCodeCommand({ mode: 'local' }, { host: 'h', apiKey: '' },
        { mask: true });
    assert.ok(!noKey.includes('ANTHROPIC_AUTH_TOKEN'), 'no key -> no token at all');
    assert.strictEqual(G.claudeCodeCommand({ mode: 'cloud' }, conn, { mask: true }),
        G.claudeCodeCommand({ mode: 'cloud' }, conn), 'cloud mode carries no key');
});
test('f18: the helper row renders the masked form and copies the real one', () => {
    assert.match(helper, /display: GSPEC\.claudeCodeCommand\(ccSec, ccConn, \{ mask: true \}\)/);
    assert.match(helper, /cmdLine\(c\.cmd, c\.display\)/);
    // the <code> text/title take the display variant; clipboard takes cmd.
    // Run 39 (upstream b1fbfff3 #5496) made `cmd` deferrable: the server no
    // longer puts the key in any polled GET, so the real command is built on
    // copy. A thunk must never reach the screen, and the copied value is the
    // RESOLVED text, not the function.
    assert.match(helper,
        /const shown = display === undefined \? \(thunk \? '' : cmd\) : display;/);
    assert.match(helper,
        /code\.textContent = shown;[\s\S]{0,900}navigator\.clipboard\.writeText\(text\)/);
    // the Claude row is the deferred one, and it fetches the stored key
    assert.match(helper, /\{ cmd: ccReal,/,
        'the Claude Code row must defer its command to copy time');
    assert.match(helper, /\/admin\/api\/auth\/api-key/,
        'the secret must come from the explicit POST classic added');
});
test('displayHostFor mirrors classic formatDisplayHost (dashboard.js:3655)', () => {
    assert.strictEqual(G.displayHostFor(''), '127.0.0.1');
    assert.strictEqual(G.displayHostFor('0.0.0.0'), 'your-ip-address');
    assert.strictEqual(G.displayHostFor('::'), 'your-ip-address');
    assert.strictEqual(G.displayHostFor('localhost'), '127.0.0.1');
    assert.strictEqual(G.displayHostFor('::1'), '[::1]');
    assert.strictEqual(G.displayHostFor('[::1]'), '[::1]');
    assert.strictEqual(G.displayHostFor('192.0.2.5'), '192.0.2.5');
});

/* ---- item 3: update-check verdict (classic dashboard.js:1163) --------- */
test('updateNudge maps the payload honestly, falls back to the repo URL', () => {
    assert.strictEqual(G.updateNudge(null), null);
    assert.strictEqual(G.updateNudge({ update_available: false }), null);
    const n = G.updateNudge({ update_available: true, latest_version: '0.9.9',
                              release_url: 'https://gh/releases/0.9.9' });
    assert.deepStrictEqual(n, { version: '0.9.9', url: 'https://gh/releases/0.9.9' });
    const f = G.updateNudge({ update_available: true });
    assert.strictEqual(f.version, '');
    assert.strictEqual(f.url, 'https://github.com/jundot/omlx');  // navbar fallback
});

/* ---- source pins: helper rendering + nudge boot ------------------------ */
test('helper renders per-row copy commands for the classic app set', () => {
    for (const tool of ['claude', 'codex', 'codex_app', 'opencode', 'openclaw',
                        'hermes', 'pi', 'vibe', 'copilot', 'dsh'])
        assert.ok(helper.includes(`launchCommand('${tool}'`), tool + ' row');
    assert.ok(helper.includes('claudeCodeCommand(ccSec'), 'env-form row');
    assert.ok(helper.includes("C.tf('status.integrations.copy_command_tooltip'"));
    // the model-assignment half already existed; commands feed off it
    assert.ok(helper.includes('cliPrefix: stats.cli_prefix'));
    assert.ok(helper.includes('toolsProfile: integ.openclaw_tools_profile'));
    assert.ok(helper.includes('model: integ.vibe_model'));
});
/* GROUPED (user 2026-11-01): "coding assistants should be grouped with
   their settings and the copy button, current layout makes no sense". The
   pickers and the commands used to be two lists to correlate by eye; every
   assistant is now ONE row carrying its settings and its command(s).
   Parent-edge chain pinned with order - a wired-but-never-appended row is
   invisible to every other gate here (see the append-omission lesson). */
test('each assistant row is built and appended in the order name, settings, command', () => {
    assert.match(helper, /const cliRows = document\.createElement\('div'\);/,
        'the grouped container exists');
    assert.match(helper, /cliRows\.className = 'cli-rows';/, 'cli-rows class');
    assert.match(helper, /row\.className = 'cli-row';/, 'cli-row class');
    assert.match(helper, /row\.append\(nm, ctl, cb\);/,
        'name, then settings, then the command column');
    assert.match(helper, /cliCard\.append\(cliHead, cliDl, cliNote, cliRows\);/,
        'the grouped rows are appended to the card');
    assert.match(helper, /cb\.append\(typeof c === 'string' \? cmdLine\(c\) : cmdLine\(c\.cmd, c\.display\)\)/,
        'every command rides its own line inside the row (string or '
        + '{cmd, display} — fire 18: the display half is what the screen sees)');
});
test('the split Applications strip is retired and stays retired', () => {
    // negative pins: the dead shape must not come back through a future
    // 'parity port'
    assert.ok(!helper.includes('up-appcmds'), 'no Applications wrapper node');
    assert.ok(!helper.includes('up-appcmd-name'), 'no name column in a cmd row');
    assert.ok(!helper.includes("'status.integrations.section_label'"),
        'the standalone Applications caption is gone');
    assert.ok(!helper.includes('cliGrid'), 'the picker-only grid is gone');
    assert.ok(!css.includes('.up-appcmds'), 'the retired Applications CSS is gone');
    assert.ok(!css.includes('.up-appcmd-name'), 'the retired name-column CSS is gone');
    // the command line itself survives with code + copy only
    assert.ok(/\.up-appcmd \{/.test(css), 'the cmd row keeps its rule');
    assert.ok(/\.up-appcmd code \{/.test(css), 'its code cell keeps its rule');
});
test('helper fetches the command inputs from the classic endpoints', () => {
    assert.match(helper, /HG\.fetchJson\(`\$\{API\}\/admin\/api\/stats`\)/);
    // claude_code section is kept alongside integrations (not dropped)
    assert.match(helper, /ccSec = gs\.claude_code \|\| \{\}/);
});
const nudge = boot.slice(boot.indexOf('function upUpdateCheck()'), boot.indexOf('/* UP-25'));
test('update nudge: hourly recheck, release link, separate from the build chip', () => {
    assert.match(nudge, /fetchJson\(`\$\{API\}\/admin\/api\/update-check`\)/);
    assert.match(nudge, /setInterval\(upUpdateCheck, 3600000\)/);   // classic 1178
    assert.ok(nudge.includes("C.tf('navbar.update_available'"));
    assert.match(nudge, /chip\.href = n\.url/);
    assert.match(nudge, /chip\.hidden = true/);       // silent on no-update/error
    // LANE GATE (owner 2026-11-22): the nudge must NOT self-start at script
    // load - boot arms it only when identity proves a non-dev board, because
    // a dev-lane box builds uplift-dev and cannot pull a vanilla release.
    assert.match(nudge, /function upUpdateArm\(devLane\) \{/);
    assert.match(nudge, /if \(upArmed \|\| devLane\) return;/);
    assert.ok(!helper.includes('upUpdateArm'));
    assert.match(boot, /upUpdateArm\(!!\(d && d\.dev\)\)/);
    assert.match(boot, /upUpdateArm\(false\)/);        // identity unreadable: vanilla behavior
    // the ::before arrow is a CSS escape - one backslash; the double-escaped
    // form painted the literal '\2191' (user screenshot 2026-11-22)
    assert.match(css, /content: "\\2191";/);
    assert.ok(!/content: "\\\\2191"/.test(css), 'no double-escaped arrow');
    // own-build chip (uplift_boot.js #logo-build) is NOT touched here
    assert.ok(!/getElementById\(['"]logo-build|'logo-build'\)/.test(nudge),
        'dev-keg flag stays separate');
    // kit fetchJson, not a bare fetch — the raw-fetch gate does not apply
    assert.ok(!/(^|[^.\w])fetch\(/.test(nudge), 'no raw fetch() in nudge');
});
test('nudge anchors into the header chips and survives a missing header', () => {
    assert.match(nudge, /document\.getElementById\('chip-uptime'\)/);
    assert.match(nudge, /if \(!host\) return;   \/\/ no header chips/);
    assert.match(nudge, /insertAdjacentElement\('afterend', chip\)/);
});
