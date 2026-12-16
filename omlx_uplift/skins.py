# SPDX-License-Identifier: Apache-2.0
"""Uplift skin system (design v1, 2026-09-22; search-path rework 2026-09-25).

Skins are CSS-only themes found in ONE scan root per runtime:
``<base>/uplift/skins/`` where <base> resolves like the metrics store
(server base_path -> OMLX_BASE_PATH -> ~/.omlx — so the omlx-dev service,
which runs with OMLX_BASE_PATH=~/.omlx-dev, scans ~/.omlx-dev/uplift/skins).
The root holds two kinds of working copies:

* ``.bundled-<name>-<stamp>/`` — unpacked by ``sync_bundled`` at SERVER
  STARTUP from the crates shipped inside the uplift package (keg). The
  crates never land in a user dir; only these marked working copies do.
  Dirs carrying our ``.bundled`` marker whose stamp the current update
  superseded are pruned by the next sync — user content is never deleted.
* ``<name>-<mtime>/`` (+ optional ``<name>.yml`` crate) — the user dir:
  crates dropped by hand and their working copies. A user dir or crate
  shadows the bundled skin of the same base name, so a customization
  survives every update.

Two encodings of one format (design section 2):

* crate: ``<name>.yml`` — single-file distribution (tokens + inline b64
  resources + overlay CSS block scalar).
* working copy: ``<name>-<mtime>/`` — the SERVING source of truth. Created
  by extraction at scan time, NEVER overwritten afterwards (protects hand
  edits); extracted files win over the crate.

Serving contract (section 3): compiled ``theme.css`` scoped to
``:root[data-theme="<dir>"]`` cached in-process keyed by directory mtimes,
plus whitelisted resource files served through the same static machinery
(ETag/304) the rest of uplift uses. Everything here is pure-Python + PyYAML
(ships in the omlx runtime); no disk precompute, no restart to add a skin.

Failure posture (section 6): a bad skin never breaks the page. Malformed
YAML or unsupported ``skin_version`` skips the WHOLE skin with a reason
surfaced in the listing; a bad token key/value or an undecodable resource is
skipped individually with a warning and the skin still loads.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("omlx_uplift.skins")

SUPPORTED_SKIN_VERSION = 1

# --- name / path whitelists (design sections 2.1, 6) -----------------------
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")                 # crate <name>
# working copy; the optional '.bundled-' prefix marks engine-unpacked
# copies of the skins shipped in the uplift package (see sync_bundled)
DIR_RE = re.compile(r"^(?:\.bundled-)?[a-z0-9][a-z0-9-]*(-\d{10})?$")
_RES_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# served relpaths: declared resources live under icons/ or fonts/ only
RES_RE = re.compile(r"^(?:icons|fonts)/[A-Za-z0-9][A-Za-z0-9._-]*$")

# Fixed icon vocabulary: icons/<basename>.<ext> -> --icon-<basename>.
# Anything else present under icons/ is servable but gets no CSS variable
# (forward compat: unknown names are ignored, design section 4).
#   caret    dropdown carets (nav + collapsed timespan chips)
#   close    every close/remove/cancel control (card X, request cancel, ...)
#   logo-dot header telemetry lamp
#   grip     layout-editing drag handle (the hatched card-grip mark)
ICON_BASENAMES = ("caret", "close", "logo-dot", "grip")

# Size caps (design 2.1): crate 1 MB, per-resource 512 KB, extracted 8 MB.
MAX_CRATE_BYTES = 1 * 1024 * 1024
MAX_RESOURCE_BYTES = 512 * 1024
MAX_EXTRACTED_BYTES = 8 * 1024 * 1024

# --- token vocabulary (design section 6) ----------------------------------
# The color grounds/inks of uplift.css :root + the header-chrome trio
# (+ the optional GS-TAB nav pair, see COLOR_TOKENS) + the two font
# stacks. Unknown token keys are IGNORED (forward compat).
COLOR_TOKENS = frozenset({
    "bg", "card", "row2", "field", "panel", "edge", "ink", "dim", "accent",
    "chart-1", "chart-2", "grid", "heat", "frame", "red", "good", "warn",
    "bad", "hdr-ink", "hdr-edge", "hdr-hover",
    # GS-TAB (2026-10-11): optional active-tab pair for the server
    # settings strip. CSS defaults to the palette (--dim ground, dark
    # ink); a crate declares these only when its --dim is too close to
    # its own accent language. The contract (distance from the signage
    # trio + ink contrast) is gated over every bundled crate in
    # tests/test_skins_gs_tab.py.
    "gs-tab", "gs-tab-ink",
})
FONT_TOKENS = frozenset({"mono", "sans"})
NUMERIC_TOKENS = frozenset({"hdr-weight"})
# U82 shape knob: ONE radius for every rectangular box (bubbles, inputs,
# selects, menus). Plain px, bounded — a skin saying 'soft' or a 400px
# blob is a crate bug, not a style.
SIZE_TOKENS = frozenset({"radius"})
TOKEN_KIND = {**{k: "color" for k in COLOR_TOKENS},
              **{k: "font" for k in FONT_TOKENS},
              **{k: "weight" for k in NUMERIC_TOKENS},
              **{k: "size" for k in SIZE_TOKENS}}

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_FUNC_RE = re.compile(
    r"^(?:rgb|rgba|hsl|hsla)\(\s*[\d%.a-zA-Z,\s/]+\)\s*$")
_NAMED_RE = re.compile(r"^(?:[a-z]+|transparent|currentcolor|currentColor)$")
_WEIGHT_RE = re.compile(r"^(?:[1-9]00|normal|bold)$")
_SIZE_RE = re.compile(r"^(?:0|[1-9]|[1-2][0-9]|3[0-2])px$")
_FONT_RE = re.compile(r"^[A-Za-z0-9 ,\"'._-]+$")


def _valid_token(name: str, value: str) -> bool:
    kind = TOKEN_KIND.get(name)
    if kind == "color":
        return bool(_HEX_RE.match(value) or _FUNC_RE.match(value)
                    or _NAMED_RE.match(value))
    if kind == "font":
        return bool(_FONT_RE.match(value)) and len(value) <= 300
    if kind == "weight":
        return bool(_WEIGHT_RE.match(value))
    if kind == "size":
        return bool(_SIZE_RE.match(value))
    return False


# ---------------------------------------------------------------------------
# Motion governance (SPARK-2)
# ---------------------------------------------------------------------------
# The motion switch sets html[data-motion="off"]. The base CSS force-kills
# only ITS OWN animated classes (.feed-item, .badge), so an overlay that
# animates without consulting the attribute keeps moving after the user
# asked for stillness — the switch would lie. Crates therefore gate every
# animation/transition behind a selector that tests [data-motion].
# This is a CONVENTION we WARN about, never a hard error: the forward-compat
# rule (a skin must keep loading) outranks motion governance.
_MOTION_PROP_RE = re.compile(
    r"^(?:-webkit-|-moz-)?(?:animation|animation-name|transition|"
    r"transition-property|transition-behavior)$")
#: values that animate nothing — warning on them would be noise
_MOTION_INERT_VALUES = frozenset(
    {"none", "initial", "unset", "revert", "revert-layer"})
#: the guard a selector chain must contain to be considered governed
MOTION_GUARD = "[data-motion"
_KEYFRAMES_AT_RE = re.compile(r"^@(?:-webkit-|-moz-)?keyframes\b")


def _strip_css_comments(css: str) -> str:
    """Comments replaced by a single space (positions shift, structure does
    not). An unterminated comment runs to the end of the sheet, as in CSS."""
    out: list[str] = []
    i = 0
    while True:
        j = css.find("/*", i)
        if j < 0:
            out.append(css[i:])
            return "".join(out)
        out.append(css[i:j])
        out.append(" ")
        k = css.find("*/", j + 2)
        if k < 0:
            return "".join(out)
        i = k + 2


def _css_atom_span(text: str, i: int) -> int:
    """Length of one indivisible token at position i: a quoted string or a
    url(...) group. Both may legally contain ';' and '{' '}', which the
    scanner must not treat as structure (data-URI cursors are common in
    crates). Returns 1 for any ordinary character."""
    ch = text[i]
    if ch in "\"'":
        j = i + 1
        while j < len(text):
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == ch:
                return j + 1 - i
            j += 1
        return len(text) - i           # unterminated: swallow the rest
    if ch in "uU":
        head = text[i:i + 4].lower()
        if head.startswith("url("):
            depth, j = 0, i + 3
            while j < len(text):
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                    if depth == 0:
                        return j + 1 - i
                j += 1
            return len(text) - i
    return 1


def _check_motion_decl(decl: str, stack: list[str],
                       warns: list[str], seen: set) -> None:
    """One declaration + the at-rule/selector chain it sits in -> a warning
    when it animates and nothing in the chain tests [data-motion]."""
    if not stack or ":" not in decl:
        return
    if any(_KEYFRAMES_AT_RE.match(pre or "") for pre in stack):
        return                    # a keyframe body defines, it does not play
    prop, _, value = decl.partition(":")
    prop = prop.strip().lower()
    if not _MOTION_PROP_RE.match(prop):
        return
    words = value.strip().lower().split()
    if words and words[0] in _MOTION_INERT_VALUES:
        return                    # `animation: none` stops, never starts
    chain = " ".join(p.strip() for p in stack if p and p.strip())
    if MOTION_GUARD in chain:
        return
    selector = chain
    if selector.startswith("@") and " " in selector:
        # drop the at-rule wrapper from the message, keep the readable part
        selector = selector[selector.rfind(")") + 1:].strip() or chain
    selector = " ".join(selector.split())[:80]
    key = (prop, selector)
    if key in seen:
        return
    seen.add(key)
    warns.append(
        f'ungated {prop} on "{selector}": nothing in its selector tests '
        f'{MOTION_GUARD}="..."], so the motion switch cannot stop it — '
        f'prefix the selector with :root:not([data-motion="off"])')


def motion_warnings(css: str) -> list[str]:
    """Warnings for ungated animation/transition declarations in overlay CSS.

    Approximation by design (SPARK-2): a declaration-block scan, not a CSS
    parser. A declaration counts as governed when ANY part of its enclosing
    at-rule/selector chain mentions ``[data-motion``. ``@keyframes`` bodies
    are skipped (they define frames; the use site is what must be gated).
    Never raises and never rejects — a warned skin still loads.
    """
    if not css or ("animation" not in css and "transition" not in css):
        return []
    text = _strip_css_comments(css)
    warns: list[str] = []
    seen: set = set()
    stack: list[str] = []
    pending: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'uU":
            span = _css_atom_span(text, i)
            pending.append(text[i:i + span])
            i += span
            continue
        if ch == "{":
            stack.append("".join(pending).strip())
            pending = []
        elif ch == "}":
            _check_motion_decl("".join(pending), stack, warns, seen)
            pending = []
            if stack:
                stack.pop()
        elif ch == ";":
            _check_motion_decl("".join(pending), stack, warns, seen)
            pending = []
        else:
            pending.append(ch)
        i += 1
    _check_motion_decl("".join(pending), stack, warns, seen)
    return warns


def skins_root(base: Path | None = None) -> Path:
    """<base>/uplift/skins — user dir; same base resolution as the metrics
    store (server base_path -> OMLX_BASE_PATH -> ~/.omlx, so the omlx-dev
    service with OMLX_BASE_PATH=~/.omlx-dev scans ~/.omlx-dev/uplift/skins)."""
    if base is None:
        base = Path(_resolve_base_path())
    return Path(base) / "uplift" / "skins"



# ---------------------------------------------------------------------------
# Bundled skins: unpacked from the uplift package (in-keg crates) into the
# base-dir user skins root at SERVER STARTUP (autopatch), never on a
# browser hit. No crate .yml is ever copied into a user dir any more.
# ---------------------------------------------------------------------------

#: Prefix marking engine-owned working copies of the skins shipped in the
#: uplift package. They live IN the user scan root (no separate dir), are
#: listed like any other skin, and are the ONLY dirs sync_bundled may
#: delete — and even then only when they also carry the ".bundled" marker
#: file inside and their stamp was superseded by the current package.
BUNDLED_PREFIX = ".bundled-"

_package_crates_cache: dict[str, tuple[tuple, dict]] = {}


def bundled_package_dir() -> Path:
    """skins-example/ shipped inside the uplift package (the keg). Crates
    stay HERE — the user dir only ever receives unpacked working copies."""
    return Path(__file__).resolve().parent / "skins-example"


def bundled_stamp(blob: bytes) -> str:
    """Stable 10-digit version stamp for crate content (DIR_RE-shaped at
    dir level). Content-addressed: the same crate unpacks to the same dir
    name everywhere and across reinstalls (idempotent); ANY edit changes
    the stamp, and the superseded dir is pruned by the next sync."""
    h = hashlib.sha256(blob).hexdigest()
    return str(1_000_000_000 + int(h[:8], 16) % 9_000_000_000)


def package_crates() -> dict[str, bytes]:
    """{name: crate bytes} for every VALID crate shipped in the package.
    Cached on (dir, per-file mtimes). An unreadable or invalid crate is
    skipped with a warning — one broken bundled skin never breaks the
    whole scan, and never breaks startup."""
    src = bundled_package_dir()
    try:
        sig = (str(src), tuple(sorted(
            (p.name, p.stat().st_mtime_ns) for p in src.glob("*.yml"))))
    except OSError:
        return {}
    hit = _package_crates_cache.get("crates")
    if hit and hit[0] == sig:
        return hit[1]
    crates: dict[str, bytes] = {}
    if src.is_dir():
        for p in sorted(src.glob("*.yml")):
            if not NAME_RE.match(p.stem):
                continue
            try:
                raw = p.read_bytes()
            except OSError as exc:
                log.warning("bundled skin %s: cannot read: %s", p.stem, exc)
                continue
            crate, reason = parse_crate(raw)
            if crate is None:
                log.warning("bundled skin %s: skipped: %s", p.stem, reason)
                continue
            crates[p.stem] = raw
    _package_crates_cache["crates"] = (sig, crates)
    return crates


def _dir_base(dir_name: str) -> str:
    """Base name of a working-copy dir name (strips the -<stamp> suffix)."""
    return re.sub(r"-\d{10}$", "", dir_name)


def sync_bundled(root: Path | None = None) -> dict:
    """Unpack bundled crates into ``<root>/.bundled-<name>-<stamp>/`` and
    prune the bundled dirs this update superseded. Call ONCE at server
    startup — the scan serves; it must not write.

    Safety rules:
    * Never overwrite: an existing current-stamp dir is left alone.
    * Prune only what the engine owns: a dir whose name matches
      ``.bundled-<name>`` for a SHIPPED skin, or that still carries our
      ``.bundled`` marker. User dirs can never match either test.
    * A skin dropped from the package is pruned once its marker is there
      (its working copy was engine-owned); a dir without the marker is
      never deleted, even on a name clash with hand-made content.
    Returns {"installed": [...], "pruned": [...]} for logging and tests."""
    root = skins_root() if root is None else Path(root)
    crates = package_crates()
    installed: list[str] = []
    pruned: list[str] = []
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log.warning("bundled skins: cannot create %s: %s", root, exc)
        return {"installed": installed, "pruned": pruned}

    want: dict[str, str] = {}  # skin name -> dir name to keep (current ver)
    for name, raw in crates.items():
        stamp = bundled_stamp(raw)
        dir_name = f"{BUNDLED_PREFIX}{name}-{stamp}"
        if (root / dir_name).is_dir():
            want[name] = dir_name
            continue  # already unpacked at this version (idempotent)
        # extract_crate enforces NAME_RE on the crate name, which the
        # '.bundled-' prefix breaks — unpack by hand into the prefixed dir.
        extracted, warns, err = _extract_into(root, dir_name, raw)
        if err:
            # no want entry -> the older bundled dir (if any) survives as fallback
            log.warning("bundled skin %s: unpack failed: %s", name, err)
            continue
        for w in warns:
            log.warning("bundled skin %s: %s", dir_name, w)
        want[name] = dir_name
        try:
            (root / dir_name / ".bundled").write_text(
                f"uplift bundled skin {name} stamp {stamp}\n",
                encoding="utf-8")
        except OSError:
            pass
        installed.append(dir_name)

    # Prune superseded bundled dirs. Marker-gated so user content is
    # untouchable. A stale marker copy is deleted only when (a) the newer
    # version of the same skin actually unpacked (otherwise keep it as a
    # fallback for a failed unpack), or (b) the skin left the package
    # altogether. A no-marker dir with a clashing name is never deleted.
    # If the package crate dir is unreadable this boot, prune nothing —
    # "cannot see the crates" must not read as "all skins were removed".
    import shutil
    package_visible = bundled_package_dir().is_dir()
    try:
        existing = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        existing = []
    for p in existing:
        if not package_visible:
            break  # crates invisible this boot: prune nothing
        if not p.name.startswith(BUNDLED_PREFIX):
            continue
        name = _dir_base(p.name[len(BUNDLED_PREFIX):])
        if want.get(name) == p.name:
            continue  # current version of a still-shipped skin
        if not (p / ".bundled").is_file():
            continue  # not ours: never delete user content
        if name in want and not (root / want[name]).is_dir():
            continue  # new version failed to unpack: keep the fallback
        if name not in want and name in crates:
            continue  # crate ships but unpack failed this boot: keep fallback
        try:
            shutil.rmtree(p)
            pruned.append(p.name)
        except OSError as exc:
            log.warning("bundled skin %s: prune failed: %s", p.name, exc)
    # Legacy cleanup (rework 2026-09-25): `omlx-uplift install` used to
    # COPY bundled crates into this very dir. A copy byte-identical to the
    # shipped crate — and whose extracted working copy is likewise
    # unmodified — is pure duplication: drop the .yml and its working
    # dirs. Anything hand-edited (the .yml or any working copy's skin.yml)
    # is kept: it now SHADOWS the bundled skin, user wins over updates.
    for name, raw in crates.items():
        legacy = root / f"{name}.yml"
        try:
            if not (legacy.is_file() and legacy.read_bytes() == raw):
                continue
            stale_dirs = [d for d in existing
                          if not d.name.startswith(BUNDLED_PREFIX)
                          and _dir_base(d.name) == name]
            if any(not (d / "skin.yml").is_file()
                   or (d / "skin.yml").read_bytes() != raw
                   for d in stale_dirs):
                continue  # a working copy was hand-edited: keep the group
            legacy.unlink()
            pruned.append(legacy.name)
            for d in stale_dirs:
                shutil.rmtree(d)
                pruned.append(d.name)
        except OSError as exc:
            log.warning("bundled skin %s: legacy yml cleanup failed: %s",
                        name, exc)

    for w in installed:
        log.info("bundled skin: unpacked %s", w)
    for w in pruned:
        log.info("bundled skin: pruned superseded %s", w)
    return {"installed": installed, "pruned": pruned}


def _extract_into(root: Path, dir_name: str, yml_bytes: bytes):
    """Crate bytes -> ``<root>/<dir_name>/`` working copy, never overwrite.
    Same layout/validation as extract_crate without the name regex gate
    (sync_bundled supplies the prefixed dir name)."""
    target = root / dir_name
    if target.is_dir():
        return dir_name, [], None
    crate, reason = parse_crate(yml_bytes)
    if crate is None:
        return None, [], reason
    warnings: list[str] = []
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        return dir_name, [], None
    total = len(yml_bytes)

    def _write(rel: str, blob: bytes, meta_file: bool = False):
        nonlocal total
        p = _safe_child(target, rel)
        if p is None:
            warnings.append(f"skipped {rel}: path escaped skin dir")
            return
        if (not meta_file and len(blob) > MAX_RESOURCE_BYTES) \
                or total + len(blob) > MAX_EXTRACTED_BYTES:
            warnings.append(f"skipped {rel}: size cap exceeded")
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(blob)
            total += len(blob)
        except OSError as exc:
            warnings.append(f"skipped {rel}: {exc}")

    _write("skin.yml", yml_bytes, meta_file=True)
    if crate["css"]:
        blob, err = _decode_resource(crate["css"], total)
        if blob is None:
            warnings.append(f"skipped overlay.css: {err}")
        else:
            _write("overlay.css", blob)
    warnings.extend(motion_warnings(crate["css"]))
    for subdir, mapping in (("icons", crate["icons"]),
                            ("fonts", crate["fonts"])):
        for res_name in sorted(mapping):
            rel = _res_target(subdir, res_name)
            if rel is None:
                warnings.append(f"skipped {subdir}/{res_name}: name not whitelisted")
                continue
            blob, err = _decode_resource(mapping[res_name], total)
            if blob is None:
                warnings.append(f"skipped {rel}: {err}")
                continue
            _write(rel, blob)
    return dir_name, warnings, None


def _resolve_base_path() -> str:
    # PATHS-1: family A (per-instance base) via the shared ladder; the
    # docstring on skins_root() documents why skins follow the server's
    # own base dir (omlx-dev gets ~/.omlx-dev/uplift/skins).
    from . import paths as _paths

    return str(_paths.server_base_dir())


# ---------------------------------------------------------------------------
# Crate parsing (never raises; returns (crate|None, reason))
# ---------------------------------------------------------------------------

def parse_crate(raw: str | bytes):
    """Parse crate YAML. Returns (crate_dict, None) or (None, reason)."""
    import yaml

    if isinstance(raw, bytes):
        if len(raw) > MAX_CRATE_BYTES:
            return None, f"file larger than {MAX_CRATE_BYTES} bytes"
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, "not valid UTF-8"
    if len(raw.encode("utf-8")) > MAX_CRATE_BYTES:
        return None, f"file larger than {MAX_CRATE_BYTES} bytes"
    try:
        data = yaml.safe_load(raw)
    except Exception as exc:  # yaml.YAMLError + any decoder surprise
        return None, f"malformed YAML: {exc}"
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None, "top level is not a mapping"
    try:
        version = int(data.get("skin_version", 1))
    except (TypeError, ValueError):
        return None, "skin_version is not an integer"
    if version > SUPPORTED_SKIN_VERSION:
        return None, (f"skin_version {version} newer than supported "
                      f"{SUPPORTED_SKIN_VERSION}")
    crate = {"skin_version": version, "raw": raw}
    label = data.get("label")
    crate["label"] = label if isinstance(label, str) and label.strip() else None
    classic = data.get("classic")
    crate["classic"] = classic if isinstance(classic, dict) else {}
    tokens = data.get("tokens")
    crate["tokens"] = {k: v for k, v in tokens.items()
                       if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(tokens, dict) else {}
    icons = data.get("icons")
    crate["icons"] = {k: v for k, v in icons.items()
                      if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(icons, dict) else {}
    # fonts: second resource map (post-v1 engine addition) — files land in
    # the working copy's fonts/ dir and are served from there; nothing is
    # auto-emitted, a skin's overlay declares @font-face with
    # url(/uplift/api/skins/<dir>/res/fonts/<file>). Unknown to v1 loaders:
    # ignored, so the skin degrades to fallback fonts (forward-compat rule).
    fonts = data.get("fonts")
    crate["fonts"] = {k: v for k, v in fonts.items()
                      if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(fonts, dict) else {}
    css = data.get("css")
    crate["css"] = css if isinstance(css, str) else ""
    # Unknown top-level keys: ignored (forward compat), not an error.
    return crate, None


def _decode_resource(value: str, total_written: int):
    """Decoded bytes for a crate resource value, or (None, reason).

    Binary resources are base64 by spec. A readable block scalar whose
    characters happen to spell a base64 shape is kept verbatim (it decodes
    to printable text AND carries whitespace, so it was authored as text);
    a value that is not base64 at all is kept verbatim as UTF-8 (design
    2.1: text block scalars are first-class, b64 tolerated for any value)."""
    blob = None
    compact = "".join(value.split())
    if re.fullmatch(r"[A-Za-z0-9+/]{4,}={0,2}", compact):
        try:
            cand = base64.b64decode(compact, validate=True)
            try:
                text = cand.decode("utf-8")
                printable = all(c in "\n\t\r" or ord(c) >= 32 for c in text)
                if not (printable and any(c in value for c in " \n")):
                    blob = cand  # binary payload, or genuine single-line b64
            except UnicodeDecodeError:
                blob = cand  # binary payload
        except (binascii.Error, ValueError):
            blob = None  # b64 shape but undecodable padding: keep as text
    if blob is None:
        blob = value.encode("utf-8")
    if len(blob) > MAX_RESOURCE_BYTES:
        return None, f"resource larger than {MAX_RESOURCE_BYTES} bytes"
    if total_written + len(blob) > MAX_EXTRACTED_BYTES:
        return None, "skin extracted size cap (8 MB) exceeded"
    return blob, None


def _safe_child(root: Path, rel: str) -> Path | None:
    """root/rel resolved, still inside root (no '..', no symlink escape)."""
    if not rel or rel.startswith("/") or "\x00" in rel:
        return None
    try:
        p = (root / rel).resolve()
    except (OSError, ValueError):
        return None
    if p == root.resolve() or not p.is_relative_to(root.resolve()):
        return None
    return p


def _res_target(subdir: str, res_name: str) -> str | None:
    """Validate a crate resource-map key as '<subdir>/<file>'; return the
    relpath (icons/ and fonts/ only — RES_RE is the serve-side whitelist)."""
    rel = f"{subdir}/{res_name}"
    if not RES_RE.match(rel) or not _RES_NAME_RE.match(res_name):
        return None
    return rel


# ---------------------------------------------------------------------------
# Extraction: crate -> working copy (idempotent, NEVER overwrite)
# ---------------------------------------------------------------------------

def extract_crate(root: Path, name: str, yml_bytes: bytes, mtime: int):
    """Create ``<root>/<name>-<mtime>/`` from a crate. Returns (dir_name|None,
    warnings, error|None). An existing directory is never touched."""
    dir_name = f"{name}-{int(mtime)}"
    if not DIR_RE.match(dir_name):
        return None, [], f"invalid directory name {dir_name!r}"
    target = root / dir_name
    if target.is_dir():
        return dir_name, [], None  # never overwrite hand edits
    crate, reason = parse_crate(yml_bytes)
    if crate is None:
        return None, [], reason
    warnings: list[str] = []
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        return dir_name, [], None  # lost a race but the dir is there
    total = len(yml_bytes)

    def _write(rel: str, blob: bytes, meta_file: bool = False):
        nonlocal total
        p = _safe_child(target, rel)
        if p is None:
            warnings.append(f"skipped {rel}: path escaped skin dir")
            return False
        # the per-resource cap guards resources; skin.yml is the crate copy
        # itself and is already capped by MAX_CRATE_BYTES at parse time
        if (not meta_file and len(blob) > MAX_RESOURCE_BYTES) \
                or total + len(blob) > MAX_EXTRACTED_BYTES:
            warnings.append(f"skipped {rel}: size cap exceeded")
            return False
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "wb") as fh:  # no follow-replace: fresh dir anyway
                fh.write(blob)
            total += len(blob)
            return True
        except OSError as exc:
            warnings.append(f"skipped {rel}: {exc}")
            return False

    # skin.yml verbatim (the working copy is self-describing)
    _write("skin.yml", yml_bytes, meta_file=True)
    # overlay.css from css: (absent when the crate carries none)
    css = crate["css"]
    if css:
        blob, err = _decode_resource(css, total)
        if blob is None:
            warnings.append(f"skipped overlay.css: {err}")
        else:
            _write("overlay.css", blob)
    warnings.extend(motion_warnings(css))
    # icons + fonts: decoded; a bad entry only skips itself (fallback
    # cascade, sec 4); unknown names stay servable but get no variable
    for subdir, mapping in (("icons", crate["icons"]), ("fonts", crate["fonts"])):
        for res_name in sorted(mapping):
            rel = _res_target(subdir, res_name)
            if rel is None:
                warnings.append(f"skipped {subdir}/{res_name}: name not whitelisted")
                continue
            blob, err = _decode_resource(mapping[res_name], total)
            if blob is None:
                warnings.append(f"skipped {rel}: {err}")
                continue
            _write(rel, blob)
    for w in warnings:
        log.warning("skin %s: %s", dir_name, w)
    return dir_name, warnings, None


# ---------------------------------------------------------------------------
# Scan / listing (design section 3 response shape)
# ---------------------------------------------------------------------------

def _load_dir_meta(skin_yml_path: Path):
    """Parse a working copy's skin.yml with an mtime-keyed parse cache."""
    key = str(skin_yml_path)
    try:
        st = skin_yml_path.stat()
    except OSError:
        return {}
    cached = _META_CACHE.get(key)
    if cached and cached[0] == (st.st_mtime, st.st_size):
        return cached[1]
    crate, _reason = parse_crate(skin_yml_path.read_bytes())
    meta = crate or {}
    _META_CACHE[key] = ((st.st_mtime, st.st_size), meta)
    return meta


_META_CACHE: dict[str, tuple, dict] = {}

_CSS_CACHE: dict[str, tuple[tuple, tuple[bytes, str]]] = {}

_WARN_CACHE: dict[str, tuple[tuple, list[str]]] = {}

_LIST_CACHE: dict[str, tuple[tuple, list[dict]]] = {}

_RES_CACHE: dict[str, tuple[tuple[int, int], tuple[bytes, str, float]]] = {}


def invalidate_caches() -> None:
    _META_CACHE.clear()
    _CSS_CACHE.clear()
    _WARN_CACHE.clear()
    _LIST_CACHE.clear()
    _RES_CACHE.clear()


def _stat_sig(p: Path) -> tuple[int, int]:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, -1)


def _root_scan_sig(root: Path) -> tuple | None:
    """Fast stat-only signature of the skins root. Returns None when any
    recognised top-level .yml crate has no matching working directory yet,
    so the first scan still extracts (or records the broken-crate reason)."""
    try:
        items = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return None
    dir_names = {
        e.name for e in items
        if e.is_dir(follow_symlinks=False) and DIR_RE.match(e.name)
    }
    sig: list[tuple] = []
    for e in items:
        name = e.name
        if name.endswith(".yml") and e.is_file(follow_symlinks=True):
            stem = name[:-4]
            if not NAME_RE.match(stem):
                continue
            try:
                st = e.stat()
            except OSError:
                return None
            want = f"{stem}-{int(st.st_mtime)}"
            if want not in dir_names:
                return None
            sig.append(("y", name, st.st_mtime_ns, st.st_size))
        elif name in dir_names:
            d = root / name
            try:
                dst = e.stat(follow_symlinks=False)
            except OSError:
                return None
            sig.append((
                "d", name, dst.st_mtime_ns,
                _stat_sig(d / "skin.yml"),
                _stat_sig(d / "overlay.css"),
                _stat_sig(d / ".extract-warnings"),
            ))
    return tuple(sig)


def _clone_entries(entries: list[dict]) -> list[dict]:
    out: list[dict] = []
    for e in entries:
        c = dict(e)
        if "classic" in c and isinstance(c["classic"], dict):
            c["classic"] = dict(c["classic"])
        if "warnings" in c and isinstance(c["warnings"], list):
            c["warnings"] = list(c["warnings"])
        out.append(c)
    return out


def classic_mapping(crate: dict) -> dict:
    """{theme: light|dark, enhanced: bool, colors: bool, palette: {}} for the
    embedded classic pages (design section 5). Declared values win; else theme
    derives from --bg luminance (light bg -> light, everything else -> dark).
    `colors` gates the UP-68 palette bridge, `palette` feeds it."""
    classic = crate.get("classic") or {}
    theme = classic.get("theme")
    if theme not in ("light", "dark"):
        bg = ""
        for k, v in (crate.get("tokens") or {}).items():
            if k == "bg":
                bg = v
                break
        lum = _luminance(bg)
        theme = "light" if (lum is not None and lum > 0.5) else "dark"
    enhanced = classic.get("enhanced")
    return {"theme": theme, "enhanced": bool(enhanced) if isinstance(
        enhanced, bool) else False,
        # UP-68 (option 5): re-tint the embedded classic pages from this
        # crate's palette? Opt-out per crate for skins whose language depends
        # on classic staying neutral (`classic: {colors: false}`).
        "colors": classic.get("colors") is not False,
        "palette": classic_palette(crate)}


# The crate tokens the classic palette bridge can consume. Ground, ink,
# border, accent only — see omlx_uplift/static/uplift_skinbridge.js (CROSSWALK)
# for why classic's status and action colours stay its own.
CLASSIC_BRIDGE_TOKENS = ("bg", "card", "panel", "ink", "dim", "edge", "accent")


def classic_palette(crate: dict) -> dict:
    """Declared colour tokens an embedded classic page may be tinted from,
    as {crate token: '#rrggbb'}.

    Only tokens the crate DECLARES are listed. An undeclared one would
    inherit uplift.css's default, and several defaults do not mean what the
    classic name means (--good is near-white ink on the board, not green).
    Alpha is dropped rather than composited: classic's sanitizer accepts only
    #rgb/#rrggbb, and a translucent ground laid over classic's own page is
    not a colour anyone can reason about."""
    tokens = crate.get("tokens") or {}
    out = {}
    for key in CLASSIC_BRIDGE_TOKENS:
        if key not in tokens:
            continue
        hexed = _opaque_hex(tokens.get(key))
        if hexed:
            out[key] = hexed
    return out


def _opaque_hex(color):
    """'#rrggbb' for an opaque #rgb/#rrggbb/rgb()/rgba(a=1) value, else None."""
    c = str(color or "").strip().lower()
    if not c:
        return None
    if _HEX_RE.match(c):
        h = c[1:]
        if len(h) == 3:
            return "#" + "".join(ch * 2 for ch in h)
        if len(h) == 6:
            return "#" + h
        return None                      # 4/8 digits = alpha, not opaque
    m = re.match(r"^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)"
                 r"(?:[,/\s]+([\d.]+%?))?\s*\)$", c)
    if not m:
        return None
    if m.group(4) is not None:
        a = float(m.group(4).rstrip("%")) / 100 if m.group(4).endswith("%") \
            else float(m.group(4))
        if a < 0.999:
            return None
    return "#" + "".join(f"{min(255, int(x)):02x}" for x in m.groups()[:3])


def _luminance(color: str):
    """Relative luminance 0..1 for #rgb/#rrggbb/#rrggbbaa or rgb()/rgba();
    None for anything we cannot compute."""
    c = (color or "").strip()
    try:
        if _HEX_RE.match(c):
            h = c[1:]
            if len(h) in (3, 4):
                h = "".join(ch * 2 for ch in h[:3])
            else:
                h = h[:6]
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        else:
            m = re.match(
                r"^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)", c)
            if not m:
                return None
            r, g, b = (int(x) for x in m.groups())
    except ValueError:
        return None
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def _crate_mtime_int(path: Path) -> int:
    try:
        return int(path.stat().st_mtime)
    except OSError:
        return 0


def _dir_ts(dir_path: Path, dir_name: str) -> int:
    m = re.search(r"-(\d{10})$", dir_name)
    if m:
        return int(m.group(1))
    try:
        return int(dir_path.stat().st_mtime)
    except OSError:
        return 0


def list_skins(root: Path | None = None) -> list[dict]:
    """Scan the skins dir: extract any crate that has no working copy for its
    current mtime, then list working-copy entries newest-wins per base name.

    Entry shape (section 3): {name, label, ts, stale, yml_newer, dir,
    classic} plus optional {reason} for crates that failed to load.
    """
    root = skins_root() if root is None else Path(root)
    if not root.is_dir():
        return []
    root_key = str(root)
    sig = _root_scan_sig(root)
    if sig is not None:
        hit = _LIST_CACHE.get(root_key)
        if hit and hit[0] == sig:
            return _clone_entries(hit[1])
    warnings_seen: dict[str, list[str]] = {}

    # 1. crates: parse, extract missing working copies, remember failures
    crate_mtime: dict[str, int] = {}
    broken: list[dict] = []
    try:
        ymls = sorted(root.glob("*.yml"))
    except OSError:
        return []
    for yml in ymls:
        name = yml.stem
        if not NAME_RE.match(name):
            continue  # not a crate we recognise; leave the file alone
        mt = _crate_mtime_int(yml)
        crate_mtime[name] = mt
        want = f"{name}-{mt}"
        if (root / want).is_dir():
            continue
        try:
            raw = yml.read_bytes()
        except OSError as exc:
            broken.append({"name": name, "label": name, "ts": mt,
                           "stale": False, "yml_newer": False, "dir": None,
                           "classic": classic_mapping({}),
                           "reason": f"cannot read file: {exc}"})
            continue
        dir_name, warns, err = extract_crate(root, name, raw, mt)
        if err is not None:
            broken.append({"name": name, "label": name, "ts": mt,
                           "stale": False, "yml_newer": False, "dir": None,
                           "classic": classic_mapping({}), "reason": err})
        elif dir_name:
            warnings_seen[dir_name] = warns
            if warns:  # persist: a scan warning must survive repeat scans
                try:
                    (root / dir_name / ".extract-warnings").write_text(
                        "\n".join(warns), encoding="utf-8")
                except OSError:
                    pass

    # 2. working copies grouped by base name, newest first. Dirs with the
    # '.bundled-' prefix are engine-unpacked copies of the package skins
    # (sync_bundled at startup); a user dir or crate of the same base name
    # SHADOWS them — a hand customization survives every update.
    groups: dict[str, list[dict]] = {}
    try:
        dirs = sorted(root.iterdir())
    except OSError:
        dirs = []
    for d in dirs:
        if not d.is_dir() or d.is_symlink():
            continue  # only real dirs are working copies
        if not DIR_RE.match(d.name):
            continue
        bundled = d.name.startswith(BUNDLED_PREFIX)
        base = _dir_base(d.name[len(BUNDLED_PREFIX):] if bundled else d.name)
        meta = _load_dir_meta(d / "skin.yml")
        label = meta.get("label") or base
        sidecar = d / ".extract-warnings"
        overlay = d / "overlay.css"
        wkey = (
            _stat_sig(d / "skin.yml"),
            _stat_sig(overlay),
            _stat_sig(sidecar),
        )
        whit = _WARN_CACHE.get(str(d))
        if d.name not in warnings_seen and whit and whit[0] == wkey:
            warns = list(whit[1])
        else:
            warns = warnings_seen.get(d.name)
            if warns is None:
                warns = sidecar.read_text(encoding="utf-8").splitlines() \
                    if sidecar.is_file() else []
            # motion governance re-checked against what ACTUALLY SERVES: a
            # hand-edited overlay.css never re-extracts, and bundled dirs get
            # no sidecar (sync_bundled only logs). Dedup keeps the sidecar copy.
            try:
                served_css = overlay.read_text(encoding="utf-8",
                                                errors="replace") \
                    if overlay.is_file() else (meta.get("css") or "")
            except OSError:
                served_css = ""
            for w in motion_warnings(served_css):
                if w not in warns:
                    warns = warns + [w]
            _WARN_CACHE[str(d)] = (wkey, list(warns))
        groups.setdefault(base, []).append({
            "name": None,  # assigned below (base name vs suffixed)
            "dir": d.name,
            "label": label,
            "ts": _dir_ts(d, d.name),
            "stale": False,
            "yml_newer": False,
            "bundled": bundled,
            "classic": classic_mapping(meta),
            "warnings": warns,
        })

    entries: list[dict] = []
    for base, rows in groups.items():
        user_exists = any(not r["bundled"] for r in rows)
        crate_shadows = base in crate_mtime  # a user .yml of the same name
        if user_exists or crate_shadows:
            rows = [r for r in rows if not r["bundled"]]
        if not rows:
            continue
        rows.sort(key=lambda r: (-r["ts"], r["dir"]))
        for i, r in enumerate(rows):
            r["name"] = base if i == 0 else f"{base}-{r['ts']}"
            r["stale"] = i > 0
            mt = crate_mtime.get(base)
            # flag the yml/dir mismatch on the base-name entry only (the one
            # that follows the yml): older pinned versions are stale anyway
            if i == 0 and mt is not None and mt > r["ts"] \
                    and not r["bundled"]:
                r["yml_newer"] = True
            entries.append(r)
    # 3. crates that never became a working copy still show, with a reason
    listed_bases = set(groups)
    for b in broken:
        if b["name"] not in listed_bases:
            entries.append(b)
    entries.sort(key=lambda e: (e["name"]))
    post_sig = _root_scan_sig(root) if not broken else None
    if post_sig is not None:
        _LIST_CACHE[root_key] = (post_sig, _clone_entries(entries))
    return entries


def resolve_sel(entries: list[dict], sel: str) -> dict | None:
    """Resolve a picker selection ('night' or exact 'night-<ts>') to an
    entry; None when unknown."""
    if not sel or not DIR_RE.match(sel):
        return None
    exact = [e for e in entries if e["dir"] == sel]
    if exact:
        return exact[0]
    if re.search(r"-\d{10}$", sel):
        return None  # an explicit suffixed version must exist exactly
    base = [e for e in entries if e["name"] == sel]
    return base[0] if base else None


# ---------------------------------------------------------------------------
# theme.css compile + in-process cache (design section 3)
# ---------------------------------------------------------------------------

_RES_MEDIA = {".png": "image/png", ".svg": "image/svg+xml",
              ".css": "text/css", ".woff2": "font/woff2"}


def res_media_type(rel: str) -> str:
    ext = os.path.splitext(rel)[1].lower()
    return _RES_MEDIA.get(ext, "application/octet-stream")


def read_res(path: Path) -> tuple[bytes, os.stat_result]:
    """Read a whitelisted skin resource file with an mtime+size in-process
    cache so icon/font bursts on skin switch do not re-read disk."""
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size)
    key = str(path)
    hit = _RES_CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1][0], st
    blob = path.read_bytes()
    _RES_CACHE[key] = (sig, (blob, "", st.st_mtime))
    return blob, st


def _file_mtime_ns(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return 0


def theme_css(root: Path, sel_entry: dict) -> tuple[bytes, str]:
    """Compiled stylesheet bytes + strong ETag for a resolved working copy.

    Cache key: (dir, dir mtime, skin.yml mtime, overlay.css mtime) — the
    design's (dir, dir mtime, skin.yml mtime) plus overlay.css content
    mtime, because editing overlay.css in place does not bump the dir
    mtime and a hand edit MUST show on refresh (acceptance, section 9)."""
    root = Path(root)
    d = root / sel_entry["dir"]
    key = (str(d), _file_mtime_ns(d), _file_mtime_ns(d / "skin.yml"),
           _file_mtime_ns(d / "overlay.css"))
    hit = _CSS_CACHE.get(str(d))
    if hit and hit[0] == key:
        return hit[1]

    meta = _load_dir_meta(d / "skin.yml")
    decls, warns = compile_token_decls(meta.get("tokens") or {}, sel_entry["dir"])
    for w in warns:
        log.warning("skin %s: %s", sel_entry["dir"], w)
    icon_decls = compile_icon_decls(d, sel_entry["dir"])

    scope = f':root[data-theme="{sel_entry["dir"]}"]'
    parts = []
    if decls:
        parts.append(f"{scope} {{ {' '.join(decls)} }}\n")
    if icon_decls:
        parts.append(f"{scope} {{\n  " + "\n  ".join(icon_decls) + "\n}\n")

    overlay = None
    ov = d / "overlay.css"
    if ov.is_file():
        try:
            overlay = ov.read_bytes().decode("utf-8", "replace")
        except OSError:
            overlay = None
    elif meta.get("css"):
        overlay = meta["css"]
    if overlay and overlay.strip():
        parts.append("\n" + overlay.strip() + "\n")

    css = ("".join(parts)).encode("utf-8")
    etag = f'"{hashlib.md5(css, usedforsecurity=False).hexdigest()}"'
    _CSS_CACHE[str(d)] = (key, (css, etag))
    return css, etag


def compile_token_decls(tokens: dict, dir_name: str):
    """Validated '--key: value' declarations for a crate/working-copy token
    map. Bad keys and values are skipped individually with warnings."""
    decls, warns = [], []
    for key in sorted(tokens):
        value = tokens[key].strip()
        if key not in TOKEN_KIND:
            warns.append(f"unknown token {key!r} ignored")
            continue
        if not _valid_token(key, value):
            warns.append(f"invalid value for token {key!r}: {value[:80]!r}")
            continue
        decls.append(f"--{key}: {value};")
    return decls, warns


def compile_icon_decls(dir_path: Path, dir_name: str) -> list[str]:
    """--icon-<name> variables for v1 vocabulary files that actually exist
    under <dir>/icons/ (a variable is emitted ONLY when its file exists —
    design section 4)."""
    decls = []
    icons = dir_path / "icons"
    if not icons.is_dir():
        return decls
    try:
        names = sorted(os.listdir(icons))
    except OSError:
        return decls
    found: dict[str, str] = {}
    for n in names:
        rel = f"icons/{n}"
        if not RES_RE.match(rel):
            continue
        p = _safe_child(dir_path, rel)
        if p is None or not p.is_file():
            continue
        base = os.path.splitext(n)[0]
        if base in ICON_BASENAMES and base not in found:
            found[base] = rel
    for base in ICON_BASENAMES:
        if base in found:
            url = f"/uplift/api/skins/{dir_name}/res/{found[base]}"
            decls.append(f"--icon-{base}: url({url});")
    return decls


# ---------------------------------------------------------------------------
# CLI codecs: compile (dir -> canonical crate) + decompile (dir if absent)
# ---------------------------------------------------------------------------

def _yaml_scalar(value) -> str:
    # json.dumps emits valid YAML double-quoted flow scalars for str/num/bool
    return json.dumps(value, ensure_ascii=False)


def _block_scalable_text(name: str, blob: bytes):
    """Decodable-as-text for a readable YAML block scalar, else None (b64).

    Only text-typed resources qualify; the payload must be UTF-8 without
    control characters, and no line may start or end with whitespace (a
    plain block scalar would eat that and break byte-exact round-trip)."""
    if os.path.splitext(name)[1].lower() not in (".svg", ".css", ".txt"):
        return None
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 32 and c != "\n" for c in text):
        return None
    lines = text.split("\n")
    if any(line != line.strip() for line in lines):
        return None
    return text


def compile_dir(dir_path: Path) -> str:
    """Directory -> canonical crate text: keys sorted in a fixed order,
    text as block scalar, binary as single-line base64. Deterministic:
    identical input dir -> byte-identical output (design section 2.2/8)."""
    dir_path = Path(dir_path)
    dir_name = dir_path.name
    if not DIR_RE.match(dir_name):
        raise ValueError(f"not a skin working dir: {dir_name!r}")
    meta = parse_crate((dir_path / "skin.yml").read_bytes())[0] or {}

    out: list[str] = [f"skin_version: {meta.get('skin_version', 1)}"]
    if meta.get("label"):
        out.append(f"label: {_yaml_scalar(meta['label'])}")
    classic = {k: v for k, v in (meta.get("classic") or {}).items()
               if k in ("theme", "enhanced", "colors")}
    if classic:
        out.append("classic:")
        for k in sorted(classic):
            out.append(f"  {k}: {_yaml_scalar(classic[k])}")
    tokens = {k: v for k, v in (meta.get("tokens") or {}).items()
              if k in TOKEN_KIND}
    if tokens:
        out.append("tokens:")
        for k in sorted(tokens):
            out.append(f"  {k}: {_yaml_scalar(tokens[k])}")

    for subdir, key in (("icons", "icons"), ("fonts", "fonts")):
        res_dir = dir_path / subdir
        res_names: list[str] = []
        if res_dir.is_dir():
            res_names = sorted(n for n in os.listdir(res_dir)
                               if _RES_NAME_RE.match(n)
                               and (res_dir / n).is_file()
                               and not (res_dir / n).is_symlink())
        if not res_names:
            continue
        out.append(f"{key}:")
        for n in res_names:
            blob = (res_dir / n).read_bytes()
            if len(blob) > MAX_RESOURCE_BYTES:
                log.warning("compile: skipping %s/%s (over 512 KB)", subdir, n)
                continue
            text = _block_scalable_text(n, blob)
            if text is not None:
                # design section 2.2: text resources stay readable — SVG
                # icons compile back to block scalars, | and |- carry the
                # exact trailing-newline state so round-trip stays byte-exact
                style = "|" if text.endswith("\n") else "|-"
                body = text[:-1] if text.endswith("\n") else text
                out.append(f"  {_yaml_scalar(n)}: {style}")
                for line in body.split("\n"):
                    out.append(("    " + line) if line else "")
            else:
                out.append(f"  {_yaml_scalar(n)}: "
                           f"{base64.b64encode(blob).decode('ascii')}")

    css = ""
    ov = dir_path / "overlay.css"
    if ov.is_file():
        css = ov.read_text(encoding="utf-8", errors="replace")
    else:
        css = meta.get("css") or ""
    css = css.rstrip("\n")
    if css.strip():
        out.append("css: |-")
        for line in css.split("\n"):
            out.append(("  " + line) if line else "")
    return "\n".join(out) + "\n"


def decompile_crate(yml_path: Path, root: Path | None = None) -> str:
    """Crate -> ``<name>-<mtime>/`` under root (same never-overwrite rule).
    Returns the directory name; raises ValueError on a crate that cannot
    load (never silently produces a broken working copy from the CLI)."""
    root = skins_root() if root is None else Path(root)
    yml_path = Path(yml_path)
    name = yml_path.stem
    if not NAME_RE.match(name):
        raise ValueError(f"invalid crate name: {name!r}")
    raw = yml_path.read_bytes()
    _dir, warns, err = extract_crate(root, name, raw, _crate_mtime_int(yml_path))
    if err:
        raise ValueError(err)
    for w in warns:
        log.warning("decompile: %s", w)
    return f"{name}-{_crate_mtime_int(yml_path)}"


# ---------------------------------------------------------------------------
# Route glue (router.py imports these)
# ---------------------------------------------------------------------------

def skin_state(sel: str, root: Path | None = None):
    """Resolve a picker selection at request time; returns (root, entry) or
    (root, None). Extraction happens here too so a freshly dropped crate is
    servable without a separate list call."""
    root = skins_root() if root is None else Path(root)
    entries = list_skins(root)
    return root, resolve_sel(entries, sel)
