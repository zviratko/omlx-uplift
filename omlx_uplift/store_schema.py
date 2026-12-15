"""SQLite schema, retention policy, and write/purge paths for MetricsStore."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time

log = logging.getLogger("omlx_uplift.store")

# RET-7 (user 2026-11-02): 30 -> 7 days. The fine 5 s layer grew to 5.3 GB
# in 11 days on the dev box; long windows keep their hourly backfill from
# vanilla's usage.sqlite3, so 7 d of fine samples is enough.
RETENTION_METRICS_DAYS = 7
RETENTION_LOG_DAYS = 2
# Raw 5 s samples live this long. Every window above 1 h reads the
# 1-minute rollup (routers/derive.bucket_for), so older raw rows only cost
# disk and index weight: 7 days of raw rows plus three indexes grew to
# 1.6 GB, the rollup holding the same 7 days is ~60 MB. Two hours covers
# the 1 h window plus the client's incremental tail fetches.
RAW_KEEP_S = 2 * 3600
# Raw purge cadence (collector tick). Small: ~10 min of rows per pass.
RAW_PURGE_EVERY_S = 600
_RET_CLAMP = (1, 365)
_SCHEMA_VERSION = 3
# v1 -> v2 (RL-1): payload columns on `requests`. Migration is idempotent:
# ALTER TABLE ADD COLUMN runs once per column, guarded by PRAGMA table_info.
# v2 -> v3: samples.instance (co-tenant collector tagging, see
# server_instance_id) — migrated in _init_schema next to this block.
_NEW_COLUMNS = {
    "prompt": "TEXT", "prompt_trunc": "INTEGER",
    "output": "TEXT", "output_trunc": "INTEGER",
    "params": "TEXT", "finish": "TEXT",
    # ISSUE-3: token-id prompt sample (JSON array of ids, head+tail) so the
    # inspector can decode what was actually sent for tokenized prompts.
    "prompt_ids": "TEXT", "prompt_ids_trunc": "INTEGER",
    # U17: queue->first-token latency (ms), derived once per request from
    # the scheduler's monotonic arrival_time / generation_started_at.
    "first_token_ms": "REAL",
}


def _clamp_days(raw, default: int) -> int:
    """Clamp a retention value to _RET_CLAMP; invalid/0/negative keeps default."""
    try:
        v = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return default
    if v < _RET_CLAMP[0]:
        return default if v <= 0 else _RET_CLAMP[0]
    return min(v, _RET_CLAMP[1])


class _StoreWritesMixin:
    def _init_schema(self):
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS samples (
                    ts REAL NOT NULL, key TEXT NOT NULL, value REAL NOT NULL);
                -- SQUEEZE-LATEST-2: the samples index is built AFTER the
                -- instance ALTER below (fresh DBs start v1-shape!).
                CREATE TABLE IF NOT EXISTS requests (
                    id TEXT PRIMARY KEY, model TEXT, state TEXT,
                    prompt_tokens INTEGER, completion_tokens INTEGER,
                    tps REAL, error TEXT, ts_start REAL, ts_end REAL);
                CREATE INDEX IF NOT EXISTS ix_requests_ts_start
                    ON requests(ts_start);
                """
            )
            # Idempotent v1 -> v2 migration (RL-1 payload columns): ALTER
            # TABLE has no IF NOT EXISTS, so check table_info first. A fresh
            # DB already created the columns above? No — the CREATE above is
            # v1 shape for max compat; new columns always arrive here.
            have = {r[1] for r in self._conn.execute(
                "PRAGMA table_info(requests)")}
            for col, typ in _NEW_COLUMNS.items():
                if col not in have:
                    self._conn.execute(
                        f"ALTER TABLE requests ADD COLUMN {col} {typ}")
            # v2 -> v3 (co-tenant sample tagging): same idempotent ALTER
            # pattern as _NEW_COLUMNS. Legacy rows keep instance NULL and
            # stay readable by every server (see server_instance_id).
            if "instance" not in {r[1] for r in self._conn.execute(
                    "PRAGMA table_info(samples)")}:
                self._conn.execute(
                    "ALTER TABLE samples ADD COLUMN instance TEXT")
            # SQUEEZE-LATEST-2: /metrics/latest asks for the NEWEST visible
            # row per key. With only (key, ts), every instance filter is a
            # per-row table lookup, so a miss (own writer gone after a
            # restart — the normal state for non-hot keys) walks the whole
            # key range: measured 311 ms on a 326 K-row key, ~1.2 s per
            # 4-key request. A covering (key, instance, ts) index lets both
            # query shapes walk-and-stop. Migrate once: create the new
            # index, then DROP the old one (SQLite keeps preferring the old
            # index while it exists — verified on the live DB).
            # Column ORDER matters twice over: (key, ts) prefix drives the
            # window scans and ORDER BY ts of series(); a third `instance`
            # column lets latest()'s own/visible filters read from the
            # index instead of per-row table lookups. An intermediate
            # release built (key, instance, ts) — that cannot order by ts
            # and forced a temp B-tree over the whole key range (verified
            # via EXPLAIN QUERY PLAN); rebuilding here once fixes those DBs.
            order = [r[0] for r in self._conn.execute(
                "SELECT name FROM pragma_index_info('ix_samples_latest') "
                "ORDER BY seqno")]
            if order != ["key", "ts", "instance"]:
                self._conn.execute("DROP INDEX IF EXISTS ix_samples_latest")
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_samples_latest "
                    "ON samples(key, ts, instance)")
            self._conn.execute("DROP INDEX IF EXISTS ix_samples_key_ts")
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(_SCHEMA_VERSION),),
            )
            # The raw table now holds RAW_KEEP_S of rows only, so the
            # DISTINCT-instance probe scans a few 10k rows; the old
            # ix_samples_instance index cost ~10 % of the file for nothing.
            self._conn.execute("DROP INDEX IF EXISTS ix_samples_instance")
            # PERF-1 (user 2026-10-21): key discovery over a time window
            # (keys_with_prefix: 'hot.<model>' / 'uplift.*' names the client
            # cannot know) must never walk the whole table: covering index
            # (ts, key, instance) lets the window-scoped DISTINCT answer
            # from the index alone. Built AFTER the instance ALTER (a
            # fresh DB starts v1-shape, same rule as ix_samples_latest).
            # Creation on a live 15 M-row table is a one-time ~20-40 s
            # boot cost; every later open is IF-EXISTS instant.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_samples_ts_key "
                "ON samples(ts, key, instance)")
            # ROLLUP-1 (user 2026-10-21): 1-minute rollup table so long
            # windows (24h, 7d, 30d) scan 12x fewer rows than raw 5 s
            # samples. Maintained in-transaction via an AFTER INSERT
            # trigger on `samples` (zero extra Python round-trips or
            # commits; raw INSERTs in tests stay in sync too). instance
            # stores '' for NULL so ON CONFLICT(key, ts, instance) always
            # matches (SQLite treats NULL != NULL in UNIQUE indexes).
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS samples_1m (
                    ts REAL NOT NULL,
                    key TEXT NOT NULL,
                    value REAL NOT NULL,
                    n INTEGER NOT NULL DEFAULT 1,
                    instance TEXT NOT NULL DEFAULT ''
                );
                CREATE UNIQUE INDEX IF NOT EXISTS ix_samples_1m_pk
                    ON samples_1m(key, ts, instance);
                CREATE TRIGGER IF NOT EXISTS tr_samples_1m
                AFTER INSERT ON samples
                BEGIN
                    INSERT INTO samples_1m(ts, key, value, n, instance)
                    VALUES (CAST(NEW.ts / 60 AS INTEGER) * 60, NEW.key,
                            NEW.value, 1, COALESCE(NEW.instance, ''))
                    ON CONFLICT(key, ts, instance) DO UPDATE SET
                        value = (samples_1m.value * samples_1m.n + excluded.value)
                                / (samples_1m.n + 1),
                        n = samples_1m.n + 1;
                END;
                """
            )
            done_1m = self._conn.execute(
                "SELECT value FROM meta WHERE key='samples_1m_backfilled'"
            ).fetchone()
            if done_1m and done_1m[0] == "1":
                self._1m_ready = True
            else:
                bounds = self._conn.execute(
                    "SELECT MIN(ts), MAX(ts) FROM samples"
                ).fetchone()
                lo, hi = (bounds[0], bounds[1]) if bounds else (None, None)
                if lo is None or hi is None:
                    self._conn.execute(
                        "INSERT INTO meta(key, value) VALUES"
                        "('samples_1m_backfilled','1') "
                        "ON CONFLICT(key) DO UPDATE SET value='1'"
                    )
                    self._1m_ready = True
                elif hi - lo <= 7200:
                    self._backfill_1m_range(float(lo), float(hi) + 60.0)
                    self._conn.execute(
                        "INSERT INTO meta(key, value) VALUES"
                        "('samples_1m_backfilled','1') "
                        "ON CONFLICT(key) DO UPDATE SET value='1'"
                    )
                    self._1m_ready = True
                else:
                    self._1m_ready = False
                    threading.Thread(
                        target=self._backfill_1m_bg,
                        args=(float(lo), float(hi)),
                        daemon=True,
                        name="uplift-1m-backfill",
                    ).start()
            # ZOMBIE-1 boot repair (see request_log stale-drop): rows the
            # OLD tracker code abandoned mid-flight were persisted without
            # a terminal update — a 42-h 'queued' row survived in the live
            # store and the feed painted it as an active request after
            # every restart. One-time per boot, bounded and honest: no
            # process on this machine can have a request untouched in the
            # table for 15 minutes and still be alive (the collector
            # re-upserts every changed row each tick, and a live
            # never-progressing queued row was ALREADY age-exempt by
            # design — the live feed reads the tracker, not this table).
            # Terminal labels keep search/stats honest.
            try:
                self._conn.execute(
                    "UPDATE requests SET state='error', "
                    "error=COALESCE(error,'interrupted (engine gone)'), "
                    "ts_end=COALESCE(ts_end, ts_start) "
                    "WHERE state IN ('queued','prefilling','generating',"
                    "                'cancelling') "
                    "AND COALESCE(ts_end, ts_start) < ?",
                    (time.time() - 900,))
            except sqlite3.Error as exc:   # repair must never block boot
                log.warning("uplift store: zombie repair failed: %s", exc)
            # RL-3: FTS5 index over prompt+output, best-effort — Homebrew
            # python sqlite usually ships it, but on failure everything
            # falls back to LIKE (advertised per-response as mode).
            # Plain (non-external-content) table: upsert re-syncs by
            # id inside the same transaction; purge deletes both sides.
            self._has_fts = False
            try:
                self._conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS request_fts "
                    "USING fts5(id UNINDEXED, prompt, output)")
                self._has_fts = True
            except sqlite3.OperationalError:
                pass
            # SEARCH-1: rows written before this index existed are invisible
            # to MATCH (the search JOINs through request_fts). One-time
            # backfill (meta key keeps later restarts free of the full scan)
            # plus a cheap every-boot repair: any indexed pair whose stored
            # text is empty while the data row has text was written by an
            # early _fts_sync that trusted the sparse upsert params (the
            # data path COALESCEs, the index must mirror the MERGED row).
            if self._has_fts:
                try:
                    # raw SQL: _init_schema already holds self._lock and
                    # threading.Lock is not reentrant (get_meta would dead-
                    # lock the whole process at boot)
                    done = self._conn.execute(
                        "SELECT value FROM meta WHERE key='fts_backfilled'"
                    ).fetchone()
                    if not done or done[0] != "1":
                        self._conn.execute(
                            """INSERT INTO request_fts(id, prompt, output)
                               SELECT r.id, COALESCE(r.prompt,''),
                                      COALESCE(r.output,'')
                                 FROM requests r
                                WHERE (r.prompt IS NOT NULL
                                        OR r.output IS NOT NULL)
                                  AND NOT EXISTS
                                      (SELECT 1 FROM request_fts f
                                        WHERE f.id = r.id)""")
                        self._conn.execute(
                            "INSERT INTO meta(key, value) VALUES"
                            "('fts_backfilled','1') "
                            "ON CONFLICT(key) DO UPDATE SET value='1'")
                    # field-wise repair: an index column blanked by an
                    # early writer while the data row has text there
                    for col in ("prompt", "output"):
                        self._conn.execute(
                            f"""UPDATE request_fts SET {col} = (
                                    SELECT COALESCE(r.{col}, '')
                                      FROM requests r
                                     WHERE r.id = request_fts.id)
                                 WHERE {col} = ''
                                   AND EXISTS (
                                       SELECT 1 FROM requests r
                                        WHERE r.id = request_fts.id
                                          AND COALESCE(r.{col}, '') <> '')"""
                        )
                except sqlite3.Error:
                    self._has_fts = False

    # -- retention policy (RL-0) -------------------------------------------

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT value FROM meta WHERE key=?", (key,))
            r = cur.fetchone()
            return r[0] if r else None

    def set_meta(self, key: str, value: str):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def retention(self) -> dict:
        """Resolve {metrics_days, log_days, source} per the RL-0 order:
        env > meta > default. 'source' reports which layer won for the
        metrics value (env|meta|default); each value resolves separately."""
        out = {}
        src = "default"
        for kind, env_key, meta_key, default in (
            ("metrics_days", "OMLX_UPLIFT_RETENTION_METRICS_DAYS",
             "retention_metrics_days", RETENTION_METRICS_DAYS),
            ("log_days", "OMLX_UPLIFT_RETENTION_LOG_DAYS",
             "retention_log_days", RETENTION_LOG_DAYS),
        ):
            env_raw = os.environ.get(env_key)
            if env_raw is not None and str(env_raw).strip():
                out[kind] = _clamp_days(env_raw, default)
                if kind == "metrics_days":
                    src = "env"
                continue
            meta_raw = self.get_meta(meta_key)
            if meta_raw is not None:
                out[kind] = _clamp_days(meta_raw, default)
                if kind == "metrics_days" and src == "default":
                    src = "meta"
                continue
            out[kind] = default
        out["source"] = src
        return out

    def set_retention(self, metrics_days=None, log_days=None) -> dict:
        """Persist into meta (takes effect next purge pass). Invalid or
        <=0 keeps the previous resolved value (documented clamping rule)."""
        cur = self.retention()
        if metrics_days is not None:
            prev = cur["metrics_days"]
            self.set_meta("retention_metrics_days",
                          str(_clamp_days(metrics_days, prev)))
        if log_days is not None:
            prev = cur["log_days"]
            self.set_meta("retention_log_days", str(_clamp_days(log_days, prev)))
        return self.retention()

    # -- deferred model settings (two-phase save) --------------------------
    # U41: phase 1 of the editor's honest save persists engine-rebuild
    # settings here (classic PUT auto-unloads a loaded engine when those
    # keys are present, so they cannot ride the live save). Phase 2 (the
    # editor's RESTART MODEL) pushes them through the classic PUT and
    # clears the record. Only accessed via get_*_deferred_settings below —
    # the whole-table VACUUM must not treat these as retention config.

    _DEFER_PREFIX = "deferred_settings:"

    def get_deferred_settings(self, model_id: str) -> dict:
        raw = self.get_meta(self._DEFER_PREFIX + model_id)
        if not raw:
            return {}
        try:
            d = json.loads(raw)
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}

    def set_deferred_settings(self, model_id: str, settings: dict):
        self.set_meta(self._DEFER_PREFIX + model_id,
                      json.dumps(settings if isinstance(settings, dict) else {}))

    def clear_deferred_settings(self, model_id: str):
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM meta WHERE key=?",
                               (self._DEFER_PREFIX + model_id,))

    # -- write side (collector) ------------------------------------------

    def write_sample(self, key: str, value: float, ts: float | None = None):
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO samples(ts, key, value, instance) VALUES(?,?,?,?)",
                (ts or time.time(), key, float(value), self._instance_id()),
            )

    def write_samples(self, pairs: dict[str, float], ts: float | None = None):
        t = ts or time.time()
        inst = self._instance_id()
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO samples(ts, key, value, instance) VALUES(?,?,?,?)",
                [(t, k, float(v), inst) for k, v in pairs.items()],
            )

    def upsert_request(self, row: dict, in_tx: bool = False):
        """Insert-or-update one request row from tracker fields.

        in_tx=True runs the statement inside the caller's transaction
        (write_tick) — no COMMIT of its own."""
        params = {
            "id": row["id"],
            "model": row.get("model", ""),
            "state": row.get("state", ""),
            "prompt_tokens": row.get("prompt_tokens"),
            "completion_tokens": row.get("completion_tokens"),
            "tps": row.get("tps"),
            "error": row.get("error"),
            # ISSUE-8: prefer the tracker's explicit lifecycle stamps; ts
            # remains the last-update fallback for old/odd rows.
            "ts_start": row.get("started_at") or row.get("ts_start") or row.get("ts") or time.time(),
            "ts_end": row.get("ended_at") or row.get("ts_end") or time.time(),
            # RL-1 payload fields — COALESCE below keeps earlier captures
            # when a later sparse sample has none (never overwrite with NULL)
            "prompt": row.get("prompt"),
            "prompt_trunc": 1 if row.get("prompt_trunc") else None,
            "output": row.get("output"),
            "output_trunc": 1 if row.get("output_trunc") else None,
            "params": row.get("params"),
            "finish": row.get("finish"),
            "prompt_ids": row.get("prompt_ids"),
            "prompt_ids_trunc": 1 if row.get("prompt_ids_trunc") else None,
            "first_token_ms": row.get("first_token_ms"),
        }
        sql = """INSERT INTO requests(id, model, state, prompt_tokens,
                   completion_tokens, tps, error, ts_start, ts_end,
                   prompt, prompt_trunc, output, output_trunc, params, finish,
                   prompt_ids, prompt_ids_trunc, first_token_ms)
               VALUES(:id, :model, :state, :prompt_tokens,
                   :completion_tokens, :tps, :error, :ts_start, :ts_end,
                   :prompt, :prompt_trunc, :output, :output_trunc, :params, :finish,
                   :prompt_ids, :prompt_ids_trunc, :first_token_ms)
               ON CONFLICT(id) DO UPDATE SET
                 state=excluded.state,
                 prompt_tokens=COALESCE(excluded.prompt_tokens, prompt_tokens),
                 completion_tokens=COALESCE(excluded.completion_tokens, completion_tokens),
                 tps=COALESCE(excluded.tps, tps),
                 error=COALESCE(excluded.error, error),
                 prompt=COALESCE(NULLIF(excluded.prompt, ''), prompt),
                 prompt_trunc=COALESCE(excluded.prompt_trunc, prompt_trunc),
                 output=COALESCE(NULLIF(excluded.output, ''), output),
                 output_trunc=COALESCE(excluded.output_trunc, output_trunc),
                 params=COALESCE(excluded.params, params),
                 finish=COALESCE(excluded.finish, finish),
                 prompt_ids=COALESCE(NULLIF(excluded.prompt_ids, ''), prompt_ids),
                 prompt_ids_trunc=COALESCE(excluded.prompt_ids_trunc, prompt_ids_trunc),
                 first_token_ms=COALESCE(excluded.first_token_ms, first_token_ms),
                 ts_end=excluded.ts_end"""
        if in_tx:
            self._conn.execute(sql, params)
            self._fts_sync(params)
            return
        with self._lock, self._conn:
            self._conn.execute(sql, params)
            self._fts_sync(params)

    def _fts_sync(self, params: dict):
        """Keep request_fts in step with the row just upserted (same tx).

        SEARCH-1: the data path COALESCEs text across upserts, so the
        index must mirror the MERGED stored row, not this call's sparse
        params (a finalize pass with no text would otherwise blank an
        already-indexed prompt). Read the row back inside the same tx.
        Only rows that end up carrying text stay in the index."""
        if not getattr(self, "_has_fts", False):
            return
        try:
            stored = self._conn.execute(
                "SELECT COALESCE(prompt,''), COALESCE(output,'') "
                "FROM requests WHERE id = ?", (params["id"],)).fetchone()
            self._conn.execute(
                "DELETE FROM request_fts WHERE id = ?", (params["id"],))
            if stored and (stored[0] or stored[1]):
                self._conn.execute(
                    "INSERT INTO request_fts(id, prompt, output) "
                    "VALUES(?,?,?)", (params["id"], stored[0], stored[1]))
        except sqlite3.Error:
            # index drift must never break the data path; rebuild on next
            # search miss is not attempted — LIKE fallback still covers us
            self._has_fts = False

    def write_tick(self, pairs: dict[str, float], request_rows: list[dict],
                   ts: float | None = None):
        """ONE transaction per collector tick (RL-0 write hygiene): all
        samples + changed request rows in a single COMMIT. Samples carry
        this server's instance id so co-tenant servers sharing the DB
        cannot poison each other's series (see server_instance_id)."""
        t = ts or time.time()
        inst = self._instance_id()
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO samples(ts, key, value, instance) VALUES(?,?,?,?)",
                [(t, k, float(v), inst) for k, v in pairs.items()],
            )
            for row in request_rows:
                self.upsert_request(row, in_tx=True)

    def _backfill_1m_range(self, t_from: float, t_to: float):
        b_from = int(t_from // 60) * 60
        b_to = int(t_to // 60) * 60 + 60
        self._conn.execute(
            """INSERT INTO samples_1m(ts, key, value, n, instance)
               SELECT CAST(ts / 60 AS INTEGER) * 60 AS b,
                      key, AVG(value), COUNT(*), COALESCE(instance, '')
                 FROM samples
                WHERE ts >= ? AND ts < ?
                GROUP BY key, b, COALESCE(instance, '')
               ON CONFLICT(key, ts, instance) DO UPDATE SET
                   value = excluded.value,
                   n = excluded.n""",
            (b_from, b_to),
        )

    def _backfill_1m_bg(self, lo: float, hi: float):
        step = 6 * 3600.0
        cur = float(int(lo // 60) * 60)
        end = float(int(hi // 60) * 60 + 60)
        try:
            while cur < end:
                nxt = min(cur + step, end)
                with self._lock, self._conn:
                    self._backfill_1m_range(cur, nxt)
                cur = nxt
            with self._lock, self._conn:
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES"
                    "('samples_1m_backfilled','1') "
                    "ON CONFLICT(key) DO UPDATE SET value='1'"
                )
            self._1m_ready = True
            log.info("uplift store: samples_1m backfill complete")
        except sqlite3.Error as exc:
            log.warning("uplift store: samples_1m backfill stopped: %s", exc)

    def purge(self, metrics_days: int | None = None,
              log_days: int | None = None):
        """Split retention: samples age out at metrics_days, request rows
        at log_days.

        RETENTION-1: a server restart orphans in-flight rows FOREVER — the
        tracker rebuilds its _active set from the live engine pool only, so
        a row whose engine is gone can never be finalised, and the old
        "active rows are age-exempt" rule let zombies pile up (72 'queued'
        rows, 9 days old, live proof 2026-10-01). They polluted search and
        the models dropdown. The exemption exists so live rows don't vanish
        mid-flight — the liveness clock is ts_end (upsert stamps it with
        time.time() on every WRITE of the row). One honest caveat: the
        collector skips rows whose signature is unchanged, so a queued row
        that never progresses is written once — after log_days it drops
        from history even if still truly queued, and re-inserts when it
        finally completes. That flicker costs nothing (the live feed reads
        the tracker, not this table) and is far cheaper than the unbounded
        zombie leak the old blanket exemption allowed.

        Runs wal_checkpoint(TRUNCATE) so the WAL file itself gets recycled
        once per day (journal_size_limit keeps it capped between runs).
        VACUUM policy lives in maybe_vacuum() (G2).

        RET-7: samples age out in small batches, one short transaction
        each. One big DELETE held the store lock (so every collector write
        and every meta read) for the whole pass - millions of rows on a
        big store, and the first pass after a retention cut deletes days
        at once."""
        ret = self.retention()
        mdays = metrics_days if metrics_days is not None else ret["metrics_days"]
        ldays = log_days if log_days is not None else ret["log_days"]
        cutoff_m = time.time() - mdays * 86400
        cutoff_l = time.time() - ldays * 86400
        self.purge_raw()
        self._delete_batched("samples_1m", cutoff_m)
        with self._lock, self._conn:
            gone = self._conn.execute(
                "SELECT id FROM requests "
                "WHERE COALESCE(ts_end, ts_start) < ?",
                (cutoff_l,),
            ).fetchall()
            self._conn.execute(
                "DELETE FROM requests WHERE COALESCE(ts_end, ts_start) < ?",
                (cutoff_l,))
            if gone and self._has_fts:
                ids = [r[0] for r in gone]
                self._conn.executemany(
                    "DELETE FROM request_fts WHERE id = ?", [(i,) for i in ids])
        # Checkpoint OUTSIDE the transaction — TRUNCATE on an open write
        # transaction fails with 'database table is locked'.
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.maybe_vacuum()

    def purge_raw(self) -> int:
        """Drop raw 5 s samples older than RAW_KEEP_S (the rollup keeps
        them at 1-minute resolution). Called by the daily purge and by the
        collector every RAW_PURGE_EVERY_S; returns rows deleted."""
        return self._delete_batched("samples", time.time() - RAW_KEEP_S)

    # RET-7: rows per purge transaction. ~20k rows of samples + 3 index
    # entries each commits in well under a second, so a collector tick
    # waiting on the lock slips by at most that much.
    PURGE_BATCH = 20000

    def _delete_batched(self, table: str, cutoff: float) -> int:
        """Delete TABLE rows with ts < CUTOFF, PURGE_BATCH rows per commit,
        releasing the store lock between batches. Returns rows deleted.
        The rowid sub-select on `samples` rides ix_samples_ts_key (ts
        first), so each batch is a range seek, not a table walk."""
        total = 0
        while True:
            with self._lock, self._conn:
                n = self._conn.execute(
                    f"DELETE FROM {table} WHERE rowid IN "
                    f"(SELECT rowid FROM {table} WHERE ts < ? LIMIT ?)",
                    (cutoff, self.PURGE_BATCH)).rowcount
            total += max(0, n)
            if n < self.PURGE_BATCH:
                return total

    # -- space reclaim (RETENTION-1 G2) --------------------------------------
    # DELETE frees pages INSIDE the file only; nothing here ever shrank it
    # (587 MB after 13 days, freelist 0 — the space is held for reuse, so a
    # size-only trigger would VACUUM forever and reclaim nothing). The honest
    # measure of 'this store grew to a high-water mark it no longer needs'
    # is page_count - freelist_count (pages holding live rows) versus the
    # file's peak. VACUUM when that live footprint dropped to half the peak
    # AND still leaves a floor big enough to bother (a VACUUM rewrites the
    # whole DB: seconds per 100 MB, one-off).

    VACUUM_MIN_PAGES = 20000      # ~80 MB at 4 KiB pages: below = never worth it
    VACUUM_SHRINK_RATIO = 2.0     # peak at least 2x the live footprint
    VACUUM_MIN_INTERVAL_S = 6 * 3600

    def maybe_vacuum(self) -> bool:
        """Reclaim file space when the DB shrank hard below its high-water
        mark. Runs inside the daily purge pass (collector thread — off the
        event loop); re-runs are rate-limited via meta. Returns True when a
        VACUUM actually executed."""
        try:
            with self._lock:
                pages = self._conn.execute("PRAGMA page_count").fetchone()[0]
                free = self._conn.execute("PRAGMA freelist_count").fetchone()[0]
        except sqlite3.Error:
            return False
        live = max(1, pages - free)
        peak = max(pages, int(self.get_meta("db_peak_pages") or 0))
        now = time.time()
        last = float(self.get_meta("db_last_vacuum") or 0)
        self.set_meta("db_peak_pages", str(peak))
        if pages < self.VACUUM_MIN_PAGES:
            return False
        if peak < live * self.VACUUM_SHRINK_RATIO:
            return False
        if now - last < self.VACUUM_MIN_INTERVAL_S:
            return False
        log.info("uplift store: VACUUM %d pages -> ~%d live", pages, live)
        try:
            with self._lock:
                # VACUUM must run outside any transaction. sqlite3's legacy
                # mode opens one implicitly before DML only, and every write
                # in this class takes _lock — holding it here means no other
                # thread can have a transaction open on this connection.
                self._conn.isolation_level = None
                try:
                    self._conn.execute("VACUUM")
                finally:
                    self._conn.isolation_level = ""
                after = self._conn.execute("PRAGMA page_count").fetchone()[0]
        except sqlite3.Error as exc:   # e.g. disk full: keep old stats, retry tomorrow
            log.warning("uplift store: VACUUM failed: %s", exc)
            return False
        self.set_meta("db_peak_pages", str(after))
        self.set_meta("db_last_vacuum", str(now))
        log.info("uplift store: VACUUM done %d -> %d pages", pages, after)
        return True
