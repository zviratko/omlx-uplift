# Writing an Uplift skin

A skin is one YAML file that restyles the whole Uplift dashboard: colors,
fonts, icons, optional webfonts, and custom CSS. You do not need Python,
JavaScript, a rebuild, or a server restart. Drop the file into your skins
directory and refresh the dashboard to pick it up.

Every entry in the theme picker is a skin crate: Day (`aperture.yml`), Night (`night-watch.yml`) and Enhanced (`enhanced.yml`) ship in the package like all the others, so you can copy any of them as a starting point. Under every skin sits one plain dark base, which also paints when a skin is missing. A broken skin never breaks the page (see [Failure posture](#failure-posture)).

## Where skins live

Each runtime scans its own skins directory:

```
~/.omlx/uplift/skins/          # production omlx
~/.omlx-dev/uplift/skins/      # the omlx-dev runtime
```

The directory holds two kinds of entries:

* **Skin files ("crates") you drop in:** `<name>.yml`. Uplift automatically
  extracts each file into a working copy `<name>-<mtime>/` on the next scan.
* **Working copies:** `<name>-<stamp>/` directories. Uplift serves your skin
  from here: `skin.yml` (the original crate), `overlay.css`, and any
  extracted `icons/` and `fonts/` files. Uplift **never overwrites** a
  working copy after creating it, so your hand-edits survive every refresh.

Uplift also ships example skins and unpacks them at startup into hidden
`.bundled-<name>-<stamp>/` working copies. **Your own skin file or working
copy with the same base name overrides the bundled skin.** To customize an
example, copy its `.yml` file into your skins directory and edit it. Updates
never delete your own files; Uplift only cleans up outdated `.bundled-`
copies.

Name rule: `[a-z0-9][a-z0-9-]*` (lowercase letters, digits, and hyphens).
Save the file as `<name>.yml`; the theme picker displays the `label` you
set inside it.

## The crate format

```yaml
skin_version: 1
label: "My Skin"

classic:              # how embedded classic pages (Bench/Chat) are mapped
  theme: dark         #   light | dark - optional, derived from --bg otherwise
  enhanced: false     #   optional
  colors: true        #   optional; false keeps classic's own palette. When
                      #   true (default) classic's ground/ink/border/accent
                      #   tokens are fed from THIS crate's bg, card, panel,
                      #   ink, dim, edge and accent, so the embedded pages
                      #   stop showing classic's stock slate under a skin.
                      #   Only tokens the crate declares are used; a token
                      #   the operator set in classic's own theme editor
                      #   always wins, and an ink that would fail classic's
                      #   4.5:1 floor on the crate's grounds is dropped.
                      #   See tests/skin-bridge.test.cjs for the crosswalk.

tokens:               # the palette - see the whitelist below
  bg: "#0b0e13"
  card: "#11151c"
  ink: "#d7dce4"
  accent: "#5ac8fa"
  # ...

icons:                # inline SVG, readable block scalars
  caret.svg: |-
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 12 12">...</svg>
  logo-dot.svg: |-
    <svg ...>...</svg>

fonts:                # optional webfonts; base64 or verbatim text
  OFL.txt: |-
    <licence text - required when you ship a font file>
  myfont-400.woff2: "base64dataBase64data..."

css: |-               # optional overlay CSS, see below
  .card { border-style: double; }
```

Uplift ignores unknown top-level keys for forward compatibility. You can
also omit `css` for a pure token skin: tokens alone already restyle every
surface on the dashboard.

### Tokens

Uplift compiles only whitelisted token names and skips anything else with a
warning.

| kind | names |
|---|---|
| color (23) | `bg` `card` `row2` `field` `panel` `edge` `ink` `dim` `accent` `chart-1` `chart-2` `grid` `heat` `frame` `red` `good` `warn` `bad` `hdr-ink` `hdr-edge` `hdr-hover` `gs-tab` `gs-tab-ink` |
| font (2) | `mono` `sans` - CSS font stacks |
| weight (1) | `hdr-weight` - `normal`, `bold`, or `100`–`900` |
| size (1) | `radius` - `0px`–`32px`; the single corner radius for every rectangular box (message bubbles, inputs, selects, menus). Default is 0 (sharp). |

Colors accept `#rgb`, `#rgba`, `#rrggbb`, `#rrggbbaa`,
`rgb()/rgba()/hsl()/hsla()`, and named CSS colors. In almost every skin you
will set the backgrounds `bg` (page), `card`, `row2` (alternating rows),
`field` (inputs), `panel`, and `edge` (borders), plus the text inks `ink`
(primary) and `dim` (secondary). Keep `good`, `warn`, `bad`, and `red`
distinct from each other, because charts and status badges rely on them.

### Icons

Four icon basenames wire directly into CSS variables: `caret`, `close`,
`logo-dot`, and `grip` (as `icons/caret.svg` -> `--icon-caret`, and so on).
Uplift still serves any *other* file you place under `icons/`, so you can
add scene art and reference it from your overlay CSS with a **relative**
URL:

```css
.card::before { background-image: url("res/icons/my-cat.svg"); }
```

Use relative `res/...` paths so your skin works both as a drop-in file and
as a bundled working copy. A typo in a `res/` path fails silently (the icon
simply never shows up), so double-check your spelling.

### Fonts

Files under `fonts:` are extracted into the working copy's `fonts/`
directory and served at `/uplift/api/skins/<dir>/res/fonts/<file>`. Uplift
does not wire them in automatically: declare `@font-face` in your overlay
CSS and point the `mono` or `sans` tokens at that font family:

```css
@font-face { font-family: 'My Mono'; font-style: normal; font-weight: 400;
  src: url('res/fonts/myfont-400.woff2') format('woff2'); }
```

Whenever you include a font file, include its licence text alongside it in
the crate (`fonts/OFL.txt` for OFL fonts). A bundled test enforces this.

### Overlay CSS

Uplift wraps every selector you write (and only what you write) in a scope
selector, so you can write plain CSS selectors:

```css
/* you write */        /* engine serves */
.card { ... }   -->    :root[data-theme="<dir>"] .card { ... }
```

Set `html { color-scheme: dark; }` (or `light`) to match `classic.theme` so
native scrollbars and form controls fit your skin.

## Rules the engine cares about

**Motion.** The dashboard has a global motion toggle that sets
`html[data-motion="off"]`. That toggle only stops the base CSS's own
animated classes, so **gate every `@keyframes`, `animation`, or
`transition` in your overlay** behind `:root:not([data-motion="off"])`.
Otherwise, your skin keeps moving even when motion is turned off:

```css
@keyframes blink { 50% { opacity: .2 } }
:root:not([data-motion="off"]) .card::before { animation: blink 2s infinite }
```

You can leave `@keyframes` blocks ungated, as long as the *selectors that
apply the animation* are gated. Uplift shows an advisory warning in the skin
listing if you miss one (it will not block the skin from loading).

**Load.** The board sets `html[data-load]` from `0` (idle) to `4` (flat out) from how much of the recent time the server was busy, like a load average: any request in flight counts as busy, however many. A server that stays busy, even with one request at a time, climbs to `4` in about half a minute; when nothing runs, the level winds down the same way and reaches `0` after about a minute. A short gap between requests barely moves it. Use it to make a skin react to work, for example `html[data-load="4"] .card { ... }`. The attribute is written only when the level changes, so selectors on it are cheap. It is state, not motion: it stays set with motion off, so gate any
animation you hang on it as usual. MAGI is the worked example.

**Size caps.** Crate ≤ 1 MB, single resource ≤ 512 KB, extracted working
copy ≤ 8 MB.

**Header text slots.** Uplift caps `.logo::after` at 24 characters with an
ellipsis. Put longer strings in `.logo .logo-below::after` (max-width
260 px, ellipsized; at 9 px mono, about 50 characters fit).

## Authoring workflow

1. **Start from an example.** Look at the crates in
   [`omlx_uplift/skins-example/`](../omlx_uplift/skins-example) in the repo
   (also unpacked under `.bundled-*` in your skins directory).
   `night-watch.yml` is a minimal light token skin, while `shodan.yml` shows
   the full feature set (icons, webfonts, and heavy overlay CSS). Copy one
   and change its `label` first so you do not mix it up with the original.
2. **Drop it in your skins directory.** Save it as
   `~/.omlx/uplift/skins/myskin.yml` and refresh the dashboard. *My Skin*
   appears in the header theme picker: hover to preview it, click to keep
   it.
3. **Iterate on the working copy or the crate.** When you edit
   `myskin-<mtime>/overlay.css` by hand, a browser refresh picks up your
   changes right away without re-extracting (the CSS cache tracks that
   file's mtime). When you are happy with it, pack your edits back into a
   single YAML crate with `omlx-uplift skin compile`:

   ```bash
   omlx-uplift skin compile ~/.omlx/uplift/skins/myskin-1730000000 -o myskin.yml
   ```

   `compile` is deterministic and preserves resources byte-for-byte. Run
   `omlx-uplift skin decompile myskin.yml` to unpack a crate into a working
   copy (it never overwrites an existing directory).
4. **Share it.** A skin is just one file: send people your `.yml`. To bundle
   a skin into Uplift itself, place the crate in
   `omlx_uplift/skins-example/` in the repo; Uplift ships it as package data
   and unpacks it on every install at the next server start.

## Failure posture

A broken skin can never take down the dashboard:

* Malformed YAML, an unsupported newer `skin_version`, or an oversized crate
  → Uplift skips the whole skin and shows the reason in the picker listing
  (including `stale` / `yml_newer` hints).
* One invalid token key or value → Uplift skips just that token with a
  warning and loads the rest of the skin.
* An undecodable resource → Uplift skips that resource on its own.

If your skin appears to do nothing, check for a YAML syntax error (shown in
the picker listing), a misspelled token name (ignored unless it is on the
whitelist), or a typo in a `res/` path.

## Checklist before shipping

- [ ] `skin_version: 1`, lowercase-hyphen crate name, and a clear `label`
- [ ] Every token key is on the whitelist and every value parses for its kind
- [ ] `classic.theme` is set and matches `--bg`
- [ ] Every animation and transition is gated on `[data-motion]`
- [ ] All `url('res/...')` references point to files shipped in the crate
- [ ] Every font ships with its licence file
- [ ] Overlay CSS sets `color-scheme`
- [ ] Tested via drop-in at both wide and ~1000 px windows, with charts,
      badges, and the model editor open
