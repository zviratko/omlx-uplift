/* ============================================================================
   PAT-TABLE: PATCHES — one row per patch (user ask 2026-10-19).
   Row anatomy: status lamp | ORIGIN (version + HEAD commit) | patch name
   (+details row: description, full origin, safeguards, per-version diffs) |
   status text | VANILLA checkbox (runs in the server at restart) | DEV
   checkbox (compiled into omlx-dev) | MANAGE dialog (version per surface:
   latest/auto-update or pinned; test; edit source; remove).
   The checkbox pair IS the scope+enable act (POST /patches/targets —
   (0,0) disables, keeping the last scope); the build-base picker rides the
   DEV column header (native select: compact closed, expands to the full
   line when opened); AUTO UPDATE is per patch, stored in the manifest so
   CLI, boot and every browser honour the same remembered choice.
   Every button hits a PAT-2 endpoint; nothing here writes the keg
   directly — changes land at the next restart (the .pth engine, PAT-3) or
   the next Build (the dev carrier). State chips reuse the cockpit-lamp
   vocabulary; the WARNING banner lights for needs_review/failed like an
   instrument flag. PT_DATA/PT_BUSY live in window.Uplift.state (declared
   before boot can reach pollPatches via applyTab — PAT-4 TDZ property
   preserved by load order). Plain script; loads AFTER uplift_state.js +
   domkit.js, BEFORE uplift.js; FE-1 takes toast/fetchJson from
   window.UpliftDom, currentTab/currentSub late-bind via
   window.Uplift._patchesGlue (live hash readers). Escape closes the
   dialog through the global frontmost-first handler (uplift_state.js) —
   this file never owns an Escape listener (modal-escape pin).
   Exports window.Uplift.patches {pollPatches, initPatchesPage, patchRow}.
   ========================================================================== */
(function () {
'use strict';
const C = window.UpliftCore;
const D = window.UpliftDom;
const S = window.Uplift.state;
const $ = D.$;
const API = S.API;
const PG = {
    toast: D.toast,
    fetchJson: D.fetchJson,
    get currentTab() { return window.Uplift._patchesGlue.currentTab; },
    get currentSub() { return window.Uplift._patchesGlue.currentSub; },
};
const PT_STATE_CLASS = {
    applied: 'pt-st-applied', pending: 'pt-st-pending',
    update_available: 'pt-st-update', needs_review: 'pt-st-warn',
    failed: 'pt-st-warn', obsolete: 'pt-st-dim', disabled: 'pt-st-dim',
    // the omlx-dev branch was re-cut WITHOUT this enabled patch (the
    // build's own verdict — dev board only, see mark_dev_applied)
    not_in_build: 'pt-st-warn',
};

function ptMsg(key, fb) { return C.tf(key, fb); }
/* The server stores patch details in English. The standing sentences are
   matched here and localized; anything else (gate errors, file names) is
   shown exactly as the server sent it. */
const PT_DETAILS = [
    [/^enabled . applies on the next server restart$/,
        'uplift.patches.detail.enabled_restart', 'enabled - takes effect at the next server restart', []],
    [/^enabled . applies on the next omlx-dev build$/,
        'uplift.patches.detail.enabled_build', 'enabled - takes effect in the next omlx-dev build', []],
    [/^disabled . nothing to restore \(never applied\)$/,
        'uplift.patches.detail.never_applied', 'disabled - nothing to restore (never applied)', []],
    [/^disabled . restores on (?:the )?next (?:server )?restart$/, 'uplift.patches.detail.disabled_next',
        'disabled - restores on next restart', []],
    [/^disabled . restores on the next omlx-dev build$/, 'uplift.patches.detail.disabled_build',
        'disabled - removed in the next omlx-dev build', []],
    [/^disabled . files restored$/, 'uplift.patches.detail.disabled_restored',
        'disabled - files restored', []],
    [/^retired from the patch catalog - .* (\d+) days after/, 'uplift.patches.detail.retired',
        'retired from the patch catalog - disabled; deleted by the first catalog sync {days} days after retirement unless you enable it', ['days']],
    [/^applied to the omlx-dev build sources as v(\S+) \(v(\S+) did not fit/, 'uplift.patches.detail.build_as',
        'applied to the omlx-dev build sources as v{v} (v{want} did not fit the current sources)', ['v', 'want']],
    [/^applied to the omlx-dev build sources \(the current sources already/, 'uplift.patches.detail.carried',
        'the current omlx-dev sources already contain this change', []],
    [/^applied to the omlx-dev build sources$/, 'uplift.patches.detail.build',
        'applied to the omlx-dev build sources', []],
    [/^applied to the running server/, 'uplift.patches.detail.running',
        'applied to the running server (a restart re-mounts it)', []],
    [/^dev scope . applied to the omlx-dev build/, 'uplift.patches.detail.dev_scope',
        'applies only to the omlx-dev build sources, not to the running server', []],
    [/^vanilla bytes restored here/, 'uplift.patches.detail.vanilla_restored',
        'original files restored here - omlx-dev includes the patch from its next build', []],
    [/^installed from catalog \(optional tier\)/, 'uplift.patches.detail.optional',
        'installed from the catalog as optional - not enabled', []],
    [/^validated, not enabled$/, 'uplift.patches.detail.not_enabled',
        'validated, not enabled', []],
    [/^validated, safeguards need approval$/, 'uplift.patches.detail.need_approval',
        'validated, safeguards need approval', []],
    [/^v(\S+) validated, awaiting the next server restart$/, 'uplift.patches.detail.await_restart',
        'v{v} validated, takes effect at the next server restart', ['v']],
    [/^v(\S+) validated, awaiting the next omlx-dev build$/, 'uplift.patches.detail.await_build',
        'v{v} validated, takes effect in the next omlx-dev build', ['v']],
    [/^(?:auto-apply held . )?safeguards need approval: (.+)$/, 'uplift.patches.detail.held',
        'not applied automatically - safeguards need approval: {codes}', ['codes']],
    [/^candidate v(\S+) fetched and validated$/, 'uplift.patches.detail.candidate',
        'new version v{v} fetched and validated', ['v']],
    [/^not yet validated$/, 'uplift.patches.detail.not_validated',
        'not yet validated', []],
];
function ptDetail(text) {
    const s = text || '';
    if (s === 'disabled') return '';                   // the state label says it
    if (s === 'removed from the curated catalog') return ptMsg('uplift.patches.retired_default', s);
    for (const [re, key, en, names] of PT_DETAILS) {
        const m = re.exec(s);
        if (!m) continue;
        const vars = {};
        names.forEach((n, i) => { vars[n] = m[i + 1]; });
        return C.tf(key, en, vars);
    }
    return s;
}
/* chip/lamp label for a server patch state; an unknown state keeps its name */
function ptStateLabel(state) {
    const s = state || '';
    return ptMsg('uplift.patches.state.' + s, s.replace(/_/g, ' ').toUpperCase());
}

/* PATCH-UI-1 (user 2026-12-17: "the browser sometimes shows an incorrect
   state"): the list is read from several places (page load, catalog sync,
   every action) and the answers can land out of order. Only the answer to
   the NEWEST read is drawn; an older one that lands later is dropped. */
let PT_READ_SEQ = 0;
async function pollPatches() {
    const seq = ++PT_READ_SEQ;
    try {
        const data = await PG.fetchJson(`${API}/uplift/api/patches`);
        if (seq !== PT_READ_SEQ) return;   // a newer read is on its way
        S.PT_DATA = data;
        renderPatches();
    } catch (e) {
        if (seq !== PT_READ_SEQ) return;
        const list = $('pt-list');
        if (list) list.innerHTML = '';   // clear-only assignment — safe
        if (list) {
            const d = document.createElement('div');
            d.className = 'empty';
            // a 401 means the admin session cookie is missing/expired for
            // THIS origin — 'API unavailable' sent people hunting servers
            const denied = !!(e && e.status === 401);
            d.textContent = (denied
                ? ptMsg('uplift.patches.load_auth', 'Sign in required - open /admin and log in, then reload')
                : ptMsg('uplift.patches.load_fail', 'Patches API unavailable'))
                + (denied ? '' : ' — ' + D.errText(e));
            list.append(d);
        }
    }
    ptAutoSyncCurated();
    // KEGID-3: patch actions change tree AND expected set — keep the
    // drift banner in step with the manifest.
    pollDoctor();
}

/* ---- curated catalog: no separate section (user ask 2026-09-30). ----
   The catalog is reconciled into the store automatically — default tier
   enabled, optional tier disabled — and every catalog patch then shows up
   as an ordinary row in the table, BUNDLED chip included. There is no
   "install" step to press; the sync runs once per page load and again
   when the user presses Check for updates. A dead network or a catalog
   hiccup is silent: the store we already have is authoritative for
   rendering. */
let PT_CURATED_SYNCED = false;
let PT_CURATED_BUSY = false;
// one details row open at a time (id); renderPatches re-opens exactly it
// so the open state survives re-renders until the user folds it
let PT_OPEN_DETAILS = null;
// the surface selection a held safeguard is waiting on ({id, runtime, dev})
let PT_PENDING_TARGETS = null;

async function ptAutoSyncCurated(force) {
    if (PT_CURATED_BUSY) return;
    if (PT_CURATED_SYNCED && !force) return;
    PT_CURATED_SYNCED = true;
    PT_CURATED_BUSY = true;
    try {
        const r = await ptApi('curated/sync', {});
        const rep = r.report || {};
        // a retirement repaints the card too (RETIRED chip + switched-off
        // lamps), exactly like an add does
        const changed = Object.values(rep)
            .filter(x => String(x.sync).startsWith('added') || x.rescope_failed
                         || x.sync === 'delisted' || x.sync === 'repointed'
                         || x.sync === 'pruned')
            .length;
        const notesEl = $('pt-curated-notes');
        if (notesEl) {
            const notes = r.notes || [];
            notesEl.hidden = !notes.length;
            notesEl.textContent = notes.join(' · ');
        }
        // A tier that could not be listed is NOT a note (user-machine report
        // 2026-10-29): the GitHub refusal only ever reached the muted
        // line under the table, so an update check that never ran looked
        // exactly like an update check that found nothing.
        const cw = $('pt-catalog-warn');
        if (cw) {
            const te = r.tier_error_text || '';
            cw.hidden = !te;
            cw.textContent = te
                ? ptMsg('uplift.patches.catalog_check_failed',
                        'Could not check the bundled patches for updates. '
                        + 'The patches you already have keep working. Press '
                        + 'Check for updates to try again.') + ' ' + te
                : '';
        }
        if (changed) {
            await pollPatches();   // bring the new rows in
            await ptRefreshCarrier();   // a widened scope may need a build
        }
    } catch (e) {
        // sync failed: keep rendering from the local store (silent by design)
    } finally {
        PT_CURATED_BUSY = false;
    }
}

function ptApi(path, body) {
    return PG.fetchJson(`${API}/uplift/api/patches/${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
    });
}

async function ptRefreshCarrier() {
    // Build-strip truth (DRIFT / NEEDS REBUILD chips) rides /dev/status,
    // NOT the patches view. Every store mutation that can move the enabled
    // build set (targets, remove, sync, check→obsolete/promote) must
    // re-read the carrier the moment it lands — a Remove that emptied the
    // drift set otherwise kept its stale DRIFT chip until a full page
    // refresh (user report 2026-10-19). pollDev repaints the strip AND
    // refills the rows (no cycle: the refill renders cached data, it
    // never re-fetches through here). Guard pollDev itself, not just
    // devpanel: an older panel bundle can load without it, and a missing
    // carrier read must never fail the action it follows (FE-5
    // graceful-no-op contract).
    const DP = window.Uplift.devpanel;
    if (DP && DP.pollDev) await DP.pollDev();
}
/* PATCH-UI-2 (user 2026-12-17: "it should be instant"): the carrier read
   (/dev/status) takes seconds, and every queued click used to wait for it.
   Actions now ask for ONE read that runs when the queue is empty; the
   rows themselves come from the fast /patches read. */
let ptCarrierWanted = false;
function ptRefreshCarrierSoon() {
    ptCarrierWanted = true;
    ptCarrierMaybe();
}
function ptCarrierMaybe() {
    if (!ptCarrierWanted || ptQueued > 0) return;
    ptCarrierWanted = false;
    ptRefreshCarrier().catch(() => { /* a missing carrier read never fails an action */ });
}

/* Patch actions run one at a time (the server serializes manifest writes
   too). A click while another action runs WAITS its turn instead of being
   dropped, and the clicked control shows that it is working until its own
   action ends. Usage: const done = await ptTurn(el); try {...} finally { done(); } */
let ptTail = Promise.resolve(), ptQueued = 0, ptLastPress = null;
document.addEventListener('pointerdown', e => {
    const el = e.target && e.target.closest && e.target.closest('button, input');
    ptLastPress = el ? { el, t: Date.now() } : null;
}, true);
function ptPressed() {
    return ptLastPress && Date.now() - ptLastPress.t < 2000 ? ptLastPress.el : null;
}
function ptMarkBusy(el) {
    if (!el || !el.isConnected) return () => {};
    const wasDisabled = el.disabled;
    el.disabled = true;
    el.classList.add('pt-working');
    el.setAttribute('aria-busy', 'true');
    let oldText = null;
    if (el.tagName === 'BUTTON') {
        oldText = el.textContent;
        el.textContent = ptMsg('uplift.patches.working', 'Working…');
    }
    return () => {
        el.classList.remove('pt-working');
        el.removeAttribute('aria-busy');
        if (oldText !== null) el.textContent = oldText;
        el.disabled = wasDisabled;
    };
}
async function ptTurn(el) {
    const prev = ptTail;
    let release;
    ptTail = new Promise(r => { release = r; });
    if (ptQueued > 0)
        PG.toast(ptMsg('uplift.patches.queued',
            'Waiting for the running patch action to finish…'), 3000);
    ptQueued++;
    S.PT_BUSY = true;
    const unmark = ptMarkBusy(el);
    await prev;
    let done = false;
    return () => {
        if (done) return;
        done = true;
        unmark();
        if (--ptQueued === 0) S.PT_BUSY = false;
        release();
        ptCarrierMaybe();
    };
}

async function ptAction(path, body, okMsg) {
    const done = await ptTurn(ptPressed());
    try {
        const r = await ptApi(path, body);
        if (okMsg) PG.toast(okMsg, 4000);
        if (r && r.reason) PG.toast(r.reason, 5000);
        await pollPatches();
        ptRefreshCarrierSoon();     // DRIFT/NEEDS REBUILD must not outlive
    } catch (e) {                  // the action that resolved them
        PG.toast(ptMsg('uplift.patches.action_fail', 'Patch action failed') +
              ': ' + D.errText(e), 6000);
    } finally {
        done();
    }
}

// Enable/promote with safeguard support: on HTTP 409 the backend lists the
// codes that need an explicit approval — we do NOT silently retry.
async function ptEnableWithApproval(p, approve, allowConflict) {
    const done = await ptTurn(ptPressed());
    try {
        const body = { id: p.id };
        if (approve) body.approve = approve;
        if (allowConflict) body.allow_conflict = true;
        let r = await ptApi('enable', body);
        if (r && r.conflicts) {
            if (!ptConflictConfirm(r)) {
                PG.toast(ptMsg('uplift.patches.conflict_kept',
                    'Nothing changed - the two patches collide'), 5000);
                await pollPatches();
                return;
            }
            body.allow_conflict = true;
            r = await ptApi('enable', body);
        }
        PG.toast(approve
            ? ptMsg('uplift.patches.approved_codes', 'approved: {codes}')
                  .replace('{codes}', (r.approved || []).join(', ') || approve)
            : enabledToast(p), 4000);
        await pollPatches();
        ptRefreshCarrierSoon();     // an enabled build patch changes what the
    } catch (e) {                  // branch must carry — re-judge drift now
        PG.toast(ptMsg('uplift.patches.approve_fail', 'Approval failed') +
              ': ' + D.errText(e), 6000);
    } finally {
        done();
    }
}

/* ---- the checkbox pair: scope AND enable in one act (PAT-TABLE). ----
   (0,0) disables keeping the last scope; a widening re-gates the newly
   used tree server-side; a held safeguard comes back 409 (err.status from
   the fetchJson kit) — the checkbox visibly reverts (re-render from the
   server truth) and the row's details OPEN with the approval buttons:
   the operator never hunts for where to approve.
   PATCH-UI-1: the click is a CHOICE kept in PT_PENDING until the server
   confirms it. Every redraw paints the choice with the pending look (a
   queued click no longer jumps back to the old state when another
   action's redraw lands), and a second click on a row whose round is
   still queued or running only updates the choice: the round sends the
   newest one, and runs again if the choice changed while it was in
   flight. PATCH-UI-3: a collision with another enabled patch comes back
   as {ok: false, conflicts} before anything is written; the user decides
   in a confirm dialog. */
const PT_PENDING = new Map();     // id -> {runtime, dev}: chosen, unconfirmed
const PT_PENDING_AUTO = new Map();  // id -> bool
const PT_ROUND = new Set();       // ids with a targets round queued/running
function ptConflictConfirm(r) {
    return confirm(ptMsg('uplift.patches.conflict_confirm',
        '{reason}.\n\nOK = switch it on anyway: the patch that applies second fails at the next restart or Build (Manage > Apply priority sets which one applies first). Cancel = leave it as it was.')
        .replace('{reason}', r.reason || ''));
}
async function ptSetTargets(p, runtime, dev, approve) {
    PT_PENDING.set(p.id, { runtime: !!runtime, dev: !!dev });
    ptPaintPending(p.id);
    if (PT_ROUND.has(p.id) && !approve) return;   // the queued round sends it
    PT_ROUND.add(p.id);
    const done = await ptTurn(ptPressed());
    let allowConflict = !!(approve && PT_PENDING_TARGETS
        && PT_PENDING_TARGETS.id === p.id && PT_PENDING_TARGETS.allowConflict);
    try {
        for (;;) {
            const want = PT_PENDING.get(p.id);
            if (!want) break;
            const body = { id: p.id, runtime: want.runtime, dev: want.dev };
            if (approve) body.approve = approve;
            if (allowConflict) body.allow_conflict = true;
            let r;
            try {
                r = await ptApi('targets', body);
            } catch (e) {
                PT_PENDING.delete(p.id);
                const held = (e && e.status === 409)
                    || /needs approval/i.test(D.errText(e));
                if (held) {
                    PT_PENDING_TARGETS = { id: p.id, runtime: want.runtime,
                                           dev: want.dev, allowConflict };
                    PT_OPEN_DETAILS = p.id;   // approvals must land in front of the eyes
                    PG.toast(ptMsg('uplift.patches.targets_hold',
                        'Safeguards flagged this change - approve it in the details row below'), 6000);
                } else {
                    PG.toast(ptMsg('uplift.patches.targets_fail',
                        'Target change failed') + ': '
                        + D.errText(e), 6000);
                }
                break;
            }
            if (r && r.conflicts) {
                if (ptConflictConfirm(r)) { allowConflict = true; continue; }
                PT_PENDING.delete(p.id);
                PG.toast(ptMsg('uplift.patches.conflict_kept',
                    'Nothing changed - the two patches collide'), 5000);
                break;
            }
            PT_PENDING_TARGETS = null;
            if (PT_PENDING.get(p.id) === want) {
                PT_PENDING.delete(p.id);
                if (r && r.ok && !(r.unchanged && !r.scope)) {
                    PG.toast(r.note ? r.note : targetsToast(r.scope, want.runtime, want.dev), 4500);
                }
                break;
            }
            // the choice changed while this one was in flight: a new
            // question, so a previous yes to a collision does not carry over
            approve = null;
            allowConflict = false;
        }
    } finally {
        PT_ROUND.delete(p.id);
        await pollPatches();   // the boxes show the server's truth again
        ptRefreshCarrierSoon();
        done();
    }
}
// repaint one row's boxes from the pending choice without a full redraw
function ptPaintPending(id) {
    const list = $('pt-list');
    if (!list || !list.children) return;
    const entry = [...list.children].find(c => c.dataset && c.dataset.pid === id);
    if (entry && entry._ptBoxes) entry._ptBoxes(true);
}

function targetsToast(scope, runtime, dev) {
    if (!runtime && !dev) {
        return ptMsg('uplift.patches.targets_off',
            'Cleared - original files return on the next restart');
    }
    if (runtime && dev) {
        return ptMsg('uplift.patches.targets_both',
            'Selected for both: applies at the next server restart and is '
            + 'included in the next omlx-dev build');
    }
    if (runtime) {
        return ptMsg('uplift.patches.targets_runtime',
            'Selected for the server - takes effect after the next restart');
    }
    return ptMsg('uplift.patches.targets_build',
        'Selected for omlx-dev - applies on the next Build');
}

// One display line per safeguard GROUP (mirrors the backend grouping):
// one line per code, then the advisory lines. One line per problem used to
// mean eight copies of the same 500-char rebuild hint.
// SIMPLIFY (user 2026-10-10): the line says WHAT the patch targets (kernels,
// files off the keg) — it must NOT list the affected paths. The per-file
// detail already lives in the diff view the row links to, and repeating it
// here buried the actual warning. Group size stays as a bare count prefix
// ('7 files: ...') so a big patch still reads bigger than a one-path flag.
function ptSafeguardLines(p) {
    const out = [];
    const ver = (p.versions || []).find(v => v.v === (p.desired_version ||
        Math.max(...(p.versions || []).map(x => x.v)))) || {};
    const sg = ver.safeguards || {};
    for (const grp of (sg.problems || []).concat(sg.advisories || [])) {
        out.push({ text: ptGroupLine(grp), code: grp.code });
    }
    if (ver.root_note) out.push({ text: ptMsg('uplift.patches.safeguard_note',
        'Root autodetected: {n}').replace('{n}', ver.root_note), code: null });
    return out;
}

// '<msg>' for one path, '<n> files: <msg>' for a group. No path list.
function ptGroupLine(grp) {
    const msg = grp.message || '';
    const paths = grp.paths || (grp.path ? [grp.path] : []);
    if (paths.length > 1) return C.tf('uplift.patches.n_files', '{n} files: {msg}', { n: paths.length, msg: msg });
    return msg;
}

// PAT-TABLE (user 2026-10-20): the ORIGIN cell names WHERE the patch
// comes from, condensed; the version line stays underneath.
function ptOriginText(src, p) {
    if (src.kind === 'github_pr' && src.repo) {
        return src.repo + (src.pr ? ' PR#' + src.pr : '');
    }
    const url = src.url || '';
    let m = url.match(/^https?:\/\/raw\.githubusercontent\.com\/([^/]+\/[^/]+)\/[^/]+\/(.+)$/);
    if (m) return m[1] + ' · ' + m[2].split('/').pop();
    m = url.match(/^https?:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/(\d+)/);
    if (m) return m[1] + ' PR#' + m[2];
    if (url) {
        const host = url.replace(/^https?:\/\//, '').split('/')[0];
        const tail = url.split('/').filter(Boolean).pop() || '';
        return host + (tail ? ' · ' + tail : '');
    }
    if (src.kind === 'upload' || (!url && p && p.versions)) {
        return ptMsg('uplift.patches.origin_upload', 'uploaded diff');
    }
    return src.kind || '—';
}
function ptCondensedOrigin(src, p) {
    if (src.kind === 'github_pr' && src.repo && src.pr) {
        return 'https://github.com/' + src.repo + '/pull/' + src.pr;
    }
    return src.url || null;
}

// the caret is the expand affordance — flip it with the details block
function ptPaintCarets() {
    const list = $('pt-list');
    if (!list) return;
    for (const e of list.querySelectorAll('.pt-entry'))
        if (e._ptCaret)
            e._ptCaret.textContent =
                (PT_OPEN_DETAILS === e.dataset.pid) ? '▴' : '▾';
}

function ptChip(text, cls, title) {
    const s = document.createElement('span');
    s.className = 'pt-chip ' + (cls || '');
    s.textContent = text;
    if (title) s.title = title;
    return s;
}

// PATCH-ZONE wording pass (user 2026-10-18): say WHAT LANDS WHERE, in
// plain effect words — no branch/commit/keg nouns. The effect differs by
// scope: a build-only patch lands when omlx-dev is next compiled; a
// runtime patch lands at the next server restart.
function enabledToast(p) {
    return (p && p.scope === 'dev')
        ? ptMsg('uplift.patches.enabled_toast_build',
                'Enabled - takes effect on the next omlx-dev build')
        : ptMsg('uplift.patches.enabled_toast',
                'Enabled - takes effect after the next server restart');
}

function renderPatches() {
    const d = S.PT_DATA;
    if (!d) return;
    const list = $('pt-list');
    list.innerHTML = '';   // clear-only assignment — safe

    // WARNING banner: any needs_review/failed patch (PAT-0 badge rule)
    const warn = $('pt-warn');
    warn.hidden = !d.warning;
    if (d.warning) {
        warn.textContent = ptMsg('uplift.patches.warn_banner',
            'WARNING: some patches no longer fit the installed files or failed to apply. The server runs without them until you fix or remove them.');
    }
    const ks = $('pt-killswitch');
    ks.hidden = !d.kill_switch_active;
    if (d.kill_switch_active) {
        ks.textContent = ptMsg('uplift.patches.killswitch_on',
            'Patch engine is OFF - the server runs unpatched files. Nothing was deleted; turn it back on with: omlx-uplift patch enable-all.');
    }

    // plain status line: patches loaded vs active (enabled) — the table
    // shows every patch once (PAT-TABLE; the two-zone split is retired).
    $('pt-sub').textContent = ptMsg('uplift.patches.counts',
        '{loaded} loaded · {active} active')
        .replace('{loaded}', d.patches.length)
        .replace('{active}', d.patches.filter(p => p.enabled).length);

    // SUB-ACTIONS (user 2026-10-27, third round): the AUTO-UPDATE header's
    // second line is a real checkbox — the SAME control as the per-row AUTO
    // ticks. checked = every patch auto-updates; mixed = indeterminate
    // (honest half-state the old "all" link could not show); no patches =
    // disabled. Clicking drives every row to the state the box shows.
    const allB = $('pt-auto-all');
    if (allB) {
        const n = d.patches.length;
        const on = d.patches.filter(p => p.auto_update).length;
        allB.checked = n > 0 && on === n;
        allB.indeterminate = on > 0 && on < n;
        allB.disabled = n === 0;
    }

    if (!d.patches.length) {
        const empty = document.createElement('div');
        empty.className = 'empty';
        empty.textContent = ptMsg('uplift.patches.none',
            'No runtime patches yet. Add a GitHub PR, URL, or upload a .diff below.');
        list.append(empty);
    }
    for (const p of d.patches) list.append(patchRow(p, d));
    ptPaintCarets();
    // FE-5 seam: dev panel lives in uplift_devpanel.js; lazy lookup so this
    // file works with the panel absent (graceful) and load order is free.
    const DP = window.Uplift.devpanel;
    if (DP) DP.renderDev();
}

/* ---- PAT-TABLE row: lamp | origin | name(+details) | status |           */
/*             VANILLA | DEV | MANAGE                                        */
function patchRow(p, view) {
    const entry = document.createElement('div');
    const bad = p.state === 'needs_review' || p.state === 'failed'
        || p.state === 'not_in_build';
    entry.className = 'pt-entry' + (bad ? ' pt-entry-warn' : '');
    entry.dataset.pid = p.id;

    const row = document.createElement('div');
    row.className = 'pt-row';

    // 1) status lamp — lit per the ONE state this board must show
    const lamp = document.createElement('span');
    lamp.className = 'pt-c-lamp pt-lamp '
        + (PT_STATE_CLASS[p.state] || 'pt-st-dim');
    lamp.title = ptStateLabel(p.state)
        + (ptDetail(p.state_detail) ? ' - ' + ptDetail(p.state_detail) : '');
    row.append(lamp);

    // 2) ORIGIN: WHO the patch came from, condensed (repo PR# / host · file
    //    / upload) with the tracked version + HEAD sha underneath — user
    //    2026-10-20: a column titled ORIGIN that only shows 'v1' is not
    //    telling where anything came from
    const ocell = document.createElement('span');
    ocell.className = 'pt-c-origin';
    const pSrc = p.source || {};
    const oline = document.createElement('span');
    oline.className = 'pt-origin-src';
    if (p.curated && !p.curated_adopted) {
        // BUNDLED names the ORIGIN (the curated catalog ships it), not the
        // state — it reads wrong among the status chips (user 2026-10-20)
        const tag = document.createElement('span');
        tag.className = 'pt-origin-tag pt-st-bundled';
        tag.textContent = ptMsg('uplift.patches.bundled_chip', 'BUNDLED');
        tag.title = ptMsg('uplift.patches.bundled_hint',
                          'Part of the curated catalog - updates automatically during sync');
        oline.append(tag);
    }
    const srcHref = ptCondensedOrigin(pSrc, p);
    if (srcHref) {
        const a = document.createElement('a');
        a.href = srcHref; a.target = '_blank'; a.rel = 'noopener';
        a.textContent = ptOriginText(pSrc, p);
        a.title = pSrc.url || srcHref;
        oline.append(a);
    } else {
        oline.textContent = ptOriginText(pSrc, p);
        oline.title = pSrc.url || '';
    }
    if (p.catalog_offer) {
        const tag = document.createElement('span');
        tag.className = 'pt-origin-tag pt-st-bundled';
        tag.textContent = ptMsg('uplift.patches.offer_chip', 'IN CATALOG');
        tag.title = ptMsg('uplift.patches.offer_hint',
            'This is your own copy. The catalog has a patch with the same name - open Manage to switch to it.');
        oline.append(tag);
    }
    ocell.append(oline);
    // 3) PATCH then 2) ORIGIN on screen: the user asked for the two columns
    //    exchanged (2026-10-25) — the patch name is what he scans for, the
    //    origin is supporting detail. Track widths travelled with the columns
    //    (see .pt-row), so ORIGIN keeps the wide track and PATCH the capped one.
    // version lives with the state now ('v1 APPLIED', user 2026-10-20)
    const effV = p.desired_version || p.latest_v || 0;
    const ent = (p.versions || []).find(v => v.v === effV)
        || (p.versions || []).slice(-1)[0] || {};

    // 3) PATCH: name; the details block (one open at a time) carries the
    //    description, full origin, per-version diffs, safeguards + approvals
    const pcell = document.createElement('span');
    pcell.className = 'pt-c-patch pt-name-cell';
    const name = document.createElement('button');
    name.type = 'button';
    name.className = 'pt-name';
    const nmTxt = document.createElement('span');
    nmTxt.textContent = p.id;
    const caret = document.createElement('span');
    caret.className = 'pt-caret';
    caret.textContent = '▾';
    name.append(nmTxt, caret);
    name.title = ptMsg('uplift.patches.expand_hint', 'show details');
    pcell.append(name);
    entry._ptCaret = caret;   // the details toggle flips this (bigger, clear)
    row.append(pcell);
    row.append(ocell);        // ORIGIN follows PATCH here (see note above)

    // 4) STATUS: state chip + honest extras; stays CLEAN while the patch
    //    simply tracks the latest (user: pins are named, not implied)
    const scell = document.createElement('span');
    scell.className = 'pt-c-status';
    const origin = document.createElement('button');
    origin.type = 'button';
    origin.className = 'pt-origin';
    origin.textContent = 'v' + (ent.v || effV || '—');
    if ((p.latest_v || 0) > (ent.v || effV)) {
        const nx = document.createElement('span');
        nx.className = 'pt-origin-next';
        nx.textContent = ' → v' + p.latest_v;
        origin.append(nx);
    }
    origin.title = (ent.source_head_sha
        ? String(ent.source_head_sha).slice(0, 12) + ' — ' : '')
        + ptMsg('uplift.patches.show_diff', 'show stored diff');
    origin.onclick = () => ptShowDiff(p.id, ent.v || effV);
    scell.append(origin);
    scell.append(ptChip(ptStateLabel(p.state),
        PT_STATE_CLASS[p.state] || 'pt-st-dim', ptDetail(p.state_detail)));
    if (p.delisted) {
        // RETIRED (user report 2026-11-02): the catalog no longer publishes
        // this patch, so uplift switched it off. Say that plainly - a bare
        // DISABLED chip read as a fault when the source URL started 404ing -
        // and name the one action left, which stays the operator's.
        scell.append(ptChip(ptMsg('uplift.patches.retired_chip', 'RETIRED'),
            'pt-st-warn',
            (ptDetail(p.delisted_reason)
                || ptMsg('uplift.patches.retired_default',
                         'removed from the curated catalog'))
            + ' - '
            + (p.delisted_prune_at
                ? ptMsg('uplift.patches.retired_hint',
                        'Switched off automatically; deleted after {date} unless you switch it back on')
                      .replace('{date}', p.delisted_prune_at)
                : ptMsg('uplift.patches.retired_kept',
                        'Kept because you switched it back on or adopted it; remove it when you no longer need it'))));
    }
    if (p.reversal) {
        scell.append(ptChip(ptMsg('uplift.patches.reversal_chip', 'REVERSAL'),
            'pt-st-reversal',
            ptMsg('uplift.patches.reversal_hint',
                  'Reverts an already merged change by applying the diff in reverse')));
    }
    if (p.source && p.source.insecure_tls) {   // UX-1 (SWEEP183 K): sticky
        scell.append(ptChip(ptMsg('uplift.patches.insecure_chip', 'INSECURE'),
            'pt-st-insecure',
            ptMsg('uplift.patches.insecure_hint',
                  'TLS verification is off when fetching this patch. Chosen when added, it also applies to every future update check.')));
    }
    if (p.keg_changed && p.enabled) {
        // RUNTIME-MOUNT: with two boards on one store, "not live here" has
        // two very different fixes — a restart re-mounts a pending patch,
        // but a per-keg apply FAILURE (this board's build moved away from
        // the patched context) needs a rebased patch version. Never tell
        // the operator to restart when restart is proven not to help.
        const failed = p.this_keg === 'error';
        scell.append(ptChip(ptMsg(failed ? 'uplift.patches.keg_failed'
                                        : 'uplift.patches.keg_changed',
                               failed ? 'REVIEW' : 'NEEDS RE-APPLY'), 'pt-st-warn',
            failed ? (p.this_keg_detail ||
                      ptMsg('uplift.patches.keg_failed_hint',
                            'This patch does not fit the installed server files. Restarting will not help - update the patch to match them first.'))
                   : ptMsg('uplift.patches.keg_changed_hint',
                           'The installed files changed (likely an update or reinstall), so this enabled patch is NOT in the running code. Restart the server to apply it again.')));
    }
    const sf = p.surfaces || {};
    if (sf.runtime && sf.runtime.pinned) {
        scell.append(ptChip(ptMsg('uplift.patches.pin_vanilla',
            'VANILLA: pinned v{v}').replace('{v}', sf.runtime.version),
            'pt-st-dim',
            ptMsg('uplift.patches.pin_hint',
                'This target is pinned to this version - updates will not change it until you unpin it')));
    }
    if (sf.build && sf.build.pinned) {
        scell.append(ptChip(ptMsg('uplift.patches.pin_dev',
            'DEV: pinned v{v}').replace('{v}', sf.build.version),
            'pt-st-dim',
            ptMsg('uplift.patches.pin_hint',
                'This target is pinned to this version - updates will not change it until you unpin it')));
    }
    row.append(scell);

    // 5+6+7) DEV / VANILLA / AUTO — the first pair is scope AND enable in
    // one act; AUTO is the per-patch tracking choice, remembered in the
    // manifest (was dialog-only; the user asked for it as a column)
    const vcb = document.createElement('input');
    vcb.type = 'checkbox';
    vcb.title = ptMsg('uplift.patches.box_vanilla_title',
        'runs in the server (vanilla + omlx-dev); applies at the next '
        + 'restart; unchecking restores the original files');
    const dcb = document.createElement('input');
    dcb.type = 'checkbox';
    dcb.title = ptMsg('uplift.patches.box_dev_title',
        'Compiled into omlx-dev - takes effect on the next Build');
    // the pair posts together so (0,0) can disable in ONE act; the promise
    // is returned so callers (and tests) can wait for the queued action
    vcb.onchange = () => ptSetTargets(p, vcb.checked, dcb.checked);
    dcb.onchange = () => {
        return ptSetTargets(p, vcb.checked, dcb.checked);
    };
    const acb = document.createElement('input');
    acb.type = 'checkbox';
    acb.title = ptMsg('uplift.patches.box_auto_title',
        'Auto-update: new verified versions apply automatically (saved on the server). Pinned targets stay on their pinned version.');
    acb.onchange = async () => {
        const want = acb.checked;
        PT_PENDING_AUTO.set(p.id, want);
        paintBoxes();
        const done = await ptTurn(acb);
        try {
            const r = await ptApi('auto', { id: p.id, enabled: want });
            if (r && r.promoted) {
                PG.toast(ptMsg('uplift.patches.auto_promoted',
                    'Auto-update ON - waiting v{v} is now queued')
                    .replace('{v}', r.desired_version || ''), 5000);
            } else if (want) {
                PG.toast(ptMsg('uplift.patches.auto_on',
                    'Auto-update ON - future versions apply automatically'),
                    4500);
            } else {
                PG.toast(ptMsg('uplift.patches.auto_off',
                    'Auto-update OFF - updates wait for you'), 4500);
            }
            if (PT_PENDING_AUTO.get(p.id) === want) PT_PENDING_AUTO.delete(p.id);
            await pollPatches();
        } catch (e) {
            PG.toast(ptMsg('uplift.patches.auto_fail',
                'Auto-update change failed') + ': '
                + D.errText(e), 5000);
            if (PT_PENDING_AUTO.get(p.id) === want) PT_PENDING_AUTO.delete(p.id);
            await pollPatches();
        } finally {
            if (PT_PENDING_AUTO.get(p.id) === want) PT_PENDING_AUTO.delete(p.id);
            paintBoxes();
            done();
        }
    };
    const fill = document.createElement('span');   // rides the 1fr track:
    fill.className = 'pt-c-fill';                  // grid items shift one
    const dcell = document.createElement('label');
    dcell.className = 'pt-c-dev';
    dcell.append(dcb);
    const vcell = document.createElement('label');
    vcell.className = 'pt-c-vanilla';
    vcell.append(vcb);
    const acell = document.createElement('label');
    acell.className = 'pt-c-auto';
    acell.append(acb);
    row.append(fill, dcell, vcell, acell);
    // PATCH-UI-1: the boxes show the server truth, or the user's pending
    // choice with the pending look until the server confirms it
    function paintBoxes() {
        const pend = PT_PENDING.get(p.id);
        const pa = PT_PENDING_AUTO.get(p.id);
        vcb.checked = pend ? pend.runtime : !!(sf.runtime && sf.runtime.checked);
        dcb.checked = pend ? pend.dev : !!(sf.build && sf.build.checked);
        acb.checked = pa !== undefined ? pa : !!p.auto_update;
        const tip = ptMsg('uplift.patches.pending_title',
            'Saving - waiting for the server to confirm');
        for (const [cell, on] of [[vcell, !!pend], [dcell, !!pend], [acell, pa !== undefined]]) {
            cell.classList.toggle('pt-pending', on);
            cell.setAttribute('aria-busy', on ? 'true' : 'false');
            cell.title = on ? tip : '';
        }
    }
    paintBoxes();
    entry._ptBoxes = paintBoxes;

    // 7) MANAGE dialog
    const mg = document.createElement('button');
    mg.type = 'button';
    mg.className = 'btn pt-manage-btn';
    mg.textContent = ptMsg('uplift.patches.manage', 'MANAGE');
    mg.onclick = () => ptManage(p);
    row.append(mg);

    entry.append(row);

    // ---- details block (hidden unless this id is the open one) ----
    const det = document.createElement('div');
    det.className = 'pt-det';
    det.hidden = PT_OPEN_DETAILS !== p.id;
    if (p.description) {
        const dsc = document.createElement('div');
        dsc.className = 'pt-det-desc';
        dsc.textContent = p.description;
        det.append(dsc);
    }
    // full origin: source line + per-version chips (click = diff)
    const src = document.createElement('div');
    src.className = 'pt-src';
    const s = p.source || {};
    let srcTxt;
    if (s.kind === 'github_pr') srcTxt = `github PR ${s.repo || ''}#${s.pr || ''}`;
    else if (s.kind === 'url') srcTxt = s.url || 'url';
    else srcTxt = ptMsg('uplift.patches.source_upload', 'uploaded file');
    src.textContent = srcTxt;
    if (s.url) {
        const a = document.createElement('a');
        a.href = s.url; a.target = '_blank'; a.rel = 'noopener';
        a.textContent = ' ↗';
        src.append(a);
    }
    det.append(src);
    const vers = document.createElement('div');
    vers.className = 'pt-vers';
    for (const v of (p.versions || []).slice().sort((a, b) => a.v - b.v)) {
        const isApplied = p.applied_v === v.v;
        const isDevApplied = p.dev_applied_v === v.v;
        const isDesired = p.desired_version === v.v;
        const isCandidate = !isDesired && v.v === (p.latest_v || 0);
        const chip = ptChip('v' + v.v + (isApplied ? ' ●'
            : isDevApplied ? ' ▲' : isDesired ? ' ◐' : ''),
            isApplied ? 'pt-st-applied'
                : (isCandidate && (p.state === 'update_available'
                    || (p.latest_v || 0) > (p.desired_version || 0)))
                    ? 'pt-st-update' : 'pt-st-dim',
            (v.fetched_at || '') + (v.source_head_sha
                ? ' · ' + v.source_head_sha.slice(0, 12) : ''));
        chip.style.cursor = 'pointer';
        chip.title = ptMsg('uplift.patches.show_diff', 'show stored diff')
            + ' — ' + chip.title;
        chip.onclick = () => ptShowDiff(p.id, v.v);
        vers.append(chip);
    }
    det.append(vers);
    if (p.inactive_reason) {
        const ir = document.createElement('div');
        ir.className = 'pt-detail';
        ir.textContent = ptDetail(p.inactive_reason);
        det.append(ir);
    }
    // safeguards: grouped problem lines, advisory lines, autodetected
    // root, rebuild command, per-code approvals (the note names the
    // EXCEPTIONS, not a blanket off). The approval box renders whenever
    // codes are HELD too — hiding the means while demanding it is not an
    // option (fixture-tested: requires_approval without stored lines).
    const sgLines = ptSafeguardLines(p);
    const approved = p.safeguard_always || [];
    const heldCodes = p.requires_approval || [];
    if (sgLines.length || approved.length || heldCodes.length) {
        const box = document.createElement('div');
        box.className = 'pt-safeguards';
        if (sgLines.length) {
            const t = document.createElement('div');
            t.className = 'pt-sg-title';
            t.textContent = ptMsg('uplift.patches.safeguard_problems',
                'Safeguards flagged this patch:');
            box.append(t);
            for (const l of sgLines) {
                const w = document.createElement('div');
                w.className = 'pt-advisories';
                w.textContent = '⚠ ' + l.text;
                box.append(w);
            }
        }
        if (p.kernel_rebuild_hint) {
            const rr = document.createElement('div');
            rr.className = 'pt-sg-rebuild';
            const lbl = document.createElement('span');
            lbl.textContent = ptMsg('uplift.patches.safeguard_rebuild',
                'Native kernel rebuild (required for real effect):');
            const cmd = document.createElement('code');
            cmd.textContent = p.kernel_rebuild_hint;
            cmd.title = C.tf('uplift.ui.click_to_copy', 'click to copy');
            cmd.onclick = () => { navigator.clipboard.writeText(cmd.textContent); };
            rr.append(lbl, document.createTextNode(' '), cmd);
            box.append(rr);
        }
        if (approved.length) {
            const a = document.createElement('div');
            a.className = 'pt-detail';
            a.textContent = '✓ ' + ptMsg('uplift.patches.approved_codes',
                'approved: {codes}').replace('{codes}', approved.join(', '));
            box.append(a);
        }
        const acts = document.createElement('div');
        if (heldCodes.length) {
            acts.className = 'pt-acts pt-sg-acts';   // flex gap — two adjacent
            const once = document.createElement('button');
            once.type = 'button';
            once.className = 'btn primary';
            once.textContent = ptMsg('uplift.patches.approve_once',
                'Apply once anyway');
            once.onclick = () => {
                const pend = PT_PENDING_TARGETS
                    && PT_PENDING_TARGETS.id === p.id
                    ? PT_PENDING_TARGETS : null;
                if (pend) ptSetTargets(p, pend.runtime, pend.dev, 'once');
                else ptEnableWithApproval(p, 'once');
            };
            const al = document.createElement('button');
            al.type = 'button';
            al.className = 'btn primary';
            al.textContent = ptMsg('uplift.patches.approve_always',
                'Always allow ({codes})')
                .replace('{codes}', heldCodes.join(', '));
            al.onclick = () => {
                const pend = PT_PENDING_TARGETS
                    && PT_PENDING_TARGETS.id === p.id
                    ? PT_PENDING_TARGETS : null;
                if (pend) ptSetTargets(p, pend.runtime, pend.dev, 'always');
                else ptEnableWithApproval(p, 'always');
            };
            acts.append(once, al);
            box.append(acts);
        }
        det.append(box);
    }
    // name toggle: fold the others, open THIS one (direct DOM, no flood)
    name.onclick = () => {
        if (det.hidden) {
            for (const el of $('pt-list').querySelectorAll('.pt-det'))
                el.hidden = true;
            det.hidden = false;
            PT_OPEN_DETAILS = p.id;
            det.scrollIntoView({ block: 'nearest' });
        } else {
            det.hidden = true;
            PT_OPEN_DETAILS = null;
        }
        ptPaintCarets();
    };
    entry.append(det);
    return entry;
}

/* ---- MANAGE dialog: per-surface version (latest/auto or pinned),       */
/* test, edit source, remove. Native selects; compact closed controls.     */
/* Escape rides the global handler (modal-escape pin: no listener here).   */
function ptManage(p) {
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    const box = document.createElement('div');
    box.className = 'modal nasa';
    const h = document.createElement('h3');
    h.textContent = p.id;
    h.append(ptChip(ptStateLabel(p.state),
        PT_STATE_CLASS[p.state] || 'pt-st-dim', ptDetail(p.state_detail)));
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'icon-btn';
    close.setAttribute('aria-label', C.tf('uplift.ui.close', 'Close'));
    close.textContent = '×';
    close.onclick = () => overlay.remove();
    h.append(close);
    box.append(h);


    // PAT-TABLE (user 2026-10-20): the dialog STAGES choices — pins write
    // nothing until SAVE; × / Esc / backdrop discard the draft. (AUTO
    // update left for its own table column.)
    const edits = {};        // target -> draft value ('' = latest)
    const acts = document.createElement('div');
    acts.className = 'pt-acts';
    const saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'btn primary';
    saveBtn.textContent = ptMsg('uplift.patches.manage_save', 'Save');
    saveBtn.disabled = true;
    saveBtn.onclick = async () => {
        const done = await ptTurn(saveBtn);
        try {
            for (const [t2, val] of Object.entries(edits)) {
                await ptApi('pin', { id: p.id, target: t2,
                    version: val ? parseInt(val, 10) : null });
            }
            PG.toast(ptMsg('uplift.patches.saved',
                'Saved - applies on the next restart or build'), 4000);
            overlay.remove();
            await pollPatches();
            await ptRefreshCarrier();
        } catch (e) {
            PG.toast(ptMsg('uplift.patches.pin_fail', 'Version pin failed')
                + ': ' + D.errText(e), 5000);
        } finally { done(); }
    };

    // per-surface version target: latest (auto) or pinned vN
    const SURFACES = [
        ['runtime', 'VANILLA',
         ptMsg('uplift.patches.surf_vanilla', 'VANILLA - the running server'),
         ptMsg('uplift.patches.surf_vanilla_hint',
             'applies at the next server restart')],
        ['build', 'DEV',
         ptMsg('uplift.patches.surf_dev', 'DEV - the omlx-dev build'),
         ptMsg('uplift.patches.surf_dev_hint',
             'included in the next omlx-dev build')],
    ];
    for (const [target, short, title, hint] of SURFACES) {
        const sec = document.createElement('div');
        sec.className = 'pt-mgr-surf';
        const lbl = document.createElement('div');
        lbl.className = 'pt-mgr-surf-head';
        const check = document.createElement('input');
        check.type = 'checkbox';
        check.checked = !!(p.surfaces && p.surfaces[target]
            && p.surfaces[target].checked);
        check.disabled = true;   // the table columns are the checkbox home
        const t = document.createElement('span');
        t.textContent = title;
        t.title = hint;
        lbl.append(check, document.createTextNode(' '), t);
        sec.append(lbl);
        const row2 = document.createElement('label');
        row2.className = 'pt-field';
        const nm = document.createElement('span');
        nm.textContent = ptMsg('uplift.patches.manage_version', 'version');
        const sel = document.createElement('select');
        const optLat = document.createElement('option');
        optLat.value = '';
        optLat.textContent = ptMsg('uplift.patches.pin_latest',
            'latest (auto update)');
        sel.append(optLat);
        for (const v of (p.versions || []).slice().sort((a, b) => b.v - a.v)) {
            const o = document.createElement('option');
            o.value = String(v.v);
            o.textContent = 'v' + v.v + ' — '
                + String(v.fetched_at || '').slice(0, 10)
                + (v.v === p.applied_v ? ' ●' : v.v === p.dev_applied_v ? ' ▲' : '');
            sel.append(o);
        }
        const pin = p.pins ? p.pins[target] : null;
        const initial = pin ? String(pin) : '';
        sel.value = initial;
        const note = document.createElement('span');
        note.className = 'pt-detail';
        const paintNote = () => {
            const eff = sel.value ? parseInt(sel.value, 10)
                                  : (p.desired_version || 0);
            const dirty = sel.value !== initial;
            if (dirty) edits[target] = sel.value;
            else delete edits[target];
            row2.classList.toggle('pt-dirty', dirty);
            saveBtn.disabled = !Object.keys(edits).length || S.PT_BUSY;
            if (!check.checked) {
                note.textContent = ptMsg('uplift.patches.surf_off',
                    'not selected');
            } else if (target === 'runtime') {
                note.textContent = (p.applied_v === eff && p.enabled)
                    ? ptMsg('uplift.patches.surf_runtime_live',
                        'v{v} is in the running files').replace('{v}', eff)
                    : ptMsg('uplift.patches.surf_runtime_pending',
                        'v{v} applies on the next server restart')
                        .replace('{v}', eff);
            } else {
                note.textContent = (p.dev_applied_v === eff && p.enabled)
                    ? ptMsg('uplift.patches.surf_build_live',
                        'v{v} is in the build sources').replace('{v}', eff)
                    : ptMsg('uplift.patches.surf_build_pending',
                        'v{v} applies on the next Build').replace('{v}', eff);
            }
            if (dirty) {
                note.append(document.createTextNode(' · '),
                    (() => { const d = document.createElement('b');
                        d.textContent = ptMsg('uplift.patches.unsaved',
                            'unsaved'); return d; })());
            }
        };
        paintNote();
        sel.onchange = paintNote;      // stage only — SAVE writes
        row2.append(nm, sel, note);
        sec.append(row2);
        box.append(sec);
    }

    // candidate waiting -> one honest Apply button (auto does it for you).
    // P1 (stress harness 2026-10-31): key on the DATA, not only the chip
    // state — a needs_review/failed card with a newer stored version used
    // to hide the row entirely (the state update was refused by the
    // transition gate), so the operator could not see or press Promote.
    const waitingCand = (p.latest_v || 0) > (p.desired_version || 0);
    if (p.state === 'update_available' || waitingCand) {
        const c = document.createElement('div');
        c.className = 'pt-mgr-cand';
        const cs = document.createElement('span');
        cs.textContent = ptMsg('uplift.patches.cand_note',
            'v{v} fetched and validated from the source')
            .replace('{v}', p.latest_v);
        const ap = document.createElement('button');
        ap.type = 'button';
        ap.className = 'btn primary';
        ap.textContent = ptMsg('uplift.patches.apply_now',
            'Apply v{v} now').replace('{v}', p.latest_v);
        ap.onclick = async () => {
            overlay.remove();
            await ptAction('promote', { id: p.id },
                ptMsg('uplift.patches.promoted',
                    'Promoted - applies on next omlx restart'));
        };
        c.append(cs, ap);
        box.append(c);
    }

    // P4 Apply priority: two enabled patches that change the same lines
    // apply in (priority, name) order — whoever goes first holds the lines
    // and the other reports the collision. The engines always sorted this
    // way; this control is what lets the OPERATOR choose the winner
    // instead of an alphabetical accident. Lower number applies first;
    // takes effect at the next restart (runtime) / Build (dev).
    const ordSec = document.createElement('div');
    ordSec.className = 'pt-mgr-cand';
    const ordLbl = document.createElement('span');
    ordLbl.textContent = ptMsg('uplift.patches.order_label',
        'Apply priority (lower applies first)');
    ordLbl.title = ptMsg('uplift.patches.order_hint',
        'When two enabled patches edit the same lines, the lower number applies first and the other reports a conflict');
    const ordIn = document.createElement('input');
    ordIn.type = 'number';
    ordIn.min = '0';
    ordIn.max = '9999';
    ordIn.value = String(p.order == null ? 100 : p.order);
    const ordBtn = document.createElement('button');
    ordBtn.type = 'button';
    ordBtn.className = 'btn';
    ordBtn.textContent = ptMsg('uplift.patches.order_set', 'Set priority');
    ordBtn.onclick = async () => {
        const done = await ptTurn(ordBtn);
        try {
            const r = await ptApi('order', { id: p.id,
                order: parseInt(ordIn.value, 10) });
            PG.toast(ptMsg('uplift.patches.order_saved',
                'Apply priority set to {n} - {w}')
                .replace('{n}', String(r.order))
                .replace('{w}', r.note || ''), 5500);
            await pollPatches();
        } catch (e) { PG.toast(String(e), 5000); }
        finally { done(); }
    };
    ordSec.append(ordLbl, ordIn, ordBtn);
    box.append(ordSec);

    const testBtn = document.createElement('button');
    testBtn.type = 'button';
    testBtn.className = 'btn';
    testBtn.textContent = ptMsg('uplift.patches.test', 'Test dry-run');
    testBtn.onclick = async () => {
        const done = await ptTurn(null);
        testBtn.disabled = true;
        const old = testBtn.textContent;
        testBtn.textContent = ptMsg('uplift.patches.testing', 'Testing…');
        try {
            const sms = p.surfaces || {};
            const t = sms.runtime && sms.runtime.checked ? 'runtime' : 'build';
            const r = await ptApi('test', { id: p.id,
                v: (sms[t] && sms[t].version) || undefined });
            const bad = (r.files || []).filter(f => f.status === 'fail')
                .map(f => f.path + ': ' + (f.reason || 'fail'));
            PG.toast(bad.length
                ? ptMsg('uplift.patches.test_fail', 'Dry-run FAILED')
                    + ': ' + bad.join('; ')
                : ptMsg('uplift.patches.test_ok',
                    'Dry-run OK - patch applies cleanly now'),
                bad.length ? 7000 : 4000);
            await pollPatches();
        } catch (e) { PG.toast(String(e), 5000); }
        finally { testBtn.textContent = old; testBtn.disabled = false; done(); }
    };
    const editBtn = document.createElement('button');
    editBtn.type = 'button';
    editBtn.className = 'btn';
    editBtn.textContent = ptMsg('uplift.patches.edit', 'Edit source');
    editBtn.onclick = () => {
        overlay.remove();
        ptEditSource(p);
    };
    const rmBtn = document.createElement('button');
    rmBtn.type = 'button';
    rmBtn.className = 'btn danger';
    // a catalog patch cannot be deleted for good (the next check re-adds a
    // removed entry) — the honest verb for it is Disable (user report
    // 2026-10-29: remove → the patch returned as pending). A RETIRED
    // catalog row is the exception: the catalog no longer names it, so
    // nothing re-adds it — the honest verb there is Remove (2026-11-03)
    rmBtn.textContent = (p.curated && !p.curated_adopted && !p.delisted)
        ? ptMsg('uplift.patches.disable', 'Disable')
        : ptMsg('uplift.patches.remove', 'Remove');
    rmBtn.onclick = async () => {
        if (p.curated && !p.curated_adopted && !p.delisted) {
            // one button, one verb, one truth (user 2026-10-29): the
            // confirm says exactly what OK does — disable. Catalog rows
            // cannot be deleted for good (a removed entry is re-added by
            // the next check), so this action is honest as Disable;
            // ownership got its own button next to this one.
            if (!confirm(ptMsg('uplift.patches.disable_curated_confirm',
                'This patch comes from the curated catalog, so removing it is not permanent: the next update check brings it back. OK = disable it (it stops applying on the next Build or restart and stays disabled). Cancel = keep it enabled.'))) return;
            // the server names the real outcome in its response — no
            // canned toast text here
            await ptAction('remove', { id: p.id }, null);
            overlay.remove();
            return;
        }
        if (!confirm(ptMsg('uplift.patches.remove_confirm',
            'Remove this patch? Uplift will restore the original files now.'))) return;
        await ptAction('remove', { id: p.id },
            ptMsg('uplift.patches.removed', 'Patch removed'));
        overlay.remove();
    };
    // ownership is its own verb, not a fork hidden inside the delete
    // dialog (user 2026-10-29): adopt = keep the patch as it is and cut
    // the catalog tie; only then does Remove really remove a catalog row
    let adoptBtn = null;
    if (p.curated && !p.curated_adopted) {
        adoptBtn = document.createElement('button');
        adoptBtn.type = 'button';
        adoptBtn.className = 'btn';
        adoptBtn.textContent = ptMsg('uplift.patches.adopt_btn',
                                     'Adopt as local');
        adoptBtn.onclick = async () => {
            if (!confirm(ptMsg('uplift.patches.adopt_confirm',
                'Adopting makes this patch yours: it stays installed '
                + 'exactly as it is, the catalog no longer updates or '
                + 'removes it, and you can remove it for good afterwards. '
                + 'OK = adopt, Cancel = do nothing.'))) return;
            await ptAction('curated/adopt', { id: p.id },
                ptMsg('uplift.patches.adopted', 'Patch adopted as local'));
            overlay.remove();
        };
    }
    if (p.catalog_offer) {
        // the same slot: a patch is either the catalog's or the user's
        adoptBtn = document.createElement('button');
        adoptBtn.type = 'button';
        adoptBtn.className = 'btn';
        adoptBtn.textContent = ptMsg('uplift.patches.offer_btn', 'Use catalog version');
        adoptBtn.onclick = async () => {
            if (!confirm(ptMsg('uplift.patches.offer_confirm',
                'Replace your copy with the catalog version? It then updates automatically. If the catalog version does not apply, your copy stays.'))) return;
            await ptAction('curated/use', { id: p.id }, null);
            overlay.remove();
        };
    }
    acts.append(saveBtn, testBtn, editBtn, ...(adoptBtn ? [adoptBtn] : []),
                rmBtn);
    box.append(acts);
    overlay.append(box);
    // backdrop click closes (same contract as every other dialog here)
    overlay.addEventListener('click', ev => {
        if (ev.target === overlay) overlay.remove();
    });
    document.body.append(overlay);
}

/* ---- edit source: a dialog over the SAME add endpoint — prefill the
   current source, Fetch & store gates it and records a candidate.
   (The old flow silently prefilled the far add form below the table;
   the user read it as 'nothing happened' — 2026-10-20.)             */
function ptEditSource(p) {
    const s0 = p.source || {};
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    const box = document.createElement('div');
    box.className = 'modal nasa';        // same chrome as the MANAGE dialog
    const h = document.createElement('h3');
    h.textContent = ptMsg('uplift.patches.edit', 'Edit source')
        + ' — ' + p.id;
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'icon-btn';
    close.setAttribute('aria-label', C.tf('uplift.ui.close', 'Close'));
    close.textContent = '×';
    close.onclick = () => overlay.remove();
    h.append(close);
    box.append(h);
    const hint = document.createElement('div');
    hint.className = 'pt-detail';
    hint.textContent = ptMsg('uplift.patches.edit_hint',
        'Fetches this source and checks it against the running files. Uplift saves a new candidate version; nothing changes on disk until you apply it.');
    box.append(hint);

    const row1 = document.createElement('div');
    row1.className = 'pt-field';
    const kindLbl = document.createElement('span');
    kindLbl.textContent = ptMsg('uplift.patches.lbl_source', 'source');
    const kind = document.createElement('select');
    for (const [val, key, fb] of [['github_pr', 'src_pr', 'GitHub PR'],
                                  ['url', 'src_url', 'URL'],
                                  ['upload', 'src_upload', 'Upload']]) {
        const o = document.createElement('option');
        o.value = val;
        o.textContent = ptMsg('uplift.patches.' + key, fb);
        kind.append(o);
    }
    kind.value = s0.kind || 'github_pr';
    const repo = document.createElement('input');
    repo.type = 'text'; repo.size = 18;
    repo.placeholder = ptMsg('uplift.patches.ph_repo', 'owner/repo');
    repo.value = s0.repo || '';
    const pr = document.createElement('input');
    pr.type = 'text'; pr.size = 7;
    pr.placeholder = ptMsg('uplift.patches.ph_pr', '1234');
    pr.value = s0.pr ? String(s0.pr) : '';
    const url = document.createElement('input');
    url.type = 'text';
    url.placeholder = 'https://…/patch.diff';
    url.value = s0.url || '';
    url.className = 'grow';
    const diffTa = document.createElement('textarea');
    diffTa.rows = 6;
    diffTa.placeholder = ptMsg('uplift.patches.source_upload',
        'uploaded file');
    diffTa.className = 'pt-edit-diff grow';
    row1.append(kindLbl, kind, repo, pr, url);
    box.append(row1, diffTa);
    const sync = () => {
        repo.hidden = kind.value !== 'github_pr';
        pr.hidden = kind.value !== 'github_pr';
        url.hidden = kind.value !== 'url';
        diffTa.hidden = kind.value !== 'upload';
    };
    kind.onchange = sync;
    sync();

    const acts = document.createElement('div');
    acts.className = 'pt-acts';
    const go = document.createElement('button');
    go.type = 'button';
    go.className = 'btn primary';
    go.textContent = ptMsg('uplift.patches.edit_fetch', 'Fetch & store');
    go.onclick = async () => {
        const body = { id: p.id, kind: kind.value,
                       reversal: !!p.reversal, insecure_tls: !!s0.insecure_tls };
        if (kind.value === 'github_pr') {
            body.repo = repo.value.trim();
            body.pr = parseInt(pr.value, 10) || null;
            if (!body.repo || !body.pr) return;
        } else if (kind.value === 'url') {
            body.url = url.value.trim();
            if (!body.url) return;
        } else {
            body.data = diffTa.value;
            if (!body.data.trim()) return;
        }
        const done = await ptTurn(go);
        try {
            const r = await ptApi('add', body);
            overlay.remove();
            PG.toast(ptMsg('uplift.patches.edit_stored',
                'v{v} fetched and verified - open MANAGE to apply it')
                .replace('{v}', r.v || ''), 6000);
            await pollPatches();
            await ptRefreshCarrier();
        } catch (e) {
            PG.toast(D.errText(e), 7000);
        } finally {
            done();
        }
    };
    acts.append(go);
    box.append(acts);
    overlay.append(box);
    overlay.addEventListener('click', ev => {
        if (ev.target === overlay) overlay.remove();
    });
    document.body.append(overlay);
}

/* Stored diff viewer (#pt-diff): the version label on a patch row and the
   version chips in its details open it. PAT-TABLE (5d7e8db) dropped this
   function but kept both click handlers, so those clicks did nothing. */
async function ptShowDiff(id, v) {
    try {
        // domkit-exempt: binary - plain-text diff body, not a JSON envelope
        const res = await fetch(`${API}/uplift/api/patches/diff/${encodeURIComponent(id)}/${encodeURIComponent(v)}`, { cache: 'no-store' });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const txt = await res.text();
        $('pt-diff-title').textContent = `${id} · v${v}`;
        const body = $('pt-diff-body');
        body.textContent = '';
        for (const line of txt.split('\n')) {
            const s = document.createElement('span');
            s.className = line.startsWith('+') && !line.startsWith('+++') ? 'pt-diff-add'
                : line.startsWith('-') && !line.startsWith('---') ? 'pt-diff-del'
                : line.startsWith('@@') ? 'pt-diff-hunk' : '';
            s.textContent = line + '\n';
            body.append(s);
        }
        $('pt-diff').hidden = false;
        $('pt-diff').scrollIntoView({ block: 'nearest' });
    } catch (e) {
        PG.toast(ptMsg('uplift.patches.diff_fail', 'Could not load diff') + ': ' + D.errText(e), 5000);
    }
}

/* ---- add flow: kind-aware inputs -> preview (per-file gate table) -> enable */

function ptReadSource() {
    const kind = $('pt-src-kind').value;
    const insecure_tls = $('pt-insecure-tls').checked;
    if (kind === 'github_pr') {
        return { kind, repo: $('pt-src-repo').value.trim(),
                 pr: parseInt($('pt-src-pr').value, 10) || null, insecure_tls };
    }
    if (kind === 'url') return { kind, url: $('pt-src-url').value.trim(), insecure_tls };
    return { kind: 'upload' };   // data filled from file input below
}

function ptSyncKindUI() {
    const kind = $('pt-src-kind').value;
    $('pt-src-repo').hidden = kind !== 'github_pr';
    $('pt-src-pr').hidden = kind !== 'github_pr';
    $('pt-src-url').hidden = kind !== 'url';
    $('pt-src-file').hidden = kind !== 'upload';
}

async function ptPreview() {
    const id = $('pt-new-id').value.trim();
    if (!id) {
        PG.toast(ptMsg('uplift.patches.need_name', 'Give the patch a name first'), 4000);
        return;
    }
    const src = ptReadSource();
    const scope = $('pt-new-scope') ? $('pt-new-scope').value : '';
    const wasStored = (S.PT_DATA && S.PT_DATA.patches || [])
        .some(x => x.id === id);
    const body = { id, reversal: $('pt-reversal').checked, ...src };
    if (scope) body.scope = scope;
    if (src.kind === 'upload') {
        const f = $('pt-src-file').files[0];
        if (!f) { PG.toast(ptMsg('uplift.patches.need_file', 'Pick a .diff file'), 4000); return; }
        body.data = await f.text();
    }
    const box = $('pt-preview');
    const adv = $('pt-advisories');
    try {
        const r = await ptApi('add', body);
        if (r.ok && !wasStored) {
            // DEV-6: a NEW stored patch must appear immediately — same page
            // state a refresh would produce (checkboxes/dialog usable)
            await pollPatches();
            await ptRefreshCarrier();
        }
        adv.hidden = !(r.advisories && r.advisories.length);
        adv.innerHTML = '';   // clear-only — safe
        for (const a of (r.advisories || [])) {
            const w = document.createElement('div');
            w.textContent = '⚠ ' + a;
            adv.append(w);
        }
        box.hidden = false;
        box.innerHTML = '';   // clear-only — safe; content goes DOM-builders
        // PAT-TABLE: the row renders safeguards for a NEW stored/adopted
        // patch (pollPatches above redraws it). The old flow rendered the
        // stored verdict here TOO — the double flood. Keep the box lines
        // for every verdict with no fresh row behind it: a REJECTED add
        // (no row at all), 'obsolete-held' (ok=true, nothing stored) and
        // an UPDATE re-add of an existing patch (pollPatches is skipped
        // there, so the row still shows the OLD version's flags).
        const rowShowsIt = r.ok && !r.obsolete && !wasStored;
        if (!rowShowsIt && r.safeguards && (r.safeguards.problems || []).length) {
            const sgt = document.createElement('div');
            sgt.className = 'pt-sg-title';
            sgt.textContent = ptMsg('uplift.patches.safeguard_problems',
                'Safeguards flagged this patch:');
            box.append(sgt);
            let hint = '';
            for (const grp of (r.safeguards.problems || [])) {
                const w = document.createElement('div');
                w.className = 'pt-advisories';
                w.textContent = '⚠ ' + ptGroupLine(grp);
                box.append(w);
                if (grp.hint) hint = grp.hint;   // row absent -> hint lives here
            }
            if (hint) {
                const rr = document.createElement('div');
                rr.className = 'pt-sg-rebuild';
                const lbl = document.createElement('span');
                lbl.textContent = ptMsg('uplift.patches.safeguard_rebuild',
                    'Native kernel rebuild (required for real effect):');
                const cmd = document.createElement('code');
                cmd.textContent = hint;
                cmd.title = C.tf('uplift.ui.click_to_copy', 'click to copy');
                cmd.onclick = () => { navigator.clipboard.writeText(cmd.textContent); };
                rr.append(lbl, document.createTextNode(' '), cmd);
                box.append(rr);
            }
        }
        if (!rowShowsIt && r.note) {
            const w = document.createElement('div');
            w.className = 'pt-advisories';
            w.textContent = '⚠ ' + ptMsg('uplift.patches.safeguard_note',
                'Root autodetected: {n}').replace('{n}', r.note);
            box.append(w);
        }
        const tbl = document.createElement('div');
        tbl.className = 'pt-gate';
        const head = document.createElement('div');
        head.className = 'pt-gate-row pt-gate-head';
        const ht = document.createElement('span');
        // r.ok is the verdict — never claim "gate passed" for a rejected
        // patch (a GNU `diff -ruN` upload once showed green on a parse fail)
        const rev = body.reversal;
        ht.textContent = !r.ok
            ? ptMsg('uplift.patches.preview_fail', 'REJECTED - check failed')
            : r.adopted
            ? (rev
                ? ptMsg('uplift.patches.reversal_adopted',
                    'ALREADY REVERTED - saved as an APPLIED reversal; disabling it restores the merged change')
                : ptMsg('uplift.patches.adopted',
                    'Patch adopted as local'))
            : r.obsolete
            ? (rev
                ? ptMsg('uplift.patches.reversal_nothing',
                    'NOTHING TO UNDO: the merged change is not in the running files')
                : ptMsg('uplift.patches.obsolete', 'ALREADY PRESENT upstream - this patch looks obsolete'))
            : (r.unchanged
                ? ptMsg('uplift.patches.unchanged', 'stored version already matches the source')
                : (rev
                    ? ptMsg('uplift.patches.preview_ok_rev',
                        'VALIDATED REVERSAL - the merged change reverts cleanly')
                    : ptMsg('uplift.patches.preview_ok', 'VALIDATED - checks passed')));
        ht.className = (!r.ok || (r.obsolete && !r.adopted) || r.unchanged)
            ? 'pt-fail' : 'pt-ok';
        head.append(ht);
        tbl.append(head);
        if (!r.ok && r.reason) {
            const why = document.createElement('div');
            why.className = 'pt-gate-row';
            const w = document.createElement('span');
            w.className = 'pt-detail';
            w.textContent = r.reason;
            why.append(w);
            tbl.append(why);
        }
        for (const f of (r.files || [])) {
            const row = document.createElement('div');
            row.className = 'pt-gate-row';
            const st = document.createElement('span');
            st.className = 'pt-chip ' + (f.status === 'ok' ? 'pt-st-applied'
                : f.status === 'already' ? 'pt-st-update'
                : f.status === 'skipped' ? 'pt-st-applied pt-st-dim' : 'pt-st-warn');
            st.textContent = f.status.toUpperCase();
            const pth = document.createElement('span');
            pth.textContent = f.path;
            row.append(st, pth);
            if (f.reason) {
                const why = document.createElement('span');
                why.className = 'pt-detail';
                why.textContent = f.reason;
                row.append(why);
            }
            tbl.append(row);
        }
        box.append(tbl);
        if (r.ok && !r.unchanged && !r.adopted) {
            const act = document.createElement('div');
            act.className = 'pt-acts pt-sg-acts';   // flex gap — two adjacent
            const held = r.requires_approval || [];  // filled .btn.primary
            const en = document.createElement('button');
            en.type = 'button';
            en.className = 'btn primary';
            // wasStored = an update of an existing row: the act is
            // 'apply this version' (promote), not 'enable' (already is)
            en.textContent = held.length
                ? ptMsg('uplift.patches.approve_once', 'Apply once anyway')
                : (wasStored
                    ? ptMsg('uplift.patches.apply_now', 'Apply v{v} now')
                          .replace('{v}', r.v)
                    : ptMsg('uplift.patches.enable_now', 'Enable patch'));
            en.onclick = async () => {
                if (wasStored && !held.length) {
                    await ptAction('promote', { id },
                        ptMsg('uplift.patches.promoted',
                            'Promoted - applies on next omlx restart'));
                } else {
                    await ptEnableWithApproval({ id }, held.length ? 'once' : null);
                }
                box.hidden = true;
                $('pt-new-id').value = '';
            };
            act.append(en);
            if (held.length) {
                const al = document.createElement('button');
                al.type = 'button';
                al.className = 'btn primary';
                al.textContent = ptMsg('uplift.patches.approve_always',
                    'Always allow ({codes})').replace('{codes}', held.join(', '));
                al.onclick = async () => {
                    await ptEnableWithApproval({ id }, 'always');
                    box.hidden = true;
                    $('pt-new-id').value = '';
                };
                act.append(al);
            }
            box.append(act);
        }
    } catch (e) {
        adv.hidden = false;
        adv.innerHTML = '';   // clear-only — safe
        const w = document.createElement('div');
        w.textContent = '✕ ' + D.errText(e);
        adv.append(w);
        box.hidden = true;
    }
}


let PT_CHECK_TIMER = null;

function ptScheduleAutoCheck() {
    // hourly drift check while the page is open AND the user opted in (PAT-2
    // config flag drives the same endpoint the collector would use)
    clearInterval(PT_CHECK_TIMER);
    PT_CHECK_TIMER = setInterval(() => {
        if (!document.hidden && PG.currentTab() === 'settings' && PG.currentSub('settings') === 'patches'
                && S.PT_DATA && S.PT_DATA.config && S.PT_DATA.config.auto_update_check) {
            ptCheckNow(true);
        }
    }, 3600e3);
}

async function ptCheckNow(quiet) {
    const b = $('pt-check-btn');
    const done = await ptTurn(null);
    const old = b.textContent;
    b.textContent = ptMsg('uplift.patches.checking', 'Checking…');
    b.disabled = true;
    try {
        const r = await ptApi('check', {});
        const reports = r.reports || {};
        const notes = Object.entries(reports).map(([id, rep]) => {
            if (rep.check === 'update_available')
                return id + ': ' + (rep.promoted
                    ? ptMsg('uplift.patches.auto_applied',
                        'Auto-applied v{v} - takes effect on the next restart or build')
                          .replace('{v}', rep.v)
                    : ptMsg('uplift.patches.update_avail_toast',
                        'update available (v{v})').replace('{v}', rep.v)
                        // P1: never a bare 'update available' over a card
                        // that will not move — say why, and what to press
                        + (rep.reason ? ' — ' + rep.reason : ''));
            if (rep.check === 'obsolete') return id + ': ' + ptMsg('uplift.patches.obsolete', 'ALREADY PRESENT upstream - this patch looks obsolete');
            if (rep.check === 'delisted')
                return id + ': ' + ptMsg('uplift.patches.retired_toast',
                    'Removed from the catalog and switched off; deleted after 14 days unless you switch it back on')
                    + (rep.reason ? ' (' + rep.reason + ')' : '');
            if (rep.check === 'source_behind') return id + ': ' + rep.reason;
            if (rep.check === 'error') return id + ': ' + ptMsg('uplift.patches.check_error', 'check failed') + ' — ' + rep.reason;
            return null;
        }).filter(Boolean);
        if (!quiet || notes.length)
            PG.toast(notes.length ? notes.join(' · ')
                : ptMsg('uplift.patches.all_current', 'All patches are up to date'), 6000);
        await pollPatches();
        await ptRefreshCarrier();   // a promoted/obsolete verdict can
    } catch (e) {                  // empty or grow the build set right now
        PG.toast(ptMsg('uplift.patches.check_fail', 'Check failed') + ': ' + e, 5000);
    } finally {
        b.textContent = old;
        b.disabled = false;
        done();
    }
}

function renderDriftBanner(rep) {
    // KEGID-3: red banner on unexpected tree drift. Static element —
    // survives renderPatches() rebuilds; textContent only, no markup.
    const el = $('pt-drift');
    if (!el) return;
    const bad = rep && rep.ok === false && !rep.skipped_reason;
    el.hidden = !bad;
    if (!bad) return;
    const n = (rep.unexpected || []).length;
    const first = (rep.unexpected || []).slice(0, 3)
        .map(e => e.path).join(', ');
    const more = n > 3 ? ' …' : '';
    el.textContent = ptMsg('uplift.patches.drift_banner',
        'INSTALLED FILES CHANGED: {n} oMLX files differ from the installed'
        + ' package ({files}). Model loads may fail.'
        + ' Repair: brew reinstall omlx. Uplift does not modify these files.')
        .replace('{n}', n).replace('{files}', first + more);
    el.title = (rep.unexpected || []).map(e => e.kind + ' ' + e.path).join('\n');
}

async function pollDoctor() {
    // Fire-and-forget: the chip is advisory; a failure must never break
    // or blank the patches page (0.2 s census runs server-side off-loop).
    // A failed probe HIDES the banner: without a verdict there is no
    // honest alarm to show (next patch action re-probes).
    try {
        S.PT_DOCTOR = await PG.fetchJson(`${API}/uplift/api/doctor`);
        renderDriftBanner(S.PT_DOCTOR);
    } catch (e) { S.PT_DOCTOR = null; renderDriftBanner(null); }
}

/* HEADER HELP "?" (user 2026-10-27, third round): the marks on OMLX-DEV
   BUILD / RUNTIME PATCH were dotted sups with a native title — nothing
   happened on click and the hover tooltip was easy to miss entirely. They
   are real buttons now. The bubble itself lives in domkit (UpliftDom
   .helpPop — hover opens, click pins, Escape or a click anywhere else
   closes): this file builds .modal-overlay dialogs, and the modal-escape
   gate forbids it from owning keydown listeners, so a tooltip factory has
   to sit in the shared layer. All the wiring here adds is the anchor, the
   catalog text (data-help-key, English literal in data-en-help as the
   fallback — no title attribute remains, so the pop never doubles into a
   native tooltip) and the per-button aria-label. */
function wirePtHeadHelp() {
    if (!document.querySelectorAll) return;
    const HP = D.helpPop;
    if (!HP) return;                              // sandboxed render paths
    document.querySelectorAll('.pt-head-help').forEach(btn => {
        if (btn.__ptHelp) return;                 // initPatchesPage re-runs
        btn.__ptHelp = true;
        const opts = pin => ({ cellSel: '.pt-c-dev, .pt-c-vanilla',
            popClass: 'pt-help-pop', pin,
            text: ptMsg(btn.dataset.helpKey, btn.dataset.enHelp || '') });
        btn.setAttribute('aria-label', opts(false).text);
        btn.addEventListener('mouseenter', () => HP.open(btn, opts(false)));
        btn.addEventListener('mouseleave', () => HP.hoverOut(btn));
        btn.addEventListener('click', ev => {
            ev.stopPropagation();                 // the opening click must
                                                  // not reach doc listeners
            if (HP.isPinned(btn)) { HP.close(); return; }   // click again out
            HP.open(btn, opts(true));
        });
    });
}

function initPatchesPage() {
    ptSyncKindUI();
    wirePtHeadHelp();
    pollDoctor();
    $('pt-src-kind').onchange = ptSyncKindUI;
    $('pt-preview-btn').onclick = ptPreview;
    $('pt-check-btn').onclick = () => { ptCheckNow(false); ptAutoSyncCurated(true); };
    // The AUTO-UPDATE header checkbox (user 2026-10-27, third round): one
    // click drives every patch's per-row AUTO flag to the state the box now
    // shows (an indeterminate box click arrives as checked = the bulk ON).
    // Posts per patch (no bulk endpoint) and reports honestly:
    // all done = one short toast; a failure names the ids, never a blanket
    // success over a partial write.
    $('pt-auto-all').onchange = async () => {
        if (!S.PT_DATA) return;
        const list = S.PT_DATA.patches || [];
        if (!list.length) return;
        const target = $('pt-auto-all').checked;
        const b = $('pt-auto-all');
        const release = await ptTurn(b);
        let done = 0;
        const failed = [];
        try {
            for (const p of list) {
                if (!!p.auto_update === target) { done++; continue; }
                try { await ptApi('auto', { id: p.id, enabled: target }); done++; }
                catch (e) { failed.push(p.id); }
            }
        } finally { release(); }
        const word = target
            ? ptMsg('uplift.patches.auto_all_on', 'Auto-update ON')
            : ptMsg('uplift.patches.auto_all_off', 'Auto-update OFF');
        if (failed.length) {
            PG.toast(word + ' ' + done + '/' + list.length + ' — '
                + ptMsg('uplift.patches.auto_all_failed', 'failed')
                + ': ' + failed.join(', '), 6000);
        } else {
            PG.toast(word + ' — ' + ptMsg('uplift.patches.auto_all_all',
                'every patch'), 4000);
        }
        await pollPatches();
    };
    $('pt-diff-close').onclick = () => { $('pt-diff').hidden = true; };
    // FE-5: dev-panel button wiring lives with the panel (uplift_devpanel.js)
    if (window.Uplift.devpanel) window.Uplift.devpanel.initDevPanel();
    ptScheduleAutoCheck();
}


window.Uplift = window.Uplift || {};
window.Uplift.patches = {
    pollPatches, initPatchesPage, patchRow,
    // PATCH-ZONES: kept as an alias so an older devpanel bundle calling
    // refill() keeps working (it redraws from cached data, never fetches).
    refill() { if (S.PT_DATA) renderPatches(); },
    // FE-5: pollDev moved to uplift_devpanel.js; keep the old accessor alive
    // for uplift.js's tab dispatcher (lazy, order-free).
    get pollDev() { return window.Uplift.devpanel && window.Uplift.devpanel.pollDev; },
};
})();
