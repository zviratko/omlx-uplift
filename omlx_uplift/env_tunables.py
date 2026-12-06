"""ENV-1/ENV-4: uplift-owned experimental environment tunables.

Vanilla omlx reads a large set of engine/scheduler/kernel knobs from
os.environ with no settings.json entry. Uplift documents every one of them
in :data:`CATALOG` and lets the DEV instance edit any knob that vanilla does
not own or alias — see :func:`editable_names`. Values persist uplift-side in
``<base>/uplift/env.json`` (next to metrics.sqlite3; ``<base>`` is the
per-instance data dir, so omlx-dev keeps its own file at
``~/.omlx-dev/uplift/env.json``). At interpreter startup ``autopatch`` seeds
them into ``os.environ`` before any omlx module reads them.

DEV-ONLY (ENV-4): seeding and editing apply to the omlx-dev keg only. The
vanilla ``omlx`` service runs the same code with the surface locked: the
routes refuse writes and the startup hook seeds nothing. Rationale — these
are unvalidated engine switches, and a wrong value must not be able to break
the server that answers real traffic. :func:`is_dev_runtime` is the single
gate, shared by the hook and the routes.

Precedence (the core rule):
  * A genuine launch-time environment variable (launchd plist, shell, CLI)
    ALWAYS wins. autopatch records such names in ``SHADOWED`` and never
    overwrites them.
  * Uplift-stored values fill only the gaps.
  * ``"enabled": false`` in the store disables seeding ENTIRELY (the
    ``omlx-uplift env disable-all`` switch). It is persisted, not runtime
    only, because a runtime-only switch would be silently undone by the
    next boot's seed.

This module must stay import-safe at interpreter startup: stdlib only,
no omlx imports. The autopatch hook sets SHADOWED via :func:`mark_shadowed`
and stores the directory hint via :func:`set_base_dir`.

Effect classes (verified against vanilla read-points 2026-09-19, re-checked
against HEAD 2026-09-20, types re-derived by AST over the omlx tree for
ENV-4):
  immediate -> read per call (os.environ at call time): live apply works.
  model     -> EngineConfig default_factory at engine construction: RESTART MODEL.
  server    -> module-import constants / startup config: RESTART SERVER.
NOT editable (flagged ``managed`` in CATALOG, and the reason, verified against
vanilla):
  OMLX_DECODE_BURST_BUDGET_SINGLE_S — vanilla burst_decode_env() writes the
      same var on EVERY burst-mode save (omlx/settings.py:185) AND at every
      CLI start (omlx/cli.py:259): last-writer-wins collision.
  OMLX_DECODE_BURST_MAX_STEPS — same writer as above; it holds this var too.
      ENV-4 fix: it was in ALLOWED while its partner was excluded.
  OMLX_CONTINUOUS_BATCHING — ENV-4 fix: this row contradicted itself, sitting
      in ALLOWED *and* flagged managed. ``managed`` is correct, and worse: its
      only read site is omlx/config.py:266 inside OMLXConfig.from_env(), and
      nothing in the omlx package ever constructs OMLXConfig — the value is
      inert. Flagged ``dead`` so the UI says so instead of offering a knob
      that cannot do anything.
  OMLX_MODEL — same dead read site (omlx/config.py:218), now flagged ``dead``.
  OMLX_MAX_NUM_SEQS — settings.py treats it as the env fallback for the
      already-exposed max_concurrent_requests; two fields would fight.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

#: ENV-4: the store file the user asked for. ``env_overrides.json`` was the
#: ENV-1 name; it is still READ when env.json is absent (adopt, never fork)
#: so a machine that already stored a value keeps it.
OVERRIDES_FILENAME = "env.json"
LEGACY_OVERRIDES_FILENAME = "env_overrides.json"

# name -> hand-verified extras for the tunables that predate ENV-4. `type`
# and the stock default now come from TYPES/CATALOG (single source), so only
# the readable label and the numeric range live here. Keys must ALWAYS be
# editable names: test_no_manual_spec_conflicts_with_catalog asserts it, which
# is the guard that would have caught OMLX_CONTINUOUS_BATCHING sitting in
# ALLOWED and flagged managed at the same time.
MANUAL: dict[str, dict] = {
    "OMLX_DECODE_BURST_BUDGET_S": {"label": "Burst decode budget (s)",
                                   "min": 0.001, "max": 10.0},
}



# ---------------------------------------------------------------------------
# DEV-only gate (ENV-4)
# ---------------------------------------------------------------------------

#: the same ladder routers/apiinfo.py /identity uses: '/omlx-dev/' appears in
#: sys.prefix/sys.executable exactly when the omlx-dev formula's keg serves.
_dev_cache: bool | None = None


def is_dev_runtime() -> bool:
    """True when THIS process is served by the omlx-dev keg.

    Stdlib-only and cheap: computed once per process and cached, because the
    answer cannot change under a running interpreter and the routes call it
    on every request. The ladder lives in paths.is_dev_prefix so /identity
    and this gate can never disagree; the lazy import keeps this module
    import-safe at interpreter startup (the autopatch hook runs from a .pth).
    """
    global _dev_cache
    if _dev_cache is None:
        try:
            import sys

            from . import paths

            _dev_cache = paths.is_dev_prefix(sys.prefix, sys.executable)
        except Exception:
            _dev_cache = False
    return _dev_cache


def set_dev_runtime(flag: bool | None) -> None:
    """Test seam (and a future override hook): None restores auto-detect."""
    global _dev_cache
    _dev_cache = flag


# ---------------------------------------------------------------------------
# Shadow state (set once by autopatch at interpreter startup)
# ---------------------------------------------------------------------------

#: names that were ALREADY present in os.environ at startup (genuine launch
#: env). Their uplift-stored values are inert until the launch env changes.
SHADOWED: set[str] = set()


def mark_shadowed(name: str) -> None:
    SHADOWED.add(name)


def shadowed() -> list[str]:
    return sorted(SHADOWED)


# ---------------------------------------------------------------------------
# On-disk store: plain JSON, atomic writes, stdlib only
# ---------------------------------------------------------------------------
#
# ENV-4 document shape (``env.json``)::
#
#     {"enabled": true, "vars": {"OMLX_DECODE_BURST_BUDGET_S": {"value": "0.5", "set_at": "..."}}}
#
# ``enabled`` is the master seeding switch the CLI writes
# (`omlx-uplift env disable-all`); it lives in the file, not in memory, so a
# disable survives the very restart that would otherwise re-seed everything.
# ``vars`` is namespaced so a variable can never collide with a document key.
# The ENV-1 file (``env_overrides.json``, a bare {VAR: {...}} map) is still
# READ when env.json does not exist, so an existing override is adopted rather
# than forked.

_BASE_DIR: Path | None = None

#: document keys: the master seeding switch, and the namespace holding the
#: overrides (namespaced so a variable can never collide with a document key)
DOC_ENABLED_KEY = "enabled"
DOC_VARS_KEY = "vars"


def set_base_dir(path) -> None:
    """Record the ~/.omlx/uplift dir discovered by autopatch (it cannot
    import omlx to resolve the base path itself)."""
    global _BASE_DIR
    if path is not None:
        _BASE_DIR = Path(path)


def overrides_path() -> Path:
    if _BASE_DIR is not None:
        return _BASE_DIR / OVERRIDES_FILENAME
    # PATHS-1: same family-A ladder as store.default_db_path, via the
    # shared helper (lazy import keeps this module stdlib-only at import
    # time — the autopatch hook needs that guarantee).
    from . import paths as _paths

    return _paths.server_base_dir() / "uplift" / OVERRIDES_FILENAME


def _legacy_path(path: Path) -> Path:
    return path.parent / LEGACY_OVERRIDES_FILENAME


def load_doc(path: Path | None = None) -> dict:
    """Read the whole store document. Missing/corrupt -> the default document.
    A legacy flat ENV-1 file is adopted into the {enabled, vars} shape."""
    p = path or overrides_path()
    default = {DOC_ENABLED_KEY: True, DOC_VARS_KEY: {}}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if not p.exists():
            try:  # ENV-1 adoption: the old file name, flat map
                raw = json.loads(_legacy_path(p).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return default
        else:
            return default
    if not isinstance(raw, dict):
        return default
    if DOC_VARS_KEY in raw and isinstance(raw[DOC_VARS_KEY], dict):
        return {DOC_ENABLED_KEY: bool(raw.get(DOC_ENABLED_KEY, True)),
                DOC_VARS_KEY: _vars_only(raw[DOC_VARS_KEY])}
    return {DOC_ENABLED_KEY: bool(raw.get(DOC_ENABLED_KEY, True)),
            DOC_VARS_KEY: _vars_only(raw)}


def _vars_only(mapping: dict) -> dict[str, dict]:
    out = {}
    for k, v in mapping.items():
        if k in ALLOWED and isinstance(v, dict) and isinstance(v.get("value"), str):
            out[k] = {"value": v["value"], "set_at": str(v.get("set_at", ""))}
    return out


def load_overrides(path: Path | None = None) -> dict[str, dict]:
    """The {VAR: {"value", "set_at"}} map, dropping a name that is no longer
    editable (renamed/revanilla'd knobs cannot be seeded back to life)."""
    return load_doc(path)[DOC_VARS_KEY]


def seeding_enabled(path: Path | None = None) -> bool:
    return load_doc(path)[DOC_ENABLED_KEY]


def save_overrides(data: dict[str, dict], path: Path | None = None,
                   enabled: bool | None = None) -> Path:
    """Persist atomically (tmp + rename in the same dir). Parent dirs created.
    `enabled=None` keeps the flag currently on disk — a value edit must never
    silently re-arm seeding after `env disable-all`."""
    p = path or overrides_path()
    doc_enabled = seeding_enabled(p) if enabled is None else bool(enabled)
    doc = {DOC_ENABLED_KEY: doc_enabled, DOC_VARS_KEY: _vars_only(data)}
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, sort_keys=True)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p


def set_seeding_enabled(flag: bool, path: Path | None = None) -> Path:
    """The CLI's disable-all / enable-all switch."""
    p = path or overrides_path()
    return save_overrides(load_overrides(p), p, enabled=bool(flag))


# ---------------------------------------------------------------------------
# Validation + coercion
# ---------------------------------------------------------------------------

#: the words the UI's On/Off control may produce, per truthy spelling
_TRUE_WORDS = {"1", "true", "yes", "on"}
_FALSE_WORDS = {"0", "false", "no", "off"}


def truthy_word(name: str) -> str:
    """"true" when vanilla compares the flag against the WORD true, else "1".
    Writing the wrong on-value is the silent kind of broken: OMLX_* =1 next to
    a `== "true"` read turns the feature off with no error anywhere."""
    spec = ALLOWED.get(name) or {}
    return spec.get("truthy") or TRUTHY_WORD.get(name, "1")


def coerce(name: str, value) -> str:
    """Validate one value against ALLOWED[name] and return its canonical
    env-string form. Raises ValueError on unknown name/type/range."""
    spec = ALLOWED.get(name)
    if spec is None:
        raise ValueError(f"unknown tunable: {name}")
    t = spec["type"]
    if isinstance(value, bool):
        s = "1" if value else "0"
    elif value is None:
        raise ValueError("value required")
    else:
        s = str(value).strip()
    if t == "bool":
        on, off = truthy_word(name), ("false" if truthy_word(name) == "true" else "0")
        if s.lower() in _TRUE_WORDS:
            return on
        if s.lower() in _FALSE_WORDS:
            return off
        if s == "":
            return ""  # store-side: means "no override" but keep shape stable
        raise ValueError(f"{name}: expected a boolean")
    if t == "int":
        try:
            n = int(s)
        except ValueError:
            raise ValueError(f"{name}: expected an integer") from None
    elif t == "float":
        try:
            n = float(s)
        except ValueError:
            raise ValueError(f"{name}: expected a number") from None
    else:
        return s
    if "min" in spec and n < spec["min"]:
        raise ValueError(f"{name}: minimum is {spec['min']}")
    if "max" in spec and n > spec["max"]:
        raise ValueError(f"{name}: maximum is {spec['max']}")
    return s


def seed_environ(path: Path | None = None) -> dict[str, str]:
    """Apply the precedence rule once at interpreter startup (autopatch).

    ENV-4: dev-only. On the vanilla `omlx` keg nothing is seeded and nothing
    is recorded as shadowed — the stored file simply does not participate, so
    the production server's environment stays exactly as it was launched.

    For every stored override on omlx-dev: if the name is already in
    os.environ it is genuine launch env -> record as SHADOWED and leave
    untouched; otherwise write it into os.environ. Returns the vars actually
    seeded.

    Pure stdlib; missing/corrupt file is silently skipped. Never raises.
    """
    seeded: dict[str, str] = {}
    dropped: list[str] = []
    if not is_dev_runtime():
        return seeded
    try:
        doc = load_doc(path)
    except Exception:  # belt and braces: startup hook must never crash omlx
        return seeded
    if not doc[DOC_ENABLED_KEY]:
        return seeded  # `omlx-uplift env disable-all` is in force
    for name, entry in doc[DOC_VARS_KEY].items():
        if name not in CATALOG:
            # ENV-5: upstream deleted this knob's read site and the sync run
            # removed the catalog row. A stored value from an older uplift
            # must not be seeded — it would sit in os.environ doing nothing.
            dropped.append(name)
            continue
        if name in os.environ:
            mark_shadowed(name)
            continue
        os.environ[name] = entry["value"]
        seeded[name] = entry["value"]
    if dropped:
        # one line per boot, never a raise: the startup hook must not crash
        # omlx over a stale store entry.
        logging.getLogger(__name__).info(
            "uplift env seeding skipped %d stored name(s) no longer in the "
            "catalog: %s", len(dropped), ", ".join(sorted(dropped)))
    return seeded


def mask(value: str) -> str:
    """First/last 2 chars only — env values can hold secrets."""
    if len(value) <= 4:
        return "•" * len(value)
    return value[:2] + "•" * (len(value) - 4) + value[-2:]


def snapshot() -> dict:
    """GET payload: current values (stored, or live env when shadowed),
    shadow list, and the allow-list spec for the UI. ENV-4 adds `dev` and
    `seeding_enabled` so the UI never has to guess whether it may edit."""
    doc = load_doc()
    stored = doc[DOC_VARS_KEY]
    dev = is_dev_runtime()
    values = {}
    for name in ALLOWED:
        if name in stored:
            values[name] = stored[name]["value"]
    shadow = [
        {"name": n, "value_masked": mask(os.environ.get(n, ""))}
        for n in sorted(SHADOWED)
    ]
    allowed = [
        {"name": n, **{k: spec[k] for k in ("label", "type", "default", "effect",
                                            "group", "desc", "truthy") if k in spec},
         **{k: spec[k] for k in ("min", "max") if k in spec}}
        for n, spec in ALLOWED.items()
    ] if dev else []
    return {"dev": dev, "seeding_enabled": doc[DOC_ENABLED_KEY],
            "values": values if dev else {}, "shadowed": shadow, "allowed": allowed}


def dev_store_path() -> Path:
    """ENV-4 CLI helper: the env.json belonging to the DEV instance, resolved
    from dev.json's base_path — NOT from this process's runtime.

    `omlx-uplift env` runs from the uplift CLI keg, so is_dev_runtime() is
    false there and overrides_path() would answer for the wrong instance.
    The CLI is the one place allowed to reach across and manage the dev file.
    Lazy import: this module must stay stdlib-only at interpreter startup.
    """
    from . import devsrc

    cfg = devsrc.load_config() or {}
    base = cfg.get("base_path") or "~/.omlx-dev"
    return Path(os.path.expanduser(base)) / "uplift" / OVERRIDES_FILENAME


# ---------------------------------------------------------------------------
# ENV-3: documentation catalog of env-only engine knobs (read-only surface)
# ---------------------------------------------------------------------------
# Every entry documents one omlx environment variable that has NO
# settings.json field (so neither dashboard exposes it). Fields:
#   desc   what the knob does, from the vanilla read site
#   effect immediate | model | server — same classes as ALLOWED, verified
#          against the read point (module constant -> server; engine or
#          object construction -> model; per-call read -> immediate).
#   group  engine | quantization | cluster | prefill | server | integrations
#          (scheduler/memory/attention/moe/mtp emptied when #4396 removed the
#          debug switches; the vocabulary stays for future rows)
#   default stock default when unset ("" = unset means off/auto-detect)
#   type   settable-only: mirrors ALLOWED
#   secret settable-only: mask the live value in UI/log surfaces
#   managed documented, NOT settable here: vanilla writes the same var at
#          runtime (last-writer-wins collision) or it aliases an
#          already-exposed setting.
#   dead   NOT settable: its only read site is omlx/config.py, and nothing
#          constructs OMLXConfig — the value can never have an effect. Kept
#          documented because the name still appears in upstream docs.
# Growing: one CATALOG entry per verified read site; keep the omlx source
# line in sync when upstream renames a knob.
# ENV-5 (2026-12-01): every row must have a read site in the upstream tree at
# the reviewed tip, or be flagged managed. scripts/env-catalog-drift.py is the
# standing gate (SYNC-1 S2e); rows whose knob upstream deleted are removed,
# not flagged.
CATALOG: dict[str, dict] = {
    # -- engine --------------------------------------------------------------
    "OMLX_DECODE_BURST_BUDGET_S": {"group": "engine", "effect": "model", "default": "0.03",
        "desc": "Wall-clock budget (s) per burst-decode pass when several requests are concurrent."},
    "OMLX_DECODE_BURST_BUDGET_SINGLE_S": {"group": "engine", "effect": "model", "default": "0.1",
        "desc": "Wall-clock budget (s) per burst-decode pass for a single active request.",
        "managed": True},
    "OMLX_DECODE_BURST_MAX_STEPS": {"group": "engine", "effect": "model", "default": "64",
        "desc": "Maximum decode steps per burst pass (safety cap, bounds the host-side output list).",
        "managed": True},
    "OMLX_CONTINUOUS_BATCHING": {"group": "engine", "effect": "server", "default": "false",
        "desc": "Documented only: its sole read site is OMLXConfig.from_env(), which no omlx "
               "code path ever constructs.", "managed": True, "dead": True},
    "OMLX_MAX_NUM_SEQS": {"group": "engine", "effect": "server", "default": "",
        "desc": "Engine max batch size override; env fallback of the exposed max_concurrent_requests.",
        "managed": True},
    # -- quantization ----------------------------------------------------------
    "MLX_ENABLE_TF32": {"group": "quantization", "effect": "immediate", "default": "1",
        "desc": "MLX global: relaxed (TF32) fp32 matmuls on NAX. 0 also disables kernels that assume that product."},
    # -- cluster / prefill -----------------------------------------------------
    # NOTE (ENV-4 fix): the adaptive-prefill knobs below live in vendored
    # mlx-lm / mlx_vlm code and are read as MLX_*, not OMLX_*.
    "MLX_JACCL_COORDINATOR": {"group": "cluster", "effect": "immediate", "default": "",
        "desc": "Coordinator endpoint for JaCL distributed workers (set by the cluster launcher)."},
    "MLX_JACCL_RING": {"group": "cluster", "effect": "immediate", "default": "",
        "desc": "1 selects the ring collectives route for JaCL workers."},
    "MLX_IBV_DEVICES": {"group": "cluster", "effect": "immediate", "default": "",
        "desc": "Comma list of InfiniBand devices for MLX cluster workers."},
    "MLX_RANK": {"group": "cluster", "effect": "immediate", "default": "-1",
        "desc": "This worker's rank inside the cluster (set by the launcher)."},
    "OMLX_COORDINATOR_ADDRESSES": {"group": "cluster", "effect": "immediate", "default": "",
        "desc": "Comma list of rank-zero addresses, one per rank, so each rank of a cabled "
                "mesh has its own route to rank zero (set by the cluster launcher)."},
    "OMLX_DISTRIBUTED_REQUEST_READ_TIMEOUT": {"group": "cluster", "effect": "model", "default": "300.0",
        "desc": "Seconds a distributed engine waits for a peer read before failing the step."},
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_STEP": {"group": "prefill", "effect": "immediate", "default": "1",
        "desc": "1 enables adaptive prefill step resizing for Minimax M3; other values disable."},
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_STEP_SIZE": {"group": "prefill", "effect": "immediate", "default": "4096",
        "desc": "Adaptive prefill step size (tokens) for Minimax M3."},
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_AFTER": {"group": "prefill", "effect": "immediate", "default": "0",
        "desc": "Token offset after which Minimax M3 starts resizing the prefill step."},
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_MIN_REMAINING": {"group": "prefill", "effect": "immediate", "default": "4096",
        "desc": "Keep at least this many remaining tokens per step in the Minimax M3 adaptive prefill."},
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_STEP": {"group": "prefill", "effect": "immediate", "default": "1",
        "desc": "1 enables adaptive prefill step resizing for GLM DSA (mlx-lm); other values disable."},
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_STEP_SIZE": {"group": "prefill", "effect": "immediate", "default": "8192",
        "desc": "Adaptive prefill step size (tokens) for GLM DSA."},
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_AFTER": {"group": "prefill", "effect": "immediate", "default": "0",
        "desc": "Token offset after which GLM DSA starts resizing the prefill step."},
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_MIN_REMAINING": {"group": "prefill", "effect": "immediate", "default": "0",
        "desc": "Keep at least this many remaining tokens per step in the GLM DSA adaptive prefill."},
    # -- server / integrations --------------------------------------------------
    "OMLX_MODEL": {"group": "engine", "effect": "server", "default": "",
        "desc": "Documented only: read solely by OMLXConfig.from_env(), which no omlx code path "
               "constructs; `omlx serve --model` is the live switch.", "managed": True, "dead": True},
    "OMLX_MAX_IMAGE_BYTES": {"group": "server", "effect": "server", "default": "",
        "desc": "Cap (bytes) per decoded image; CLI/config override.", "managed": True},
    "OMLX_SUPERVISED": {"group": "server", "effect": "immediate", "default": "",
        "desc": "Name of the supervisor that respawns omlx; set it to allow the RESTART SERVER self-kill path (launchd/menubar set this)."},
    "OMLX_SECRET_KEY": {"group": "server", "effect": "server", "default": "",
        "desc": "Key signing admin session cookies; unset = random per boot (sessions die on restart).", "secret": True},
    "OMLX_MCP_CONFIG": {"group": "server", "effect": "server", "default": "",
        "desc": "Path to the MCP config file; env wins over settings.json.", "managed": True},
    "OMLX_BASE_PATH": {"group": "server", "effect": "immediate", "default": "",
        "desc": "Root data directory (settings, models, cluster files).", "managed": True},
    "OMLX_STARTUP_NOTICE_PATH": {"group": "server", "effect": "immediate", "default": "",
        "desc": "File where the CLI writes the startup notice (e.g. bind-address change)."},
    "OMLX_DSH_HOME": {"group": "integrations", "effect": "immediate", "default": "",
        "desc": "Override the oh-my-pi dsh home directory."},
    "OMLX_DSH_API": {"group": "integrations", "effect": "immediate", "default": "openai-responses",
        "desc": "Protocol the dsh provider route speaks to oMLX."},
    "PI_CODING_AGENT_DIR": {"group": "integrations", "effect": "immediate", "default": "",
        "desc": "Override the pi coding-agent config directory."},
    "MODELSCOPE_DOMAIN": {"group": "integrations", "effect": "immediate", "default": "",
        "desc": "ModelScope endpoint domain; vanilla writes it on every ms_endpoint save.", "managed": True},
}


# ---------------------------------------------------------------------------
# ENV-4: editable set = everything documented, minus what vanilla owns
# ---------------------------------------------------------------------------
def _is_secretish(name: str) -> bool:
    """Credential-shaped name (the classic masking heuristic)."""
    return name.endswith(("_KEY", "_TOKEN", "_SECRET")) or "PASSWORD" in name


def is_secret(name: str) -> bool:
    """Never editable, and masked in every UI/API surface: a credential-
    shaped name, or one CATALOG marks `secret` explicitly (the cluster SSH
    host key does not end in _KEY but is a key)."""
    return bool(CATALOG.get(name, {}).get("secret")) or _is_secretish(name)


def editable_names() -> list[str]:
    """The ENV-4 editable set: documented, and NOT owned/aliased/dead/secret.

    `managed` is vanilla's own last-writer-wins or settings-alias exclusion;
    `dead` is a knob whose read site no live code path reaches; secrets stay
    out of a form that round-trips values through JSON.
    """
    return [n for n, s in CATALOG.items()
            if not s.get("managed") and not s.get("dead") and not is_secret(n)]


def not_editable_reason(name: str) -> str | None:
    """Why a documented name cannot be set here, or None when it can.

    ONE definition on purpose: the PUT route raises it as HTTP detail and
    `omlx-uplift env set` prints it, and the two must never disagree about
    what a name means.
    """
    if name in ALLOWED:
        return None
    spec = CATALOG.get(name)
    if spec is None:
        return None  # undocumented: callers report 'unknown tunable'
    if spec.get("dead"):
        return "no live oMLX code path reads this variable"
    if spec.get("managed"):
        return "vanilla oMLX owns this variable at runtime"
    if is_secret(name):
        return "a credential; Uplift never edits it"
    return "not editable from Uplift"


def _spec(name: str) -> dict:
    """One tunable spec, assembled from CATALOG + TYPES (+ MANUAL extras).
    MANUAL now carries only the hand-verified label/range of the surviving
    pre-ENV-4 tunable OMLX_DECODE_BURST_BUDGET_S."""
    cat = CATALOG[name]
    manual = MANUAL.get(name, {})
    t = manual.get("type") or TYPES.get(name, "str")
    spec = {
        "label": manual.get("label") or name.replace("OMLX_", "").replace("MLX_", "")
                                       .replace("_", " ").title(),
        "type": t,
        "default": cat.get("default", ""),
        "effect": cat.get("effect", "server"),
        "group": cat.get("group", "engine"),
        "desc": cat.get("desc", ""),
    }
    for k in ("min", "max"):
        if k in manual:
            spec[k] = manual[k]
    if name in TRUTHY_WORD:
        spec["truthy"] = TRUTHY_WORD[name]
    return spec



#: How vanilla interprets each documented string AT ITS READ SITE:
#: bool (flag comparison / membership test), int / float (numeric cast),
#: str (used raw). Derived by AST over the omlx tree, then cross-checked
#: against every stock default in CATALOG: all int/float defaults parse as
#: their type and all flag defaults are 0/1/true/false words. Manual fix
#: kept from that pass: OMLX_DISTRIBUTED_REQUEST_READ_TIMEOUT (float(raw)
#: two lines after the read). Re-derive when upstream recasts a knob;
#: tests/test_env_catalog.py pins TYPES against CATALOG.
TYPES: dict[str, str] = {
    # -- bool
    "OMLX_CONTINUOUS_BATCHING": "bool",
    "OMLX_MAX_NUM_SEQS": "bool",
    "MLX_JACCL_RING": "bool",
    "MLX_IBV_DEVICES": "bool",
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_STEP": "bool",
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_STEP": "bool",
    "OMLX_MAX_IMAGE_BYTES": "bool",
    "OMLX_SECRET_KEY": "bool",
    "OMLX_MCP_CONFIG": "bool",
    "OMLX_BASE_PATH": "bool",
    # -- int
    "OMLX_DECODE_BURST_MAX_STEPS": "int",
    "MLX_RANK": "int",
    "OMLX_COORDINATOR_ADDRESSES": "str",
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_STEP_SIZE": "int",
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_AFTER": "int",
    "MLX_MINIMAX_M3_ADAPTIVE_PREFILL_MIN_REMAINING": "int",
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_STEP_SIZE": "int",
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_AFTER": "int",
    "MLX_LM_GLM_DSA_ADAPTIVE_PREFILL_MIN_REMAINING": "int",
    # -- float
    # vanilla casts float(); listed here so TYPES covers CATALOG exactly
    "OMLX_DECODE_BURST_BUDGET_S": "float",
    "OMLX_DECODE_BURST_BUDGET_SINGLE_S": "float",
    "OMLX_DISTRIBUTED_REQUEST_READ_TIMEOUT": "float",
    # -- str
    "MLX_ENABLE_TF32": "str",
    "MLX_JACCL_COORDINATOR": "str",
    "OMLX_MODEL": "str",
    "OMLX_SUPERVISED": "str",
    "OMLX_STARTUP_NOTICE_PATH": "str",
    "OMLX_DSH_HOME": "str",
    "OMLX_DSH_API": "str",
    "PI_CODING_AGENT_DIR": "str",
    "MODELSCOPE_DOMAIN": "str",
}

#: flag vars whose ON value vanilla spells the word "true" (it compares
#: == "true" or tests a membership set containing it). The UI must offer
#: true/false for these: writing 1 would read as OFF.
TRUTHY_WORD: dict[str, str] = {
    "OMLX_CONTINUOUS_BATCHING": "true",
}


#: The ONLY env vars the API accepts. Unknown keys are rejected with 400:
#: this stays an allow-list, never a free-form env editor.
ALLOWED: dict[str, dict] = {n: _spec(n) for n in editable_names()}



def catalog() -> list[dict]:
    """ENV-3/ENV-4 GET payload: one row per documented var. present/live
    reflect the RUNNING process env (a launch-time or applied-live value);
    stored is the uplift override awaiting a restart; settable drives the
    inline control — and it is only ever true on omlx-dev, because that is
    the sole runtime the store seeds (ENV-4)."""
    stored = load_overrides()
    dev = is_dev_runtime()
    rows = []
    for name, spec in CATALOG.items():
        present = name in os.environ
        live = os.environ.get(name) if present else None
        if live is not None and is_secret(name):
            live = mask(live)
        row = {"name": name, "present": present, "live": live,
               "stored": stored.get(name, {}).get("value") if dev else None,
               "settable": bool(dev and name in ALLOWED),
               "effect": spec.get("effect", "server"),
               "group": spec.get("group", "engine"),
               "default": spec.get("default", "")}
        if spec.get("desc"):
            row["desc"] = spec["desc"]
        if spec.get("managed"):
            row["managed"] = True
        if spec.get("dead"):
            row["dead"] = True
        if is_secret(name):
            row["secret"] = True
        rows.append(row)
    return rows
