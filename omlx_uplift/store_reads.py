"""Read queries, rollup binning, instance visibility, and request search for MetricsStore."""

from __future__ import annotations

import re
import sqlite3
import threading
import time

from .store_schema import RAW_KEEP_S

def _excerpt(prompt, output, q, width=200):
    """Manual window around the first case-insensitive hit in either text
    (LIKE path and scan path). Falls back to the head of the prompt."""
    texts = [t for t in (prompt, output) if t]
    if not texts:
        return ""
    if q:
        ql = q.lower()
        for t in texts:
            i = t.lower().find(ql)
            if i >= 0:
                start = max(0, i - width // 2)
                return ("…" if start else "") + t[start:start + width] + "…"
    head = texts[0][:width]
    return head + ("…" if len(texts[0]) > width else "")


_CJK_RE = re.compile(
    "[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]")


def fts_query(raw: str):
    """Make arbitrary user text safe for FTS5 MATCH: one quoted phrase per
    word-ish token, ANDed. Quotes inside tokens are doubled (FTS rule).

    PUNCT-1: tokens with no word character ('\\', '%', '---') index to zero
    FTS tokens, so a quoted phrase of them can never MATCH and would poison
    the whole AND chain. They are dropped; if NOTHING survives, returns
    None and the caller answers with the LIKE substring path instead."""
    toks = re.findall(r"[^\s]+", raw)
    out = []
    for t in toks:
        if not re.search(r"\w", t, re.UNICODE):
            continue        # punctuation-only: unmatchable, honest skip
        out.append('"' + t.replace('"', '""') + '"')
    return " AND ".join(out) or None


def _where_clause(parts):
    return ("WHERE " + " AND ".join(parts)) if parts else ""


def _and(parts):
    return ("AND " + " AND ".join(parts)) if parts else ""


# HIST-1 (user: "every time I upgrade uplift I lose all historical data").
# The v3 exact-instance read filter (89bd701) fixed real co-tenant graph
# corruption but threw the baby out with the bathwater: BOTH halves of the
# tag — keg path AND PID — change at every restart, and the keg half
# changes at every `brew reinstall`, so a fresh process matched ZERO old
# rows and the entire fine (5 s) layer vanished from the dashboard even
# though 10 M rows sat in the DB. The corruption case was never "old rows
# exist", it was "another LIVE server interleaves its deltas with ours".
# Correct policy, therefore: hide only foreign tags whose writer PID is
# ALIVE; own tag, untagged legacy rows and dead tags (previous sessions,
# previous kegs) are all visible history.
VISIBLE_INSTANCES = "visible"

# Freshness for the live-alien probe (per store, see _live_alien_tags): a
# recompute when the tag LIST changed would have to SCAN THE WHOLE INDEX to
# learn the list — on a 13.2 M-row samples table that costs 0.65 s per read
# (measured, 2026-10-14). The probe is therefore once per TTL, full stop;
# a just-started co-tenant hides within one tick+TTL at worst, which is the
# same bound a dead writer already had.
_VISIBLE_TTL_S = 30.0

# PERF-1 (user 2026-10-21): shared TTL for key discovery — see
# keys_with_prefix. The walk is window-scoped now (index-backed), the cache
# makes it once-per-TTL across all tabs instead of once-per-request.
_KEYS_TTL_S = 30.0


class _StoreReadsMixin:
    # -- HIST-1 visibility policy ------------------------------------------

    def _hidden_tags(self) -> tuple[str, ...]:
        """Foreign instance tags whose writer process is STILL ALIVE — the
        only rows a filtered read must exclude (their collector
        interleaves deltas with ours: the v3 corruption bug). Dead foreign
        tags and untagged legacy rows are history and stay visible; our own
        tag is never in this set.

        STALE-WHILE-REVALIDATE (SPLIT-READ, 2026-10-14): the tag-set probe
        is a full covering-index scan over `samples` — measured 0.65 s
        native on a 13.2 M-row table. It must never land on a request:
        after the cold-start inline probe the cache is always served
        (stale is fine: it only decides which FOREIGN tags to hide, and a
        just-started co-tenant is filtered within one TTL+scan of its
        first write), while a daemon thread refreshes an expired cache.
        """
        now = time.monotonic()
        cached = self._alien_cache
        if cached is None:
            return self._refresh_hidden()          # cold start: once, inline
        if cached[1] > now:
            return cached[2]
        if not self._alien_refreshing:
            self._alien_refreshing = True
            threading.Thread(target=self._refresh_hidden, daemon=True,
                             name="uplift-alien-probe").start()
        return cached[2]

    def _refresh_hidden(self) -> tuple[str, ...]:
        try:
            # OWN throwaway ro connection: the covering-index scan costs
            # ~0.6 s on a big table — taking _rlock for it would make every
            # reader convoy behind the background refresher (the exact bug
            # SPLIT-READ exists to kill). WAL readers need no lock.
            conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True,
                                   timeout=2.0)
            try:
                tags = frozenset(self._probe_distinct_tags(conn))
            finally:
                conn.close()
            hidden = []
            for t in tags:
                if t == self._own_instance:
                    continue
                _keg, pid = self._split_tag(t)
                if pid is None or self._is_pid_alive(pid):
                    hidden.append(t)   # live co-tenant or unprovable: hide
            result = tuple(sorted(hidden))
            self._alien_cache = (tags, time.monotonic() + _VISIBLE_TTL_S,
                                 result)
            return result
        finally:
            self._alien_refreshing = False

    def visible_instances(self) -> str:
        """Sentinel for the API layer: read under the HIST-1 visibility
        policy (own rows + history, live co-tenants hidden). The store
        computes the tag set itself — callers must not snapshot it."""
        return VISIBLE_INSTANCES

    def _instance_sql(self, instance: str | None) -> tuple[str, list]:
        """(sql fragment, args) restricting a `samples` read to INSTANCE.
        None: no filter (viewer/CLI browse — everything by design).
        VISIBLE_INSTANCES: exclude live-alien writers (HIST-1).
        Anything else: legacy exact match plus untagged rows, unchanged."""
        if instance is None:
            return "", []
        if instance == VISIBLE_INSTANCES:
            hidden = self._hidden_tags()
            if not hidden:
                return "", []     # nobody to hide: own+dead+NULL is everything
            # (own + dead + NULL visible) == NOT IN (live aliens)
            ph = ",".join("?" * len(hidden))
            return f" AND (instance IS NULL OR instance NOT IN ({ph}))", list(hidden)
        return " AND (instance IS NULL OR instance=?)", [instance]

    def _instance_sql_1m(self, instance: str | None) -> tuple[str, list]:
        """Instance filter for `samples_1m` (untagged legacy rows store ''
        instead of NULL so the unique PK works)."""
        if instance is None:
            return "", []
        if instance == VISIBLE_INSTANCES:
            hidden = self._hidden_tags()
            if not hidden:
                return "", []
            ph = ",".join("?" * len(hidden))
            return f" AND instance NOT IN ({ph})", list(hidden)
        return " AND instance IN ('', ?)", [instance]

    # -- read side (API/viewer, lock-free via per-thread ro WAL handles) ---

    def series(self, key: str, window_s: float, now: float | None = None,
               instance: str | None = None,
               since: float | None = None) -> list[dict]:
        """Samples for KEY over the window. INSTANCE (when given) restricts
        the read: an exact tag keeps that writer's rows plus untagged legacy
        rows (co-tenant isolation, v3); the VISIBLE_INSTANCES sentinel keeps
        history from dead writers too and hides only live co-tenants
        (HIST-1). See _instance_sql."""
        t0 = (now or time.time()) - window_s
        # TAIL-1: SINCE clamps the low edge — the client's incremental
        # "give me everything after the newest point I hold" fetch. The
        # (key, ts) index prefix turns it into a seek, not a filter.
        if since is not None and since > t0:
            t0 = since
        frag, args = self._instance_sql(instance)
        cur = self._get_rconn().execute(
            "SELECT ts, value FROM samples WHERE key=? AND ts>=?" + frag
            + " ORDER BY ts",
            [key, t0] + args,
        )
        return [{"ts": r[0], "v": r[1]} for r in cur.fetchall()]

    def series_multi(self, keys: list[str], window_s: float,
                     now: float | None = None,
                     instance: str | None = None,
                     since: float | None = None) -> dict[str, list[dict]]:
        """Batch read for multiple KEYS in a single SQL statement."""
        if not keys:
            return {}
        if len(keys) == 1:
            k = keys[0]
            return {k: self.series(k, window_s, now, instance, since)}
        t0 = (now or time.time()) - window_s
        if since is not None and since > t0:
            t0 = since
        ph = ",".join("?" * len(keys))
        frag, args = self._instance_sql(instance)
        cur = self._get_rconn().execute(
            f"SELECT key, ts, value FROM samples"
            f" WHERE key IN ({ph}) AND ts>=?{frag}"
            f" ORDER BY key, ts",
            list(keys) + [t0] + args,
        )
        out: dict[str, list[dict]] = {k: [] for k in keys}
        for k, ts, v in cur.fetchall():
            out[k].append({"ts": ts, "v": v})
        return out

    def series_binned(self, key: str, window_s: float, bucket_s: int,
                      instance: str | None = None,
                      since: float | None = None) -> list[dict]:
        """KEY over the window aggregated into equal-width, epoch-aligned
        buckets (PERF-1): AVG computed INSIDE SQLite, one row per bucket
        back. ROLLUP-1 reads from `samples_1m` (12x fewer rows than 5 s
        samples) whenever the 1-minute rollup table is ready and the
        bucket is a whole multiple of 60 s."""
        t0 = time.time() - window_s
        if since is not None and since > t0:
            t0 = since
        conn = self._get_rconn()
        if self._1m_ready and since is None and bucket_s >= 60 and bucket_s % 60 == 0:
            t0_m = int(t0 // 60) * 60
            frag, args = self._instance_sql_1m(instance)
            if bucket_s == 60:
                cur = conn.execute(
                    "SELECT ts, SUM(value * n) / SUM(n)"
                    " FROM samples_1m WHERE key=? AND ts>=?" + frag +
                    " GROUP BY ts ORDER BY ts",
                    [key, t0_m] + args,
                )
            else:
                cur = conn.execute(
                    "SELECT CAST(ts / ? AS INTEGER) * ? AS b,"
                    " SUM(value * n) / SUM(n)"
                    " FROM samples_1m WHERE key=? AND ts>=?" + frag +
                    " GROUP BY b ORDER BY b",
                    [bucket_s, bucket_s, key, t0_m] + args,
                )
            return [{"ts": float(r[0]), "v": float(r[1])}
                    for r in cur.fetchall() if r[1] is not None]
        frag, args = self._instance_sql(instance)
        cur = conn.execute(
            "SELECT CAST(ts / ? AS INTEGER) * ? AS b, AVG(value)"
            " FROM samples WHERE key=? AND ts>=?" + frag +
            " GROUP BY b ORDER BY b",
            [bucket_s, bucket_s, key, t0] + args,
        )
        return [{"ts": float(r[0]), "v": float(r[1])}
                for r in cur.fetchall() if r[1] is not None]

    def series_binned_multi(self, keys: list[str], window_s: float,
                            bucket_s: int, instance: str | None = None,
                            since: float | None = None) -> dict[str, list[dict]]:
        """Batch bucketed read for multiple KEYS in a single SQL statement."""
        if not keys:
            return {}
        if len(keys) == 1:
            k = keys[0]
            return {k: self.series_binned(k, window_s, bucket_s, instance, since)}
        t0 = time.time() - window_s
        if since is not None and since > t0:
            t0 = since
        ph = ",".join("?" * len(keys))
        conn = self._get_rconn()
        out: dict[str, list[dict]] = {k: [] for k in keys}
        if self._1m_ready and since is None and bucket_s >= 60 and bucket_s % 60 == 0:
            t0_m = int(t0 // 60) * 60
            frag, args = self._instance_sql_1m(instance)
            if bucket_s == 60:
                cur = conn.execute(
                    f"SELECT key, ts, SUM(value * n) / SUM(n)"
                    f" FROM samples_1m WHERE key IN ({ph}) AND ts>=?{frag}"
                    f" GROUP BY key, ts ORDER BY key, ts",
                    list(keys) + [t0_m] + args,
                )
            else:
                cur = conn.execute(
                    f"SELECT key, CAST(ts / ? AS INTEGER) * ? AS b,"
                    f" SUM(value * n) / SUM(n)"
                    f" FROM samples_1m WHERE key IN ({ph}) AND ts>=?{frag}"
                    f" GROUP BY key, b ORDER BY key, b",
                    [bucket_s, bucket_s] + list(keys) + [t0_m] + args,
                )
        else:
            frag, args = self._instance_sql(instance)
            cur = conn.execute(
                f"SELECT key, CAST(ts / ? AS INTEGER) * ? AS b, AVG(value)"
                f" FROM samples WHERE key IN ({ph}) AND ts>=?{frag}"
                f" GROUP BY key, b ORDER BY key, b",
                [bucket_s, bucket_s] + list(keys) + [t0] + args,
            )
        for k, b, v in cur.fetchall():
            if v is not None:
                out[k].append({"ts": float(b), "v": float(v)})
        return out

    def latest(self, key: str, instance: str | None = None) -> dict | None:
        """Newest stored point for KEY (U11: live chart pushes read the
        collector's sample instead of re-deriving it client-side).
        INSTANCE filtering works as in series(). Under VISIBLE_INSTANCES a
        hidden live co-tenant's newer point must never drive our live line,
        so own-tag rows sort first and history only fills gaps (own writer
        stops on restart; the newest own point then wins)."""
        conn = self._get_rconn()
        frag, args = self._instance_sql(instance)
        if instance == VISIBLE_INSTANCES:
            # SQUEEZE-LATEST: the original single query ordered by the
            # COMPUTED key (instance=own) DESC, ts DESC — which defeats
            # the (key, ts) index and scanned every row of the key
            # (468 K on a bench day => 0.49 s per call, measured). Same
            # semantics from two index-fast queries: own-tag newest
            # first (the live line follows OUR collector whenever its
            # rows exist), then any visible newest as history backfill
            # (own writer stopped after a restart; the newest foreign/
            # legacy point then fills the gap).
            cur = conn.execute(
                "SELECT ts, value FROM samples WHERE key=?" + frag
                + " AND instance=? ORDER BY ts DESC LIMIT 1",
                [key] + args + [self._own_instance])
            row = cur.fetchone()
            if row is None:
                cur = conn.execute(
                    "SELECT ts, value FROM samples WHERE key=?" + frag
                    + " ORDER BY ts DESC LIMIT 1",
                    [key] + args)
                row = cur.fetchone()
        else:
            cur = conn.execute(
                "SELECT ts, value FROM samples WHERE key=?" + frag
                + " ORDER BY ts DESC LIMIT 1",
                [key] + args)
            row = cur.fetchone()
        return {"ts": row[0], "v": row[1]} if row else None

    def recent_requests(self, limit: int = 200) -> list[dict]:
        cur = self._get_rconn().execute(
            "SELECT * FROM requests ORDER BY ts_start DESC LIMIT ?", (limit,)
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def distinct_models(self, ts_from: float | None = None) -> list[str]:
        """Models that have stored request history (issue 4: the search
        model dropdown must offer what actually has history, not just what
        this browser tab happened to see live)."""
        q = "SELECT DISTINCT model FROM requests WHERE model IS NOT NULL AND model != ''"
        args: list = []
        if ts_from is not None:
            q += " AND ts_start >= ?"
            args.append(float(ts_from))
        q += " ORDER BY model"
        return [r[0] for r in self._get_rconn().execute(q, args).fetchall()]

    def keys_with_prefix(self, prefix: str, window_s: float,
                         instance: str | None = None) -> list[str]:
        """Metric keys with stored samples in KEY LIKE PREFIX+'%' over the
        window. Discovery for series whose key names the client cannot know
        (per-model hot-cache keys carry the model id). INSTANCE filtering as
        in series(): under VISIBLE_INSTANCES a co-tenant's model list stays
        out but drained models from dead sessions backfill (HIST-1).

        PERF-1 (user 2026-10-21): the old `key LIKE 'prefix%' AND ts>=?`
        had no index path — LIKE with a free-form prefix cannot use
        (key, ts) as a range, so every call walked the whole covering
        index (15.7 M rows, ~1.1 s measured) just to answer a question
        whose honest answer changes at most as often as the collector
        discovers a new model. Now: window-first scan on the new covering
        index ix_samples_ts_key (ts, key, instance) with a prefix RANGE
        predicate (key >= p AND key < p_upper), and a small shared TTL
        cache so N tabs polling the same window pay the walk ONCE per
        TTL. A just-loaded model appears within one TTL+tick, same bound
        the HIST-1 alien cache already carries."""
        t0 = time.time() - window_s
        ck = (prefix, round(window_s), instance)
        now = time.monotonic()
        with self._keys_lock:
            ent = self._keys_cache.get(ck)
            if ent and ent[0] > now:
                return ent[1]
        upper = prefix[:-1] + chr(ord(prefix[-1]) + 1) if prefix else prefix
        # Windows past the raw retention discover keys in the rollup (its
        # (key, ts, instance) index serves the prefix range).
        rollup = self._1m_ready and window_s > RAW_KEEP_S
        table = "samples_1m" if rollup else "samples"
        q = (f"SELECT DISTINCT key FROM {table}"
             " WHERE ts >= ? AND key >= ? AND key < ?")
        args = [t0, prefix, upper]
        frag, extra = (self._instance_sql_1m(instance) if rollup
                       else self._instance_sql(instance))
        q += frag
        args += extra
        q += " ORDER BY key"
        keys = [r[0] for r in self._get_rconn().execute(q, args).fetchall()]
        with self._keys_lock:
            self._keys_cache[ck] = (now + _KEYS_TTL_S, keys)
        return keys

    def request_by_id(self, request_id: str) -> dict | None:
        cur = self._get_rconn().execute(
            "SELECT * FROM requests WHERE id = ?", (request_id,)
        )
        row = cur.fetchone()
        if row is None:
            return None
        return dict(zip((d[0] for d in cur.description), row))

    # -- RL-3 fulltext + timespan search ------------------------------------

    def search_requests(self, q: str = "", model: str = "",
                        ts_from: float | None = None,
                        ts_to: float | None = None,
                        limit: int = 50, offset: int = 0) -> dict:
        """Server-side search over the stored `requests` table.

        Returns {results, mode: 'fts'|'like', total, offset, limit, q}.
        One query, no N+1: hits come back with a ~200-char excerpt built
        server-side. FTS5 when available (MATCH + snippet()); LIKE with
        escaped wildcards otherwise. Empty q = pure timespan/model scan.
        `offset` pages through the result set (PAG-1: the list used to
        render every hit at once and overflow the modal)."""
        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        where, args = [], []
        if ts_from is not None:
            where.append("r.ts_start >= ?"); args.append(float(ts_from))
        if ts_to is not None:
            where.append("r.ts_start <= ?"); args.append(float(ts_to))
        if model:
            where.append("r.model = ?"); args.append(model)

        q = (q or "").strip()
        # CJK-1: unicode61 indexes an unbroken CJK run as ONE token, so any
        # CJK substring query can never MATCH — route queries containing CJK
        # (incl. mixed ones) to LIKE, whose substring semantics fit natively.
        cjk = _CJK_RE.search(q) is not None
        use_fts = bool(q) and self._has_fts and not cjk
        mode = "fts" if use_fts else ("like" if q else "scan")
        sel = ("r.id, r.model, r.state, r.prompt_tokens, r.completion_tokens,"
               " r.tps, r.error, r.finish, r.ts_start, r.ts_end")
        cols = ["id", "model", "state", "prompt_tokens", "completion_tokens",
                "tps", "error", "finish", "ts_start", "ts_end"]

        conn = self._get_rconn()
        match_expr = fts_query(q) if use_fts else None
        if use_fts and match_expr is None:
            # PUNCT-1: only punctuation tokens — MATCH can never hit;
            # answer via LIKE (escaped substring handles them fine)
            use_fts = False
            mode = "like"
        if use_fts:
            try:
                cur = conn.execute(
                    f"""SELECT {sel},
                               snippet(request_fts, 1, '[', ']', '...', 24) AS ex
                        FROM request_fts f JOIN requests r ON r.id = f.id
                        WHERE request_fts MATCH ? {_and(where)}
                        ORDER BY r.ts_start DESC LIMIT ? OFFSET ?""",
                    [match_expr] + args + [limit, offset])
                results = []
                for row in cur.fetchall():
                    d = dict(zip(cols + ["excerpt"], row))
                    results.append(d)
                total = conn.execute(
                    f"""SELECT COUNT(*)
                        FROM request_fts f JOIN requests r ON r.id = f.id
                        WHERE request_fts MATCH ? {_and(where)}""",
                    [match_expr] + args).fetchone()[0]
                return {"results": results, "mode": "fts", "q": q,
                        "total": total, "offset": offset, "limit": limit}
            except sqlite3.OperationalError:
                # MATCH syntax/index hiccup: answer THIS query with
                # LIKE; do not flip _has_fts (a probe error would
                # degrade every later search — _fts_sync owns that).
                mode = "like"

        if q:
            # token-AND like the FTS path: every whitespace-separated
            # token must appear (in prompt or output). Whole-query
            # LIKE fails mixed scripts / word order (CJK-1 tests).
            for tok in re.findall(r"\S+", q):
                pat = ("%" + tok.replace("\\", "\\\\").replace("%", "\\%")
                       .replace("_", "\\_") + "%")
                where.append("(r.prompt LIKE ? ESCAPE '\\' "
                             "OR r.output LIKE ? ESCAPE '\\')")
                args += [pat, pat]

        cur = conn.execute(
            f"""SELECT {sel}, r.prompt, r.output
                FROM requests r {_where_clause(where)}
                ORDER BY r.ts_start DESC LIMIT ? OFFSET ?""",
            args + [limit, offset])
        results = []
        for row in cur.fetchall():
            d = dict(zip(cols + ["_prompt", "_output"], row))
            d["excerpt"] = _excerpt(d.pop("_prompt"), d.pop("_output"), q)
            results.append(d)
        total = conn.execute(
            f"SELECT COUNT(*) FROM requests r {_where_clause(where)}",
            args).fetchone()[0]
        return {"results": results, "mode": mode, "q": q,
                "total": total, "offset": offset, "limit": limit}
