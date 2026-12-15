"""Uplift metrics store — SQLite in ~/.omlx/uplift/ (owned by Uplift).

Vanilla omlx writes its OWN ~/.omlx/usage.sqlite3 (hourly rollups, see
omlx/usage_history.py); we never write that file — the viewer opens it
READ-ONLY (mode=ro) and merges it as the coarse history layer.

Our file adds sub-hour samples and per-request rows:
  samples(ts, key, value, instance)   interval metrics (tokens/s, cache
                               hit %, loaded models, active requests,
                               totals) tagged with the server that wrote
                               them (see server_instance_id). Reads under
                               the HIST-1 policy hide only LIVE co-tenant
                               writers — history from dead PIDs and old
                               kegs stays visible (see _hidden_tags)
  requests(id PK, model, state, prompt_tokens, completion_tokens, tps,
           error, ts_start, ts_end)   per-request lifecycle rows
Retention (RL-0, split + configurable): raw 5 s samples are kept for
RAW_KEEP_S only (2 h); the 1-minute rollup `samples_1m` carries every
longer window and is purged after RETENTION_METRICS_DAYS (default 7),
finished request-log rows after
RETENTION_LOG_DAYS (default 2). Resolution per value: env override
(OMLX_UPLIFT_RETENTION_METRICS_DAYS / OMLX_UPLIFT_RETENTION_LOG_DAYS) >
meta-table keys (retention_metrics_days / retention_log_days, set via
GET/POST /uplift/api/retention) > defaults. Values clamp to 1..365; a
0/negative/invalid keeps the previous value. ACTIVE-state request rows
are never purged by age.

Write hygiene (NVMe wear): WAL + synchronous=NORMAL (fsync once per WAL
checkpoint, not per COMMIT; a power loss loses at most the last WAL ticks
of telemetry — acceptable for dashboard metrics), journal_size_limit caps
the WAL between checkpoints, one COMMIT per collector tick via
write_tick(), and a wal_checkpoint(TRUNCATE) inside the daily purge pass.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path

from . import paths as _paths
from .store_schema import (  # noqa: F401
    RAW_KEEP_S,
    RAW_PURGE_EVERY_S,
    RETENTION_LOG_DAYS,
    RETENTION_METRICS_DAYS,
    _NEW_COLUMNS,
    _RET_CLAMP,
    _SCHEMA_VERSION,
    _StoreWritesMixin,
    _clamp_days,
)
from .store_reads import (  # noqa: F401
    VISIBLE_INSTANCES,
    _CJK_RE,
    _KEYS_TTL_S,
    _StoreReadsMixin,
    _VISIBLE_TTL_S,
    _and,
    _excerpt,
    _where_clause,
    fts_query,
)

__all__ = [
    "RAW_KEEP_S",
    "RAW_PURGE_EVERY_S",
    "RETENTION_LOG_DAYS",
    "RETENTION_METRICS_DAYS",
    "VISIBLE_INSTANCES",
    "_CJK_RE",
    "_KEYS_TTL_S",
    "_NEW_COLUMNS",
    "_RET_CLAMP",
    "_SCHEMA_VERSION",
    "_VISIBLE_TTL_S",
    "_and",
    "_clamp_days",
    "_distinct_tags",
    "_excerpt",
    "_keg_hash",
    "_pid_alive",
    "_split_instance",
    "_where_clause",
    "MetricsStore",
    "default_db_path",
    "fts_query",
    "get_store",
    "log",
    "open_usage_ro",
    "server_instance_id",
]

def default_db_path() -> Path:
    # PATHS-1: ladder lives in paths.server_base_dir (family A:
    # server_state -> OMLX_BASE_PATH -> ~/.omlx). Wrapper kept: tests
    # and callers monkeypatch/import this name.
    return _paths.metrics_db_path()


_inst_cache: str | None = None


def server_instance_id() -> str:
    """Identity of the process writing/reading samples: its omlx package
    location (keg) + PID — unique per process, which is the one key that
    survives every co-tenant scenario (same keg, same port, one shared DB).

    WHY: every omlx instance shares ONE metrics DB, but ServerMetrics is
    per-process and resets at startup. Twice we caught two live servers
    (a service restart that left the old process lingering / a duplicate
    dev launch) interleaving samples into one series every tick: tok/s
    sawtoothed between real values and 0, rate.* pinned at 0 (each
    writer's delta lands on the other's totals). The collector and the
    API live in the SAME process, so writes are tagged with this id and
    reads keep only this process's rows plus untagged legacy rows — each
    dashboard shows exactly its own server's numbers. After a restart
    the fine layer starts fresh by design (session metrics reset on a
    restart anyway); long windows still backfill from the hourly layer.

    TAG-SHORT (user 2026-11-02): the keg half is an 8-hex-digit hash of
    the omlx package path, not the path itself. The tag is stored in the
    row AND in three indexes; the ~100-byte path made it ~400 of ~610
    bytes per sample (5.3 GB store in 11 days). Only the PID half carries
    meaning for reads (_split_instance / _pid_alive); the hash keeps
    different kegs apart. Old long-path rows stay readable as history
    and age out with retention.
    """
    global _inst_cache
    if _inst_cache is None:
        keg = ""
        try:
            import omlx

            keg = str(Path(omlx.__file__).resolve().parent)
        except Exception:
            keg = os.environ.get("OMLX_INSTANCE_ROOT", "") or "unknown"
        _inst_cache = f"{_keg_hash(keg)}\x1f{os.getpid()}"
    return _inst_cache


def _keg_hash(keg: str) -> str:
    """Short stable id for a keg path (TAG-SHORT): first 8 hex digits of
    its SHA-1. Collisions only matter between two LIVE writers that also
    share a PID, which cannot happen on one machine."""
    import hashlib

    return hashlib.sha1(keg.encode("utf-8", "replace")).hexdigest()[:8]


def _split_instance(tag: str) -> tuple[str, int | None]:
    """Split an instance tag into (keg, pid). Malformed/legacy tags degrade
    to (tag, None) — an unparseable tag can never be proven dead, so the
    visibility policy treats it like a live writer's row and keeps hiding
    it: exactly the pre-HIST-1 behavior for that row, and no crash path."""
    keg, _, pid_s = tag.rpartition("\x1f")
    if not keg:
        return tag, None
    try:
        return keg, int(pid_s)
    except ValueError:
        return keg, None


def _pid_alive(pid: int) -> bool:
    """True when PID exists. EPERM counts as alive (a foreign-uid process
    is real and its rows are still live data). PID-reuse collision (a dead
    session's PID reused by an unrelated process) misclassifies that old
    tag as live and keeps it hidden — conservative, bounded to one session,
    and still strictly better than the pre-HIST-1 exact-tag filter."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        # EINVAL: not a valid PID number on this system (e.g. beyond
        # kern.maxproc) — such a writer cannot exist. Any other errno is
        # conservative (treat as alive, keep the row hidden).
        import errno as _errno
        return exc.errno != _errno.EINVAL
    return True



def _distinct_tags(conn) -> list[str]:
    """All distinct non-NULL sample instance tags (one index-backed scan)."""
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT instance FROM samples WHERE instance IS NOT NULL")]


def open_usage_ro(path: Path | None = None) -> sqlite3.Connection:
    """Open vanilla's usage.sqlite3 strictly READ-ONLY."""
    p = path or (default_db_path().parent.parent / "usage.sqlite3")
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


log = logging.getLogger("omlx_uplift.store")


class MetricsStore(_StoreWritesMixin, _StoreReadsMixin):
    def __init__(self, path: Path | None = None, read_only: bool = False):
        self.path = Path(path) if path else default_db_path()
        # RLock (not Lock): the read path holds _rlock while
        # _instance_sql may cold-start the tag probe re-entering it, and
        # write helpers occasionally re-enter through meta getters.
        self._lock = threading.RLock()
        self._has_fts = False   # _init_schema flips it when FTS5 is usable
        # HIST-1: cache this process's instance tag. server_instance_id()
        # itself is already memoised module-wide, but keeping the value on
        # the store means a test that patches it gets a stable identity for
        # the store's lifetime, and the read path does one attribute load
        # per query instead of a function call.
        self._own_instance = server_instance_id()
        # (tag_list_snapshot, monotonic_deadline, hidden_tags) for the
        # visible-instances policy — see _hidden_tags().
        self._alien_cache: tuple[frozenset[str], float, tuple[str, ...]] | None = None
        # PERF-1: shared TTL cache for key discovery (keys_with_prefix) —
        # (prefix, window) -> (monotonic_deadline, keys). One walk per TTL
        # serves every tab.
        self._keys_lock = threading.Lock()
        self._keys_cache: dict[tuple[str, int], tuple[float, list[str]]] = {}
        self._rlocal = threading.local()
        self._rconns_lock = threading.Lock()
        self._rconns: list[sqlite3.Connection] = []
        self._1m_ready = False
        if read_only:
            if not self.path.exists():
                raise FileNotFoundError(self.path)
            self._conn = sqlite3.connect(
                f"file:{self.path}?mode=ro", uri=True, check_same_thread=False
            )
            self._rlock = self._lock
            self._alien_refreshing = False
            # read-only viewer: FTS and 1m rollups are usable iff already built
            try:
                self._has_fts = bool(self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='request_fts'"
                ).fetchone())
                r1m = self._conn.execute(
                    "SELECT value FROM meta WHERE key='samples_1m_backfilled'"
                ).fetchone()
                self._1m_ready = bool(r1m and r1m[0] == "1")
            except sqlite3.Error:
                pass
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                str(self.path), check_same_thread=False
            )
            # Write hygiene (RL-0): WAL with synchronous=NORMAL fsyncs once
            # per WAL checkpoint instead of per COMMIT; worst case after a
            # power loss is losing the last few telemetry ticks. The WAL is
            # capped at 4 MB between checkpoints and truncated once per day
            # inside purge(). busy_timeout guards the rare writer clash
            # (viewer opens read-only; WAL readers never block).
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA journal_size_limit=4194304")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._init_schema()
            # SPLIT-READ + THREAD-LOCAL (user 2026-10-21): WAL gives each
            # read-only connection lock-free snapshot isolation (readers
            # never block the writer or each other, and never see an
            # uncommitted tick because write_tick commits atomically). The
            # old single _rconn + _rlock serialized parallel worker threads
            # one-by-one; _get_rconn() gives each thread its own ro handle
            # via threading.local(), so reads need no Python lock at all.
            self._rlock = threading.RLock()
            self._alien_refreshing = False

    def _get_rconn(self) -> sqlite3.Connection:
        if str(self.path) == ":memory:":
            return self._conn
        conn = getattr(self._rlocal, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                f"file:{self.path}?mode=ro", uri=True,
                check_same_thread=False, timeout=2.0,
            )
            self._rlocal.conn = conn
            with self._rconns_lock:
                self._rconns.append(conn)
        return conn

    @property
    def _rconn(self) -> sqlite3.Connection:
        return self._get_rconn()

    def _instance_id(self) -> str:
        return server_instance_id()

    def _probe_distinct_tags(self, conn) -> list[str]:
        return _distinct_tags(conn)

    def _split_tag(self, tag: str) -> tuple[str, int | None]:
        return _split_instance(tag)

    def _is_pid_alive(self, pid: int) -> bool:
        return _pid_alive(pid)

    def close(self):
        with self._rconns_lock:
            conns = list(self._rconns)
            self._rconns.clear()
        for c in conns:
            if c is not self._conn:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
        self._rlocal = threading.local()
        with self._lock:
            self._conn.close()


_store: MetricsStore | None = None
_store_lock = threading.Lock()


def get_store() -> MetricsStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = MetricsStore()
        return _store
