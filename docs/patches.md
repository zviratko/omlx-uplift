# Patches

Uplift lets you carry small local code fixes (patches) on top of oMLX - for example, open oMLX pull requests (PRs) you want today. Your patches survive Homebrew package ("keg") upgrades, with per-patch version history and rollback. **Rollback never rolls back oMLX itself.**

How Uplift manages patches:

- The manifest `~/.omlx/uplift/patches.json` is the single source of truth for which patches should be active. You can edit it as plain text while oMLX is stopped.
- The dashboard never edits your oMLX files directly. Turning a patch on, off, promoting, rolling back, or reconciling only saves your choice; Uplift updates the files the next time oMLX starts (on `omlx serve`, a launchd restart, or right away when you run `omlx-uplift patch apply`).
- When startup actually changes files, Uplift restarts the Python process once before loading any engines, so the server never runs on a half-patched install.
- Uplift keeps up to the newest 100 stored versions of each patch. You can add a patch from a GitHub PR (`repo/N`), any HTTPS URL, or an uploaded `.diff` file. Before saving anything, Uplift runs a strict validation gate: pure unified-diff parsing, exact context matching against your install as it will look at apply time, and `py_compile` / JSON checks. If the gate fails, Uplift stores nothing and leaves your state unchanged. Patches that touch kernel sources or reach outside the oMLX package require explicit approval (`enable --approve once|always`, or the matching dashboard prompt) before Uplift will auto-apply them.

What each status chip means (BUILD & PATCHES page):

| state | meaning |
|---|---|
| `applied` | The chosen version is live in your oMLX install (verified byte-for-byte). |
| `pending` | Uplift will apply this patch the next time oMLX starts. |
| `update_available` | The upstream source changed; a validated update is ready for you to Promote. |
| `needs_review` | Applying failed (usually after an oMLX upgrade). oMLX runs WITHOUT this patch until you update or remove it. |
| `obsolete` | Upstream already includes this change; you can safely Remove it. |
| `disabled` | The patch is off and your oMLX files are back to their original bytes. |

What rollback does and does not do:

- **Does:** switches a patch back to an earlier stored version. On the next oMLX restart, Uplift restores the exact bytes from before (original oMLX or the previous patch version). Disabling or removing a patch also restores your original oMLX files by unwinding each applied version's backups newest-first.
- **Does NOT:** install, downgrade, or pin oMLX. If an oMLX upgrade changed the code under your patch, Uplift marks it `needs_review` instead of forcing it.

When upstream merges a PR, "Check for updates" marks the patch as obsolete (because every hunk is already in oMLX). Remove it to restore the original files.

Command-line control (per patch or all at once):

```bash
omlx-uplift patch status               # JSON view of manifest + verification
omlx-uplift patch add ID --pr repo/N   # or --url U | --file F, optional --scope
omlx-uplift patch enable ID            # --approve once|always if safeguards fire
omlx-uplift patch disable ID           # one patch off, files revert to vanilla
omlx-uplift patch remove ID
omlx-uplift patch apply                # reconcile now (no re-exec)
omlx-uplift patch check                # re-fetch sources, report drift
omlx-uplift patch curated [--sync]     # published catalog (see curated_patches/)
omlx-uplift patch promote ID           # accept the newest validated candidate
omlx-uplift patch rollback ID [--to-v N]  # undo a promote: previous stored
                                       # version becomes desired again
omlx-uplift patch approve ID --approve once|always  # safeguard approval only
omlx-uplift patch update-all           # re-check + adopt every online source
omlx-uplift patch rebase ID [--continue]  # own build patch onto the new base:
                                       # 3-way merge, strict gate, new version
omlx-uplift patch enable-all           # twin of disable-all: sentinel gone,
                                       # flags restored to what it recorded
```

Run `patch curated --sync` to install the bundled patch catalog: default fixes are turned on, while optional fixes are installed but left off. Opening the BUILD & PATCHES page runs this sync once automatically. Re-syncing never overwrites your choices.

Kill switches (all of these boot plain oMLX without touching your manifest or writing any files - verify-only):

```bash
OMLX_UPLIFT_NO_PATCHES=1 omlx serve    # env kill switch, one launch
touch ~/.omlx/uplift/patches.disabled  # sentinel, until removed
omlx-uplift patch disable-all          # sentinel + disable every patch
```

If a patch prevents oMLX from starting, use a kill switch, fix `~/.omlx/uplift/patches.json` by hand (it is plain JSON), run `patch enable-all`, and start oMLX again. Because `disable-all` and `enable-all` only touch the manifest and the sentinel file, they still work even when this Python cannot find an oMLX install at all.
