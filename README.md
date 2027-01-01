# oMLX Uplift

**A companion dashboard for [oMLX](https://github.com/jundot/omlx), the LLM server for Apple Silicon Macs.**

Uplift sits alongside oMLX and gives you a live status board, voice chat, voice cloning, model profiles, a patch manager, and dev builds of the latest oMLX. Nothing gets replaced: the classic admin page stays at `/admin/`, while Uplift runs at `/uplift/`.

![Status board under load](docs/screenshots/board.png)

*The status board while a small model serves three parallel chats: live requests, power draw, throughput, memory, and cache.*

## What you get on top of oMLX

- **Live status board.** Watch running requests, tokens per second, memory, cache hits, power, and temperature in real time. Charts keep 7 days of history by default: drag to zoom into a range, click any title to open a graph full size, and arrange the cards however you like. A menu next to the uptime can run oMLX as a macOS background task: slower, cooler and quieter, and it leaves the GPU to other apps (it does not save battery).
- **Chat with voice.** Listen to replies read aloud as they stream, and talk back using push-to-talk or hands-free mode with a local speech model. You can also attach files, search and pin conversations, branch from any earlier answer, and inspect context usage on every reply.
- **Presets and profiles.** Save your full chat setup (prompt, sampling, thinking, web search, and voice) as a reusable preset. Create multiple profiles for one model (like `creative` and `precise`) and call each profile as its own model name from any API client.
- **Voices.** Clone a voice from a short audio clip or use built-in macOS system voices. Any client that supports the OpenAI audio API can call them, for example `Qwen3-TTS:Jake`.
- **Patches.** Try an unmerged oMLX pull request (PR) or any small code fix (patch) on your own oMLX install. Roll it back anytime if you don't like it, or let Uplift update it when the PR changes. Uplift checks each patch before saving it, and turning a patch off restores your original oMLX files.
- **Dev builds.** Build oMLX directly from the latest upstream source with your patches included. Uplift keeps your older builds around, so switching back takes seconds.
- **Benchmarks.** Run every standard oMLX benchmark, plus embeddings, rerankers, a decision bench, a custom parallel-load test, and extra intelligence suites. Benchmarks run in a queue, and you can download the raw results.
- **Themes and languages.** Pick from 18 built-in skins, write your own in a single YAML file, and switch between 10 UI languages.
- **CAAAAATZ!** :)

## Install

You need an Apple Silicon Mac and [Homebrew](https://brew.sh).

### Option 1: Uplift with the regular oMLX

This is the right choice for most people.

```bash
brew tap jundot/omlx https://github.com/jundot/omlx      # the oMLX formula lives in the app repo (~226 MB clone)
brew tap zviratko/uplift https://github.com/zviratko/omlx-uplift
brew trust jundot/omlx zviratko/uplift                    # Homebrew 7 refuses untrusted third-party taps
brew install omlx omlx-uplift                             # Uplift is not a server, so install both
omlx-uplift install                                       # connects Uplift to oMLX
brew services start omlx
```

Already run oMLX from Homebrew? Skip `omlx` in the `brew install` line and use `brew services restart omlx` at the end.

Then open **http://127.0.0.1:8000/uplift/** in your browser:

1. A fresh server has no API key yet, so the login page asks you to create one. Do this on the Mac running oMLX (key setup only works from `127.0.0.1`).
2. Sign in with that key. The same key works for the classic `/admin/` page and for your API clients.

### Option 2: Uplift with a dev build of oMLX

This option builds oMLX from the latest upstream source with your enabled patches and runs it as a separate service. You do not need the regular oMLX installed first.

```bash
brew tap jundot/omlx https://github.com/jundot/omlx
brew tap zviratko/uplift https://github.com/zviratko/omlx-uplift
brew trust jundot/omlx zviratko/uplift
brew install omlx-uplift
omlx-uplift dev install          # one command: on a fresh box it asks a
                                 # few questions first (--yes takes the
                                 # defaults), builds the omlx-dev keg,
                                 # and connects Uplift to it
brew services start omlx-dev
```

Want to change your setup answers later (origin, build options, or port)? Run `omlx-uplift dev setup`.

Then open **http://127.0.0.1:8001/uplift/** and create your key as in option 1. You can run both options side by side on the same Mac. See [docs/dev-builds.md](docs/dev-builds.md) for details.

### Good to know

- **Request privacy:** The Activity card shows administrators the client IP reported by the HTTP server when available. Inspect also shows the model alias used. Behind a proxy the address may be the proxy's. Uplift keeps these two labels in memory for active and recently finished requests, not in stored history. It does not read credentials to identify clients.
- **After `brew upgrade omlx`** (regular oMLX): run `omlx-uplift install` again and `brew services restart omlx`. Each Homebrew upgrade installs a fresh oMLX package (a Homebrew "keg") with its own Python, so you need to reconnect Uplift. In the dev lane, `dev install` handles both for you.
- **Updating the dev build:** run `omlx-uplift dev upgrade --restart`. It rebuilds only when upstream or your patches changed, reconnects Uplift, and restarts the service if it rebuilt or if omlx-uplift itself was updated since the service started.
- **Power and temperature charts** need [macmon](https://github.com/vladkens/macmon) (`brew install macmon`). Without it, Uplift hides those charts.
- **Voice input** requires a speech-recognition model (such as a Whisper model from Models > Downloader). Browsers only allow microphone access on `http://127.0.0.1`, `http://localhost`, or HTTPS, not on plain `http://` LAN addresses.
- **Using the dashboard from another computer:** create an API key first. Without one, oMLX refuses network connections and listens only on `127.0.0.1`.
- **Bundled fixes:** Uplift includes a few small oMLX fixes on the Build & Patches page. They turn on automatically the first time you open that page (and dev builds include them too), then take effect the next time oMLX starts. You can disable any of them there.

## A quick tour

### Chat and voice

![Chat with read-aloud](docs/screenshots/chat.png)

The model and active preset sit at the top, your conversations on the left, and chat settings on the right. Turn on **Auto** and Uplift reads each reply aloud as it streams, giving every spoken piece its own row and waveform. Use **Input settings** to pick your speech model and listening mode (push-to-talk or continuous).

### Model profiles

![Model editor with profiles](docs/screenshots/model-editor.png)

Each profile for a model gets its own tab in the model editor. Any field you leave blank inherits from the base model, and the editor warns you if a profile drifts away from its base. You can publish a profile to the API as its own model name, `model:profile` (here `gemma-4-e2b-it-4bit:creative`). Click **Save** once to save the base model and all of its profiles.

### Voices

![TTS and voices](docs/screenshots/voices.png)

**Models > Voices** lists every speech engine and its available voices. Save a reference clip and its transcript as a named voice, preview how it sounds, and copy it to another TTS model. A local speech-recognition model can write the transcript for you. Your apps can call these voices through `POST /uplift/v1/audio/speech` (the official OpenAI SDK works out of the box) using names like `Qwen3-TTS:Jake`.

### Patches

![Build & Patches page](docs/screenshots/patches.png)

Add a patch from a GitHub pull request, a URL, or a `.diff` file. Uplift tests it against your oMLX before saving anything, applies it the next time oMLX starts, and tracks its status: applied, pending, update available, needs review, or obsolete once upstream merges it. Everything works from the command line too, and a kill switch lets you start oMLX without any patches. Full guide: [docs/patches.md](docs/patches.md).

### Benchmarks

![Throughput benchmark results](docs/screenshots/bench.png)

Run throughput, intelligence, context, embeddings, rerankers, and decision benchmarks from one page. The custom test fires parallel requests with your chosen prompt sizes and shows each request live.

### Themes

![Theme picker](docs/screenshots/theme-picker.png)

Hover over a theme to preview it, and click to keep it. Here are a few of the bundled skins:

| TRON: The Grid | Aperture Science | LAIN |
|---|---|---|
| ![TRON skin](docs/screenshots/skin-tron-grid.png) | ![Aperture skin](docs/screenshots/skin-aperture.png) | ![LAIN skin](docs/screenshots/skin-lain.png) |

Make your own: [docs/skins.md](docs/skins.md).

## Command line

Every feature has a dashboard control, and the CLI gives you the same control for scripts and recovery. Run `omlx-uplift help <command>` to see options for a command, or `omlx-uplift man` for the full manual.

| Command | What it does |
|---|---|
| `omlx-uplift install` | Connect Uplift to your regular oMLX install (keg). Run this again after every `brew upgrade` of oMLX. (In the dev lane, `dev install` does this for you.) |
| `omlx-uplift dev install` | Build the patched dev engine and connect Uplift in one command, including first-run setup (`--yes` uses the defaults). |
| `omlx-uplift dev setup` | Re-run the dev lane setup questions: origin, build options, and port. |
| `omlx-uplift uninstall` | Disconnect Uplift from oMLX. |
| `omlx-uplift serve` | Run oMLX with Uplift in the foreground. Accepts the same options as `omlx serve`. |
| `omlx-uplift patch status` | List your patches and show whether each one is applied. |
| `omlx-uplift patch add ID --pr jundot/omlx/1234` | Add a patch from a GitHub pull request (or pass `--url URL` or `--file my.diff`). |
| `omlx-uplift patch enable ID` / `disable ID` | Turn a patch on or off. Turning it off restores the original oMLX files. |
| `omlx-uplift patch rollback ID` | Revert a patch to its previous saved version. |
| `omlx-uplift patch disable-all` | Emergency stop: start plain oMLX next time with no patches. Run `enable-all` to undo it. |
| `omlx-uplift dev status` | Show your dev build details: base commit, active patches, and build state. |
| `omlx-uplift dev upgrade --restart` | Rebuild the dev build only if upstream or your patches changed, then restart it after a rebuild or an omlx-uplift update. |
| `omlx-uplift dev kegs` / `dev use SHA` | List your saved dev builds and switch to one. Run `dev rollback` to step back one build. |
| `omlx-uplift env list` | Show environment overrides for the dev server (use `env set NAME VALUE` to change one). |
| `omlx-uplift doctor` | Compare your installed oMLX files against the original package (read-only). |
| `omlx-uplift skin compile DIR` | Pack a skin folder into a single YAML file (`skin decompile` unpacks it). |
| `omlx-uplift view --api URL` | Open Uplift as a standalone viewer for oMLX installs that cannot load Python plugins (such as the oMLX macOS DMG app). |

## Remove Uplift

To remove only Uplift and keep oMLX:

```bash
omlx-uplift uninstall
brew uninstall omlx-uplift
brew services restart omlx
```

To remove everything, follow this order: Homebrew pins the dev build (`omlx-dev`) so you don't delete it by accident, and it won't load formulas from an untrusted tap, so unpin before you untap.

```bash
brew services stop omlx-dev omlx
omlx-uplift uninstall
brew unpin omlx-dev                    # only if it was pinned
brew uninstall omlx-dev omlx-uplift omlx
brew untap zviratko/uplift jundot/omlx
```

## If something goes wrong

- **The board does not come up:** check `~/.omlx/logs/server.log` (or `~/.omlx-dev/logs/server.log` for a dev build). If you configured a LAN address without setting an API key, oMLX falls back to `127.0.0.1` only.
- **oMLX fails to start after a patch:** start it once without patches using `OMLX_UPLIFT_NO_PATCHES=1 omlx serve`, or run `omlx-uplift patch disable-all`, then fix or remove the patch.
- **A patch shows "needs review" after an oMLX upgrade:** the upstream code under that patch changed. oMLX keeps running without that patch until you update or remove it.

## More

- [CHANGELOG.md](CHANGELOG.md): what changed in each release. `brew install` gives you the latest release; `brew install --HEAD omlx-uplift` tracks `main`.
- [docs/patches.md](docs/patches.md): how Uplift checks, applies, and rolls back patches.
- [docs/dev-builds.md](docs/dev-builds.md): how `omlx-dev` builds work in depth.
- [docs/skins.md](docs/skins.md): how to write your own skin.
- [docs/development.md](docs/development.md): how to run the test suites.

Uplift is licensed under Apache-2.0. It is an independent project, not part of oMLX.
