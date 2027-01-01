# Changelog

Notable changes to omlx-uplift, per release. `brew install
zviratko/uplift/omlx-uplift` gets the latest tagged release; `--HEAD`
tracks `main`. Tags are cut from `main` with the formula retargeted in
the same commit — see `tests/test_release_formula.py` for what is pinned.

Maintenance rule: when a change is worth a user's attention (feature,
fixed annoyance, changed behavior, new command), add one bullet under an
`Unreleased` heading in the same PR/commit; release preparation moves
`Unreleased` into a version section. Not a commit dump — skip refactors
users never see.

## Unreleased

- A patch you uploaded yourself stays yours when the catalog has one with the same name. You can remove it, or press **Use catalog version** (`omlx-uplift patch use-catalog ID`) to get automatic updates. Before, such a patch got stuck on its old version.
- `omlx-uplift dev install` and the build log show long lines in full instead of cutting them at 80 characters.

*Curated catalog: hy4-wide-copies is retired. omlx 0.8.10rc1 has the part that upstream accepted.*

## [5.3] - 2027-01-01

- Uplift matches omlx 0.8.10rc1. The model editor has the new limit for requests running at the same time, and the throughput benchmark runs on cluster deployments.
- **omlx-dev can run on Python 3.13 and 3.14.** Choose the version on the Patches page, which is now called **Build & Patches**, or use `omlx-uplift dev install --with-python314`. Uplift rebuilds itself to match. The default stays 3.11.
- A `--with-python...` flag no longer drops your saved kernel and xgrammar options. `--with-python311` goes back to the default.
- Models > Manager has a **Rescan model folder** button. It finds models added to or removed from disk without a server restart. It unloads all models first and asks you if any are loaded.
- **Prune model settings** opens its dialog again when you go straight to the Manager page.

*Verified against omlx up to v0.8.10rc1.*

## [5.2] - 2026-12-30

*Verified against omlx up to v0.8.9.*

*Curated catalog: hy4-wide-copies joined the default tier.*

## [5.1] - 2026-12-27

- Much more of the dashboard follows the selected language. Model settings, their error messages, benchmarks and patch states are now translated in all 10 languages. Some messages from the server stay in English.
- The Czech translation is reviewed and corrected.

*Verified against omlx up to v0.8.9.*

## [5.0] - 2026-12-23

- bugfixes

## [4.6] - 2026-12-23

- The Activity card shows the client IP beside each live request when available. Open Inspect to see the model alias used.
- The Activity card shows embedding progress, document counts for reranking and question counts for decision models.
- The dashboard loads secondary pages when you open them.

*Verified against omlx up to v0.8.9.*

*Curated catalog: embedding-input-type joined the default tier.*

## [4.5] - 2026-12-22

- The model editor has one button instead of two: SAVE while changes are unsaved, and after saving it turns into RESTART MODEL when a saved setting needs a model reload.

*Verified against omlx up to v0.8.8.*

*Curated catalog: assistant-prefill and mistral-open-think joined the default tier.*

## [4.4] - 2026-12-21

- The model editor shows one plain banner when a profile loads the model with different engine settings than the base, naming each profile and its differing settings inline. One button, USE BASE VALUES, resets only those engine settings; request settings like sampling and thinking never show a banner.

*Verified against omlx up to v0.8.8.*

## [4.3] - 2026-12-20

- `dev upgrade --restart` now restarts omlx-dev when the installed omlx-uplift is newer than the running service, so an uplift-only update no longer leaves the old code loaded.

*Verified against omlx up to v0.8.7.*

*Curated catalog: qwen4-wide-verify-ctxcopy is back in the default tier; nax-skinny-qmm-8bit moved to optional.*

## [4.2] - 2026-12-18

- Synced with oMLX v0.8.6 release
- The Patches page now keeps its switches in step with the server, answers clicks faster, and asks before two patches collide.
- Skins can react to a load level based on how busy the server has been recently, so a steady stream of requests is visible even when only one runs at a time.

*Verified against omlx up to v0.8.6.*

## [4.1] - 2026-12-17

- more skins, more holidays, more bugs!

*Verified against omlx up to v0.8.6rc2.*

## [4.0] - 2026-12-15

- **No more "REQUEST DIVERGENCE" warning in the model editor.** Profiles differing from the base model in sampling and other request-time values is what they are for. After you edit the base, a plain "APPLY BASE EDITS → PROFILES" line still offers to push that edit. The red RUNTIME DIVERGENCE warning (a profile that forces a model reload) stays.
- **Calmer model list and editor.** DELETE buttons stay quiet until you point at one, so a list of 40 models no longer reads as one alarm; EDIT is the only highlighted row action. In the editor, the profile and template management rows fold behind one line that remembers whether you left it open.
- **One chart window for the board, one find box for settings.** A Chart window bar above the cards sets the time range for every card that does not pick its own, and the per-card time chips now appear on hover. Server Settings gained a "Find a setting" box that filters rows across all sections, and the SAVE bar sticks to the window bottom.
- **Three silent dashboard breakages fixed.** The model editor no longer fails to open for a model that runs on an external engine (it now shows the "settings do not apply" note like the classic page); clicking a patch version on the Patches page shows its stored diff again; opening Voices directly by link no longer claims that no speech model is installed.
- **Fewer English leftovers on translated boards.** About 80 labels, buttons and status lines in the model editor, model list, Helpers, quantizer, uploader and status header were hard-coded English; they now follow the board language (all 11 languages), and a test stops new ones.
- **Transformers engine settings.** Models > Helpers has a Transformers card like the classic Integrations page: PyTorch runtime download and removal with progress, the engine switch, the optional newer transformers package and its switch, and a restart button when a change needs one. Embedding and reranker models can pick the engine in their settings, with the reason shown when their checkpoint cannot run on it.
- **Hugging Face token set once.** Server Settings > Models has a Hugging Face token row (save or clear), like the classic page. Downloads, update checks and uploads use that stored token; the per-form token fields are gone. A token an older version kept in this browser moves to the server once and is then deleted from the browser.
- **Quantizer: one Precision choice.** The Enhanced and Rotated checkboxes became one oQ / oQe / oQh select, oQe by default like the classic page. Levels read oQ4e or oQ4h to match; oQh stays greyed out with the reason when the model or level cannot take it. With oQh picked, paired CUDA helpers (if any) can share the search.
- **Throughput bench opens wider.** The form now starts with the full prefill ladder, tg512 and all three batch multipliers ticked.
- **Skins idle lighter.** Nine skins animate the same way but on the GPU compositor instead of repainting every frame: on an idle Status page Shodan and Tron Grid drop from about a third of a CPU core to under a tenth, Halftone, Aperture, Discovery One, NERV, Lampion and MAGI's header lamp to near the plain skin. Three header-rule animations that never showed (Artelight, Halftone, Monitor-83) are gone.
- **Patch page clicks are never lost.** A click while another patch action runs now waits its turn instead of doing nothing; the clicked button says "Working…" until its action ends, and the server saves the patch list one change at a time so two quick changes cannot overwrite each other.
- **Generation and Prefill cards show the real total speed.** The big numbers are now the current rates summed over all running requests (the same numbers as the header chip), updated every second. Before, they showed the server's per-request average, which with 4 parallel requests read like one request and only changed when a request finished. The per-request averages moved to the line under them.
- **Requests card shows the exact active and waiting counts** instead of an average of the last 12 updates, which took about 24 s to show one new request.
- **Metrics database stays small.** Raw 5-second samples are kept for 2 hours; windows longer than 1 hour read the 1-minute history. A store that held 7 days of raw samples (1.6 GB) shrinks to about 120 MB on the first start, and long charts load faster.

*Verified against omlx up to v0.8.6rc2.*

## [3.9] - 2026-12-13

- **Performance dropdown in the header.** Switch the server between Max performance and Background live, without a restart. Background runs generation as a macOS background task: slower, cooler, quieter, and the GPU stays free for other apps. Measured on an M1 Max: decode 142 -> 33 tokens/s, CPU+GPU power 29 W -> 6.6 W.

*New catalog patches: `nax-skinny-qmm-8bit`, `qwen4-partial-continuation`, `qwen4-stale-decode-pads`, `qwen4-wide-verify-ctxcopy`, `scheduler-inflight-prefix` (all default tier).*

*Verified against omlx up to v0.8.6rc2.*

## [3.8] - 2026-12-07

- Followed upstream changes.

*Verified against omlx up to v0.8.6rc1.*

## [3.7] - 2026-12-05

- **Friendlier docs and CLI text.** The README, the guides, `--help`, the man page and the command-line messages now use plain, active wording aimed at people new to Uplift. Commands, flags and error details are unchanged.
- **Plain-language dashboard text.** Dashboard labels, hints and messages were reworded the same way, in English, and the Czech translation was refreshed to match. No behavior changed.

*Verified against omlx up to v0.8.5.*

## [3.6] - 2026-12-02

- **Bundled patches follow their upstream PR.** When a bundled patch is published as an upstream pull request, your installed copy switches to that PR at the next update check and keeps its on/off switch and version; later fixes in the PR then arrive as normal updates. A source you changed yourself stays yours.
- **Italian interface.** The language picker in Server Settings now offers Italiano; the dashboard and the classic pages both show Italian.
- **The Total tokens card shows input and output.** The card now counts up the full input and output token numbers as traffic arrives, each with its compact form underneath.
- **Server settings now show what a save does.** The save button reads SAVING… while the request runs and warns that saving unloads the loaded models; the SSD Write Buffer field now reads a plain number as MB, not bytes.
- **Benchmark history updates itself.** A finished run now appears in History without a page refresh; Clear and an open Copy menu survive a live stream, and the External API fields keep their values across reloads.

*New catalog patches: `memory-requeue-store-budget` (default), `memory-budget-admission` and `pool-aware-memory-pressure` (optional, for slow SSD cache drives).*

*Verified against omlx up to v0.8.4.*

## [3.5] - 2026-11-18

- **Batch throughput runs really run in parallel.** The scheduler cap used to queue a wider batch, so a row measured the cap instead of the parallelism you asked for. A run now raises the live cap to the widest batch and restores your setting when it ends; bench runs also start with the hot prefix cache off by default.
- **Past benchmark runs can be compared and copied.** Every history card gets the full Copy menu (Markdown, CSV, Table, JSON), and a Compare checkbox picks runs that paste as one table.

*Verified against omlx up to v0.8.0.*

## [3.4] - 2026-11-12

- **Model updates.** A new Model updates page lists the downloaded models that have a newer version on the Hub, with the count in the Models and Downloader menu. Update one, update all, or ignore a model.
- **A failed patch names the fix.** When a patch cannot build, the message now tells you what to run instead of just failing: check for a newer version, or rebase your own patch.
- **The CLI prints plain text, not JSON.** Patch and dev commands say what happened, one line per patch; add `--json` for the raw result.

## [3.3] - 2026-11-10

- **macOS speech on the plain API is now the upstream design.** The patched-in `say` engine on `POST /v1/audio/speech` is gone: that door answers `model: "macos-say"` instead, from the minimal version we submitted upstream (PR #5076), with the voice named in the `voice` field and language detection in Settings > Integrations. Anything outside the board that posts `model: "say"` to `/v1/audio/speech` must switch to `macos-say`, and that door caps one request at 4096 characters.
- **Followed upstream changes.** The board mirrors the latest upstream omlx release (through run 21): its new models and settings semantics reach the dashboard with this update.

## [3.2] - 2026-11-02

- **Chat switching to a thinking model works end to end.** The switch stopped halfway: remembered sampling values never reached their inputs and the context ring stayed stale.
- **The model downloader lets you deselect changed optional files.** Outdated optional files are no longer force-checked into the download; required files stay locked.

## [3.1] - 2026-11-01

- **Models subpages are tidier on wide screens.** Quantizer, Uploader, Downloader and Helper Models forms and result tables ride capped centered columns, each CLI assistant collapsed to one row with its default model and launch command, and the quantizer form no longer restacks when you select a model.
- **Model manager can sort by AGE.** Newest folder first, with the folder's age in the row's tooltip.
- **The Intelligence benchmark remembers your suite picks and sample sizes per browser**, and prunes picks whose suite left the catalog.
- **The Patches page says what happened when patches collide.** The losing patch names the one that took its lines, an unused candidate says which approval it waits for, and a new order control - on the page and in the CLI (`patch order`) - decides which patch wins.

## [3.0] - 2026-10-31

- **A dev build can no longer ship an engine that fails at boot.** `omlx-uplift dev install` now compares the dependency commits in our formula, in the tap's `omlx.rb` and in the source tree it is about to build, and refuses the build when they disagree instead of letting a lagging tap overwrite what the source asked for. After a build it runs the new keg's own interpreter against the engine's imports and the tap's self-checks before that keg is allowed to go live; `--force` still builds anyway, with the findings printed.

## [2.9] — 2026-10-29

- **The custom benchmark really runs in parallel.** Starts overlap, the wave ignores the server's concurrency limit on the benched engine (restored when the run ends), and every request gets a live line: queued, submitted, prefilling x/y tokens, generating n tokens, done. Results gain a measured steady decode rate and peak-memory facts.
- **Read-aloud speaks the whole reply.** Long text is no longer cut at 10,000 characters, and a voice can be pinned to its language (`say:Zuzana:cs-CZ`). The chat can also speak through the server's own speech API instead of the uplift engine.
- **The model editor tunes SpecPrefill without a reload.** Rate, threshold and keep became request-time fields that apply per request; clicking an alias no longer fakes a change.
- **The engine can run on python 3.12.** `omlx-uplift dev install --with-python312` builds it, and uplift follows the engine's python by itself; switching the engine minor is one command.
- **The patch catalog ships inside uplift.** The Patches page stays populated when GitHub rate-limits the listing, and a patch identical to an installed one is refused with its twin named.

*A new bundled patch, `omlx-tts-say`, brings the macOS speech engine to the vanilla web dashboard.*

## [2.8] — 2026-10-27

- **Chat catches up with the classic web page.** Attach files (drag, paste, or pick), pin, rename and search conversations, see token use and a live context ring per reply, branch a new variant from any earlier answer, and hear replies in macOS voices spoken in their own language.
- **Status splits into Status, Status extended and About** — clicking STATUS opens the view you last used, and after a restart the board waits for the server to answer instead of reloading blind. The Cache card shows SSD usage beside RAM.
- **Server Settings reworked.** Two readable columns, extra API keys managed in the Auth card, and the Advanced fold remembers how you left it.

## [2.7] — 2026-10-22

- Several fixes based on clean-slate E2E tests — new users get a better experience.
- **The labelless row under "Skip API key verification" is now the keyless-inference switch you were looking for.** The "Allow inference without API key" row shipped in a drift sync without its label text - it rendered as a bare toggle and, worse, its enable-confirmation dialog silently did nothing. Both fixed, and a new guard test fails whenever any settings row references a label that does not exist.
- **First run no longer dead-ends at the login card.** On a server without an API key yet, `/uplift/login` now shows a create-key form (with a random-key button) and completes the same one-time loopback setup the classic page uses, instead of answering every attempt with "Invalid API key".
- **The quantizer tells the truth about DeepSeek V4.1.** The engine only supports oQ2-oQ4 (five calibrated levels, bfloat16 output) for V4.1 models and rejects the rest; the quantizer form now hides the unsupported levels and applies the same policy as the classic page (dtype pinned to bfloat16, text-only off, sensitivity model cleared at oQ4) instead of letting you pick a level that can only fail at start.
- **Quantizer rows now hide when they have nothing to offer.** The sensitivity-model, combine-MTP, Engram-tables rows and the enhanced (oQe) block stayed visible even when folded - the form's own CSS beat the browser's hidden rule. They now appear only when they apply (candidates exist / oQe checked / V4.1 model selected).
- **`dev bootstrap` asks how to build.** Custom Metal kernels are presented as the answer you almost certainly want (fastest engine; skip only if this Mac cannot run Xcode); xgrammar is offered, and free formula flags can be typed in. If the Metal compiler is missing, the flow offers to install it. The answer is stored in `dev.json` and used by every `dev install`; explicit `--with-*` flags override it and are remembered. No vanilla omlx install is needed anywhere in this path.
- Board panels got fast: heavy chart queries that took seconds now return in milliseconds, long windows arrive bucketed, and answers are compressed. Drag a range on any time-series chart to zoom.
- Voices gained a per-voice switch that makes one available to the Uplift web chat.

## [2.6] — 2026-10-20

- **tg benchmarks now decode the length you asked for.** The Throughput bench's tg128–1024 rows measured a shorter decode than their label: a model that ends its own turn early was scored at ~25 tokens under a tg1024 label. Bench runs now ignore the model's stop tokens (bench only — normal serving is untouched), and the results table gained an `out` column with the real generated-token count.
- **Dev builds no longer break the running board, and an upgrade no longer rebuilds for nothing.** `dev install` builds a new timestamped keg beside the live one and switches at the end; previous builds stay for `dev use` rollback. `dev upgrade` rebuilds only when the omlx tip or the patch set actually moved, and `--restart` restarts the dev server only after a build that did something.
- **The header names the exact build.** The badge shows the active omlx-dev keg stamp, and a second line under the logo the vanilla omlx version and base commit it was cut from; the tooltip carries the full patch story.
- **A patch can no longer be wrongly marked "upstreamed".** The probe read the dev keg — a tree that carries patches by design — and retired three live patches at once; retired patches are now revalidated against a clean upstream checkout and restored when it lacks them. Every bundled patch goes into omlx-dev as a build commit, so the dev keg is exactly the branch.
- **KV cache compression and Claude Desktop.** The model editor picks the KV cache format (turboquant, affine 4-bit, affine 8-bit) with bits pinned per format, and the Integrations page gained a Claude Desktop switch that reconfigures the server. The dashboard tracks omlx 0.7.1.

*A new bundled patch, `bench-force-tg`, ships on the Patches page.*

## [2.5] — 2026-10-20

- **The dev lane stands alone.** omlx-dev and Uplift no longer require the classic oMLX keg: a machine that runs only the HEAD build installs, mounts and patch-checks without it. The build base follows upstream HEAD by default, and the dev panel says so.
- **Loads faster, redraws less.** Heavy pages — voice chat, the patches and dev panels, download tools — load only when you first open them. Theme switches no longer rebuild every chart, and the server batches duplicate sampling work behind the meters.
- **Chat settings stick.** Thinking mode and your preset selection survive switching between conversations.

## [2.4] — 2026-10-20

- **The Patches page is one table.** One row per patch, with checkboxes for the vanilla server and the dev build, and an AUTO column for auto-update. The MANAGE dialog covers versions, pins, test, source edit and removal.
- **Chat renders math.** Formulas written as `$x$` or `$$…$$` display as real equations. The renderer ships inside the dashboard; no network is needed.
- **The Memory & cache card shows real memory use.** The figure used to be the sum of model-file sizes, so it stayed flat while the server actually grew.
- **The Activity card no longer sleeps.** Clicking into Chat, Bench or Cluster used to stop its live stream; loads took up to 15 seconds to appear. Both are fixed.

*P.S. Two new curated patches wait on the Patches page. They remove two server stalls around model loads: the ~19 s freeze while a vision model loads, and the ~0.8 s pause on the first request after a load.*

## [2.3] — 2026-10-19

- **macOS `say` is now a TTS engine.** A VOICES tab lists every
  system voice, folded by language, with quality tiers; downloadable
  voices are marked and install from there. Mark a preferred voice
  per language, or let bare `say` work the language out from the
  text.
- **TTS settings restructured.** "TTS & Voices" opens on TEXT TO
  SPEECH; each engine is a card with its voices wired under it, and
  a model's VOICES chip jumps to its cloned voices.
- **Reading replies aloud got real controls.** Play, pause, progress,
  re-record — pause stops where you left and resumes from that
  second. With auto-speak, every chunk gets a numbered row with a
  waveform and the highlight follows the voice.
- **Voice recognition is steadier.** The last sentence always arrives
  when you stop talking; whisper large-class models avoid a broken
  transport; the LISTEN noise floor calibrates itself. A new
  optional patch runs Qwen3-ASR live: utterances commit in about a
  second.
- **Audio shows on the dashboard.** Speaking and listening activity
  rides the stats feed as it happens.
- **The chat page sits still.** One-line top bar, no more whole-page
  scroll, voice picker and Auto merged into one "Speak" row; a saved
  preset stays selectable beside your edited copy, so reverting no
  longer means deleting.
- **Patch zones cleaned up.** Two exclusive zones, rebuild chips
  classified by actual content, dev kegs take runtime overlays
  without a rebuild.
- Small touches: install no longer hangs on a probe, `patch status`
  reads like a human wrote it, per-bubble SPEAK follows the chunk
  strategy, a stale voice no longer blanks the picker.

## [2.2] — 2026-10-18

- **Profiles now remember what you were editing.** Change the prompt or
  any setting while a profile is selected and the picker reads
  `Profile (modified)` — the unsaved copy lives **on that profile**.
  Switching between profiles no longer overwrites in-progress work
  (the old design had one anonymous stash slot for everyone), coming
  back finds your edits where you left them, and they survive a
  reload. Delete on a modified row reverts to the saved profile; Save
  keeps suggesting its original name.
- The anonymous "Modified (unsaved)" row is gone from profile flows —
  it appears only for a chat never saved under any profile. Existing
  conversations migrate their pending edits onto their selected
  profile automatically.

## [2.1] — 2026-10-18

- **The chat got a voice and ears.** Replies read themselves aloud
  while streaming (gapless chunked TTS — sentence / line / paragraph),
  and push-to-talk plus continuous hands-free listening ride a live
  speech-recognition stream — echo-guarded and decoupled from the chat
  model. STT model, language and auto-send live in the Voice input
  settings.
- **Whole-page presets.** A profile stores and restores the prompt,
  thinking, sampling, web search and voice — everything settable on the
  page except the model you talk to. Edits surface as
  'Profile (modified)', Save suggests the original name (keep it to
  update, type a new one to create), Delete reverts unsaved changes or
  removes the preset — and nothing is lost silently: a page you switch
  away from is stashed.
- **The chat was rebuilt classic-style:** histories left, settings
  right, model and preset on top; the voice-settings popover stays
  visible and follows scroll.
- **Request Inspector** decodes prompts even after the model was
  unloaded (tokenizer from disk); the Activity card gained a per-model
  Unload button.
- **Bench:** harness runs carry per-question records (raw downloads),
  the thinking checkbox reaches the server, and two more FAST Czech
  suites joined.
- Small touches: voice references in mp3/flac transcode to WAV at
  save, the streaming reader cuts at sentence boundaries, the chat
  picker lists text models only, and classic multi-line profiles are
  no longer falsely marked modified.

## [2.0] — 2026-10-15

- **The board stopped fighting itself.** An open dashboard tab no longer
  pins a CPU core or freezes requests: stats build off the event loop,
  ride a live stream instead of timers, and charts fetch only new
  points — ~5 % of a core instead of a full one.
- **Decision bench scores any chat model** via the new upstream
  /v1/decisions readout, with a forced-choice "System One" answer
  policy; every row carries the path that produced it.
- **Nine more suites in a collapsed "Additional suites" section**
  (IFEval, BBH, Czech MMLU-ProX-Lite, hellaswag, winogrande, mathqa,
  TruthfulQA, KMMLU, CMMLU) — the classic grid stays pure and
  TruthfulQA measures truthfulness again.
- **Benches are easier to run:** all seven surfaces in the menu, one
  clear progress bar, a global queue instead of a rejection, honest
  ms/question labels, raw rows downloadable.
- **Voices: record the reference clip in the tab**, with a per-language
  read-aloud suggestion and a free-form language field.
- **Synced to upstream 0.7.1** — model settings keep saving; one SAVE
  now commits base + all profile tabs; bench envs rebuild clean.

## [1.99b] — 2026-10-11

The voice release.

- **Named voice cloning.** Save a reference clip + transcript as a
  named voice on the new Voices page, preview it before saving, edit
  it later or save a copy onto another TTS model. A local
  speech-recognition model can transcribe the clip for you. Chat got a
  read-aloud button on every assistant reply with a voice picker that
  remembers your choice.
- **Voices from any audio client.** A standard OpenAI-shaped endpoint
  (`/uplift/v1/audio/speech`, works with the official SDK as-is). Any
  speech route accepts `Model:Voice` — e.g. `Qwen3-TTS:Jake` — so a
  stored voice is one field away from any client, on any TTS model.
- **Voice calls cannot hang forever** — a 240 s watchdog ends a stuck
  request with an honest message.
- **Tabbed settings.** The model editor and the server settings page
  now split their long forms into tabs (with dirty-count badges); tab
  colors derive from the active skin.
- **Profile drift is shown before it bites** — `(= base)` tags and a
  request-divergence preview with one-click sync.
- **Small touches:** "Download queued" no longer locks the download
  button.

## [1.4] — 2026-10-11

The measurement-honesty release: the dashboard shows what is really
happening, and hides nothing that happened before.

- **MTP acceptance metrics.** Native Lightning MTP stats that vanilla
  only printed at sequence finish are now collected and graphed: an
  'MTP accepted tgs' area under the Throughput generation line, and
  one acceptance card with the per-depth decay ladder. The card's
  headline reads the same number as the ladder's top edge.
- **Embedding work counts in Throughput (EMBED-1).** Embedding and
  reranker models ran on a path the chart never watched; they now have
  their own series.
- **Charts hold still when data goes stale.** No more sliding the
  window left with an empty hole; the 'value holds, then pops into
  place' delay on 5-second cards is fixed at the root.
- **Metric history survives upgrades.** Rows from previous sessions
  and old kegs are visible again; only live co-tenant writers are
  filtered.
- **Faster, smoother live feed.** The 2 Hz sampler is deadline-
  scheduled; backgrounded tabs paint instantly on return; a
  'Smoothing:' select on the Throughput chart; click any card title to
  pop the graph out full-size.
- **Honest settings and patch workflow.** Non-LLM models no longer
  show ~47 LLM settings that their engines ignore; a patch touching
  the Homebrew formula is held with an explanation instead of showing
  APPLIED while doing nothing; dashboard rebuilds stream their log
  live; stored patch versions remember the base they tested against.
- **Small touches:** the Request feed is now a popup with 2 h default
  history (stale 'queued' rows are repaired at open), legends fit
  inside cards, card titles fit one line, Escape closes layout edit
  mode, default skin is Discovery One, the throughput bench lets you
  pick generation length (tg128–1024).

## [1.3] — 2026-10-09

The patch-workflow release. The CLI can now drive the whole patch lifecycle
without a browser, dev builds route around merged-but-moved upstream PRs
instead of wedging, and the model cards lead with the name and tell the
build truth.

- **The CLI knows the whole patch lifecycle now.** `patch approve ID` is a