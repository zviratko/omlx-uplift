# Dev builds (`omlx-dev`): when the patch carrier is not enough

The classic setup (the regular `omlx` Homebrew package, or "keg", with Uplift's `.pth` patch hook - option 1 in the [README](../README.md#install)) is the simplest way to start. The dev lane (option 2) runs on its own and does not need regular `omlx` installed. Use a dev build when a simple patch diff is not enough: for example, when you need new files, generated code, custom Metal kernels, or work-in-progress commits that are not yet a clean patch. `dev install` drives Homebrew for you - each build installs as a new package version alongside your running one and switches over only at the end, so you never have to run manual `brew` build steps:

```bash
omlx-uplift dev install                # one command: sets the lane up on a
                                       # fresh box (a few questions, or
                                       # --yes for the defaults), builds
                                       # the dev keg, mounts and proves
                                       # the Uplift connection
```

You can re-run the setup questions anytime with `omlx-uplift dev setup` (aliases: `dev bootstrap`, `dev configure`). `dev install` asks them automatically only on a fresh setup.

How it works: Uplift keeps your upstream git checkout clean (upstream history only). It combines that checkout with your enabled patches on a separate `uplift-dev` branch and builds a dedicated Homebrew package (`omlx-dev`) from there. That way you always know exactly what code is running, and rolling back never touches your checkout. The dev build runs as its own service (`sh.brew.omlx-dev`) with its own port and data directory. By default it tracks upstream HEAD, so each rebuild starts fresh from the newest upstream commit. If you also have regular `omlx` installed, both services run independently side by side.

What dev builds give you over the classic patch hook:

- **Patches as real commits.** The `uplift-dev` branch is a normal git branch, so it supports new files, docs edits, test changes, and kernel work. Run `omlx-uplift dev patches --scope both` to see everything folded in.
- **Any source ref, not just releases.** Track any git ref (a pull request head, `upstream/main`, or a bisect point) with `dev setup --sync-ref REF`, and run `dev status --fetch` to check for upstream updates.
- **Auto-build.** Turn auto-build on (from the PATCHES dev card or with `omlx-uplift dev auto-build on`) and Uplift remembers your tracked base commit. If the service starts on an older base, Uplift rebuilds the dev package in the background. Any manual rollback or base-pin switches auto-build off.
- **Kept builds and instant switching.** Homebrew keeps every build in the Cellar under its own version. Run `dev kegs` to list them and `dev use <sha-prefix>` to switch between them in seconds (a bare SHA picks the newest build of that commit). Run `dev rollback` to return to the previous build, or `dev prune` to trim old ones (Uplift keeps the newest 5 by default; change `keg_stash_keep` in `~/.omlx/uplift/dev.json` to 1..20, or pass `--keep N`).
- **Build options.** Custom Metal kernels and xgrammar are optional build features that `dev setup` asks you about once. Both default to on (custom kernels give the fastest engine build and assume Xcode is installed; a scripted `--yes` setup saves the same pair). If the Metal compiler is not ready yet, the setup flow helps you fix it: if Xcode is installed, it runs `xcodebuild -downloadComponent MetalToolchain` for you; otherwise it opens Xcode in the App Store and prints the follow-up commands. Uplift saves your choice under `build_options` in `~/.omlx/uplift/dev.json` and reuses it on every `dev install`. To change it later, pass explicit flags such as `dev install --with-custom-kernel --with-grammar` (which override and save the new choice for future rebuilds), or edit `build_options` in `dev.json` directly (use an empty list for a plain build). When you start a kernel build from a terminal, Uplift checks the toolchain before running `brew` and offers the same fix instead of failing minutes into the compile. None of this requires a regular `omlx` install: a lane configured before `build_options` existed keeps its previous behavior, inheriting options from an existing `omlx-dev` receipt or falling back to plain flags.

Rule of thumb: if you want a stable server plus a few upstream PR patches, stick with regular `omlx` and the patch hook. If you are reading, testing, or developing oMLX source, kernel, or docs changes - or bisecting PRs - use `omlx-dev`. Both services are independent and can run at the same time. Run `omlx-uplift dev status` to see the live state, or check the PATCHES page in the dashboard.
