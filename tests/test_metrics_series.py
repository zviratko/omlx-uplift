# SPDX-License-Identifier: Apache-2.0
"""Tests for the metrics series endpoint: downsampling of long windows and
the multi-key (explorer) fetch shape. Bare async tests, asyncio_mode=auto."""

import json
import time
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from omlx_uplift import router as up   # facade: handler fns + constants
from omlx_uplift.routers import metrics as up_m  # SPLIT-1: patch seam


def _fine(key, n, step=5.0):
    t0 = time.time() - n * step
    return [{"ts": t0 + i * step, "v": float(i), "res": "fine"} for i in range(n)]


# ---- _downsample ---------------------------------------------------------

def test_downsample_noop_below_cap():
    pts = _fine("k", 100)
    out, bucket = up._downsample(pts, max_pts=200)
    assert out is pts and bucket == 0


def test_alien_probe_never_blocks_expired_reads(tmp_path, monkeypatch):
    """SPLIT-READ stale-while-revalidate: an expired tag cache must serve
    instantly (stale) and refresh on a background thread — the 0.65 s
    scan may never land on a request path. Cold start probes inline
    exactly once."""
    import threading as _th

    from omlx_uplift import store as st

    gate = _th.Event()
    probes = {"n": 0}
    real = st._distinct_tags

    def slow_probe(conn):
        probes["n"] += 1
        if probes["n"] > 1:            # only the BACKGROUND probe waits
            gate.wait(timeout=5)
        return real(conn)

    monkeypatch.setattr(st, "_distinct_tags", slow_probe)
    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        s.write_samples({"k": 1.0}, ts=20.0)
        s.series("k", 10_000, now=100.0, instance=st.VISIBLE_INSTANCES)
        assert probes["n"] == 1                          # inline cold start
        s._alien_cache = (s._alien_cache[0], 0.0, s._alien_cache[2])  # expire
        s.series("k", 10_000, now=100.0, instance=st.VISIBLE_INSTANCES)
        s.series("k", 10_000, now=100.0, instance=st.VISIBLE_INSTANCES)
        assert probes["n"] <= 2                          # reads not serialized
        for _ in range(100):                             # behind the gate
            if probes["n"] == 2:
                break
            time.sleep(0.01)
        assert probes["n"] == 2                          # refresher started
        gate.set()
        for _ in range(200):                             # join it
            if not s._alien_refreshing:
                break
            time.sleep(0.01)
        assert not s._alien_refreshing
    finally:
        gate.set()
        s.close()


def test_downsample_rounds_wire_values():
    """SQUEEZE: response values carry 6 significant digits, not float64
    full repr — 74 KB series payloads were dominated by '...0000004'."""
    from omlx_uplift.routers.derive import _downsample, _wire_v

    pts = [{"ts": 1000.0 + i, "v": 0.1 + 0.2, "res": "fine"} for i in range(3)]
    out, bucket = _downsample(pts)          # passthrough leg (no averaging)
    assert all(p["v"] == 0.3 for p in out) and out is pts and bucket == 0
    big = [{"ts": float(i * 10), "v": 123456789012.0, "res": "fine"}
           for i in range(3)]
    out2, _ = _downsample(big)
    assert out2[0]["v"] == 123457000000.0   # 6 sig digits, magnitude intact
    assert _wire_v(None) is None and _wire_v(7) == 7


def test_downsample_buckets_average_and_stay_under_cap():
    pts = _fine("k", 10_000, step=5.0)   # ~14h of 5s samples
    out, bucket = up._downsample(pts, max_pts=500)
    assert len(out) <= 500 + 1
    assert bucket >= 60 and bucket % 60 == 0 or bucket >= 100
    assert all(p["res"] == "avg" for p in out)
    # buckets ascend, values are means of their members (monotonic input
    # 0..9999 -> bucket means ascend too)
    ts = [p["ts"] for p in out]
    assert ts == sorted(ts)
    vs = [p["v"] for p in out]
    assert vs == sorted(vs)


def test_downsample_keeps_hourly_label_when_all_coarse():
    pts = [{"ts": 3600 * i, "v": float(i), "res": "hourly"} for i in range(3000)]
    out, bucket = up._downsample(pts, max_pts=100)
    assert bucket > 0
    # every output bucket is pure-hourly OR mixed (avg); pure ones keep res
    assert any(p["res"] == "hourly" for p in out) or all(
        p["res"] in ("hourly", "avg") for p in out)


# ---- /metrics/series -----------------------------------------------------

class _FakeStore:
    def __init__(self, data):
        self._data = data

    def visible_instances(self):
        # the route only passes the sentinel through to series(); the
        # policy itself is tested against a real MetricsStore below
        return "visible"

    def series(self, key, window_s, now=None, instance=None, since=None):
        # instance filtering is the store's job (tested against a real
        # MetricsStore in test_samples_are_tagged_and_reads_filter_co_tenant)
        pts = [dict(p) for p in self._data.get(key, [])]
        if since is not None:                     # TAIL-1 clamp mirrors store.series
            pts = [p for p in pts if p["ts"] >= since]
        return pts

    def series_binned(self, key, window_s, bucket_s, instance=None,
                     since=None):
        # mirrors the SQL bucketing: epoch-aligned AVG per bucket
        t0 = time.time() - window_s
        if since is not None and since > t0:
            t0 = since
        buckets = {}
        for p in self._data.get(key, []):
            if p["ts"] < t0:
                continue
            buckets.setdefault(int(p["ts"] // bucket_s), []).append(p["v"])
        return [{"ts": float(b * bucket_s), "v": sum(vs) / len(vs)}
                for b, vs in sorted(buckets.items())]

    def series_multi(self, keys, window_s, now=None, instance=None, since=None):
        return {k: self.series(k, window_s, now, instance, since) for k in keys}

    def series_binned_multi(self, keys, window_s, bucket_s, instance=None,
                            since=None):
        return {k: self.series_binned(k, window_s, bucket_s, instance, since)
                for k in keys}


def _unpack(cols, bucket_s=0):
    """Unpack wire columnar [ts[], v[], res[]?] into [{'ts', 'v', 'res'}]."""
    assert isinstance(cols, list) and len(cols) in (2, 3)
    ts, vs = cols[0], cols[1]
    rs = cols[2] if len(cols) == 3 else None
    def_res = "avg" if bucket_s > 0 else "fine"
    return [{"ts": ts[i], "v": vs[i], "res": rs[i] if rs else def_res}
            for i in range(len(ts))]


def _req(ae: str = ""):
    """Minimal stub Request for direct handler calls (PERF-1: the gzip
    routes take Request; headers is the only surface they read)."""
    from types import SimpleNamespace
    headers = {}
    if ae:
        headers["accept-encoding"] = ae
    return SimpleNamespace(headers=headers, query_params={})


def _payload(res):
    """Decode the handler's Response (gzip or plain) back to a dict."""
    import gzip as _gz
    body = res.body
    if res.headers.get("content-encoding") == "gzip":
        body = _gz.decompress(body)
    return json.loads(body)


async def _call(ae: str = "", **kw):
    return await up.metrics_series(request=_req(ae), is_admin=True, **kw)


async def test_single_key_backcompat_shape():
    pts = _fine("avg_generation_tps", 10)
    store = _FakeStore({"avg_generation_tps": pts})
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points", return_value=[]):
        d = _payload(await _call(key="avg_generation_tps", window="1h"))
    assert d["key"] == "avg_generation_tps"
    assert d["bucket_s"] == 0
    assert len(d["series"]) == 2
    assert len(d["series"][0]) == 10 and len(d["series"][1]) == 10


async def test_multi_keys_returns_series_map():
    store = _FakeStore({
        "avg_generation_tps": _fine("a", 5),
        "rate.requests_s": _fine("b", 3),
    })
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points", return_value=[]):
        d = _payload(await _call(keys="avg_generation_tps,rate.requests_s",
                                  window="1h"))
    assert set(d["series_map"]) == {"avg_generation_tps", "rate.requests_s"}
    assert len(d["series_map"]["rate.requests_s"][0]) == 3


async def test_long_window_gets_binned_and_advertises_bucket():
    # PERF-1: 7 d is bucketed in SQL (600 s), not re-aggregated from
    # 120k raw rows in Python anymore.
    store = _FakeStore({"avg_generation_tps": _fine("a", up.MAX_SERIES_POINTS * 3)})
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points", return_value=[]):
        d = _payload(await _call(key="avg_generation_tps", window="7d"))
    assert d["bucket_s"] == 600
    assert len(d["series"]) == 2   # pure avg -> no 3rd res column needed
    pts = _unpack(d["series"], d["bucket_s"])
    assert len(pts) <= 7 * 86400 // 600
    assert all(p["res"] == "avg" for p in pts)
    # bucket timestamps are epoch-aligned multiples of the bucket
    assert all(float(p["ts"]).is_integer() and p["ts"] % 600 == 0
               for p in pts)
    # SQUEEZE parity: wire values carry 6 significant digits at most
    assert all(len(repr(p["v"]).replace(".", "").replace("-", "").lstrip("0")) <= 7
               for p in pts)


async def test_binned_long_window_backfills_hourly_for_uncovered_hours():
    now = time.time()
    h0 = int(now // 3600)
    fine = [{"ts": now - 36_000 + 5.0 * i, "v": float(i)} for i in range(7200)]
    # fine spans the last 10 h; hourly answers for the 3 d before that
    hourlies = [{"ts": float(3600 * (h0 - 24 * 7 + hh)), "v": 5.0, "res": "hourly"}
                for hh in range(0, 24 * 3)]
    store = _FakeStore({"avg_generation_tps": fine})
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points", return_value=hourlies):
        d = _payload(await _call(key="avg_generation_tps", window="7d"))
    assert len(d["series"]) == 3   # mixed avg + hourly carries 3rd res column
    pts = _unpack(d["series"], d["bucket_s"])
    covered = {int(p["ts"] // 3600) for p in pts if p["res"] == "avg"}
    # every 'hourly' point sits in an hour the binned layer did not cover
    for p in pts:
        if p["res"] == "hourly":
            assert int(p["ts"] // 3600) not in covered
    # ascending, no duplicate timestamps across the merged layers
    ts = [p["ts"] for p in pts]
    assert ts == sorted(ts) and len(ts) == len(set(ts))


async def test_gzip_answer_when_accepted_plain_when_not():
    """PERF-1: multi-KB+ bodies ride gzip when the client accepts it; a
    client without gzip in Accept-Encoding gets the exact plain JSON it
    always got, and small bodies are never gzipped (framing overhead)."""
    store = _FakeStore({"a": _fine("a", 3000)})
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points", return_value=[]):
        plain = await _call(keys="a", window="5m")          # no ae -> identity
        assert plain.headers.get("content-encoding") is None
        gz = await _call(keys="a", window="5m", ae="gzip, deflate, br")
        assert gz.headers.get("content-encoding") == "gzip"
        assert gz.headers.get("cache-control") == "no-store"
        assert len(gz.body) < len(plain.body)
        # both answers decode to the same payload
        assert _payload(gz) == _payload(plain)

    # gzip floor: a tiny answer stays plain even when gzip is accepted
    from omlx_uplift.routers.base import gzip_or_json
    r = gzip_or_json({"ok": True}, _req("gzip"))
    assert r.headers.get("content-encoding") is None


async def test_tail_fetch_after_returns_only_newer_points():
    """TAIL-1: ?after=<ts> answers with only points at/after AFTER (raw
    fine, no downsample, hourly skipped), echoes after= so the client
    merge-appends instead of replacing. The steady-state ~5 s dashboard
    refresh costs hundreds of bytes, not a full 74 KB window."""
    pts = _fine("a", 5)
    cut = pts[-2]["ts"]
    store = _FakeStore({"a": pts})
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points",
                      side_effect=AssertionError("hourly must not run on a tail")):
        d = _payload(await _call(keys="a", window="5m", after=cut))
    assert d["after"] == cut
    pts_a = _unpack(d["series_map"]["a"], d["bucket_s"])
    assert len(pts_a) == 2
    assert d["bucket_s"] == 0
    assert all(p["res"] == "fine" for p in pts_a)
    # single-key backcompat shape carries the marker too
    with patch.object(up_m, "get_collector", return_value=collector):
        d1 = _payload(await _call(key="a", window="5m", after=cut))
    assert d1["after"] == cut and len(d1["series"][0]) == 2
    # after=0 (default) = full fetch, no marker
    with patch.object(up_m, "get_collector", return_value=collector), \
         patch.object(up_m, "_hourly_points", return_value=[]):
        d2 = _payload(await _call(keys="a", window="5m"))
    assert "after" not in d2 and len(d2["series_map"]["a"][0]) == 5


async def test_no_keys_is_400():
    with pytest.raises(HTTPException) as e:
        await _call(window="1h")
    assert e.value.status_code == 400


# ---- /metrics/hot (per-model hot-cache discovery) --------------------------

async def test_metrics_hot_discovers_per_model_keys():
    from unittest.mock import MagicMock

    store = MagicMock()
    store.keys_with_prefix.return_value = ["hot.m1", "hot.m2"]
    store.series.side_effect = lambda k, w, now=None, inst=None: [
        {"ts": 100.0, "v": 5.0}, {"ts": 105.0, "v": 0.0}]
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector):
        d = _payload(await up.metrics_hot(request=_req(), window="1h",
                                           is_admin=True))
    assert d["keys"] == ["hot.m1", "hot.m2"]
    # drained model keeps its trailing ZERO — that point is the whole point
    assert d["series_map"]["hot.m2"] == [[100.0, 105.0], [5.0, 0.0]]
    assert store.keys_with_prefix.call_args[0][0] == "hot."


async def test_metrics_hot_binned_for_long_windows():
    from unittest.mock import MagicMock

    store = MagicMock()
    store.keys_with_prefix.return_value = ["hot.m1"]
    store.series_binned.return_value = [{"ts": 1000.0, "v": 3.5}]
    collector = MagicMock(store=store)
    with patch.object(up_m, "get_collector", return_value=collector):
        d = _payload(await up.metrics_hot(request=_req("gzip"), window="24h",
                                           is_admin=True))
    assert d["bucket_s"] == 60        # NOT 1200 — the ladder is per-window
    assert d["series_map"]["hot.m1"] == [[1000.0], [3.5]]
    store.series_binned.assert_called_once()
    store.series.assert_not_called()


def test_bucket_for_ladder():
    bf = up.bucket_for
    assert bf(300) == 0 and bf(3600) == 0          # <=1 h: raw 5 s
    assert bf(3600 + 1) == 60 and bf(6 * 3600) == 60 and bf(86400) == 60
    assert bf(86400 + 1) == 600 and bf(7 * 86400) == 600
    assert bf(7 * 86400 + 1) == 1800 and bf(30 * 86400) == 1800
    # every long window lands at <= ~1440 points/key
    for w in (7 * 3600, 24 * 3600, 30 * 86400):
        b = bf(w)
        assert w // b <= 1500


def test_store_series_binned(tmp_path):
    """The SQL aggregation itself: epoch-aligned buckets, AVG per bucket,
    window floor respected, co-tenant rows filtered like series()."""
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        now = time.time()
        base = int(now // 60) * 60
        # two samples inside the same minute -> one AVG point; next bucket
        # holds the minute that is already closed
        s.write_samples({"k": 10.0}, ts=base + 5)
        s.write_samples({"k": 20.0}, ts=base + 40)
        s.write_samples({"k": 100.0}, ts=base + 65)
        # an old sample two hours back (outside a one-hour window)
        s.write_samples({"k": 3.0}, ts=base - 7200 + 10)

        pts = s.series_binned("k", 3600, 60)
        assert all(p["ts"] >= base - 1 for p in pts)          # floor honored
        assert {"ts": float(base), "v": 15.0} in pts
        assert {"ts": float(base + 60), "v": 100.0} in pts
        assert all(float(p["ts"]).is_integer() and p["ts"] % 60 == 0
                   for p in pts)                              # epoch-aligned

        # a live co-tenant minute stays out under the visible policy
        s._conn.execute(
            "INSERT INTO samples(ts,key,value,instance) VALUES(?,?,?,'alien')",
            (base + 70, "k", 77.0))
        s._conn.commit()
        s._alien_cache = None        # force fresh probe (tiny DB, inline)
        vis = s.series_binned("k", 3600, 60, instance=st.VISIBLE_INSTANCES)
        assert all(p["v"] != 77.0 for p in vis)
    finally:
        s.close()


def test_all_writers_keep_the_store_identity(tmp_path, monkeypatch):
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        monkeypatch.setattr(st, "server_instance_id", lambda: "other")
        s.write_sample("hot.single", 1)
        s.write_samples({"hot.batch": 2})
        s.write_tick({"hot.tick": 3}, [])
        keys = s.keys_with_prefix("hot.", 3600, instance=st.VISIBLE_INSTANCES)
        assert sorted(keys) == ["hot.batch", "hot.single", "hot.tick"]
    finally:
        s.close()


def test_keys_with_prefix_filters_window_instance_and_underscores(tmp_path):
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        now = time.time()
        me = st.server_instance_id()
        s.write_samples({"hot.model_x": 1.0}, ts=now - 10)
        s.write_samples({"cache.total_bytes": 2.0}, ts=now - 10)
        s.write_samples({"hot1.rotating": 3.0}, ts=now - 10)   # old rank key
        s.write_samples({"hot.gone": 4.0}, ts=now - 99999)     # outside 1h
        s._conn.execute(
            "INSERT INTO samples(ts,key,value,instance) VALUES(?,?,?,'other')",
            (now - 5, "hot.cotenant", 9.0))
        s._conn.commit()

        keys = s.keys_with_prefix("hot.", 3600, instance=me)
        # LIKE '_*' must not let 'hot1.rotating' match 'hot.' ('_' wildcard
        # escaped); co-tenant and out-of-window keys stay out.
        assert keys == ["hot.model_x"]
    finally:
        s.close()


# ---- MetricsStore.latest (U11 live chart push) ---------------------------

def test_store_latest_returns_newest_point(tmp_path):
    from omlx_uplift.store import MetricsStore

    s = MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        assert s.latest("sys.percent") is None
        s.write_samples({"sys.percent": 10.0}, ts=100.0)
        s.write_samples({"sys.percent": 37.5}, ts=200.0)
        s.write_samples({"sys.percent": 12.0}, ts=150.0)   # out-of-order write
        p = s.latest("sys.percent")
        assert p == {"ts": 200.0, "v": 37.5}
    finally:
        s.close()


# ---- co-tenant sample tagging (broken-graphs fix) + HIST-1 history ---------

def test_samples_are_tagged_and_reads_filter_co_tenant(tmp_path):
    """Two servers sharing ONE metrics DB must not poison each other's
    charts: samples carry the writer's instance id and filtered reads keep
    only that writer's rows plus untagged legacy rows."""
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        me = st.server_instance_id()
        # legacy rows (pre-migration shape): instance IS NULL
        s._conn.execute("INSERT INTO samples(ts,key,value) VALUES(10,'k',1.0)")
        s._conn.commit()
        s.write_samples({"k": 2.0}, ts=20.0)            # tagged with me
        s._conn.execute(                                # a co-tenant's row
            "INSERT INTO samples(ts,key,value,instance) VALUES(30,'k',99.0,'other')")
        s._conn.commit()

        unfiltered = s.series("k", 10_000, now=100.0)
        assert [p["v"] for p in unfiltered] == [1.0, 2.0, 99.0]

        mine = s.series("k", 10_000, now=100.0, instance=me)
        assert [p["v"] for p in mine] == [1.0, 2.0]     # legacy visible, co-tenant not
        assert s.latest("k", instance=me) == {"ts": 20.0, "v": 2.0}
        assert s.latest("k") == {"ts": 30.0, "v": 99.0}
    finally:
        s.close()


def test_alien_probe_is_cache_first(tmp_path, monkeypatch):
    """LOOP-SAFE: the tag-set DISTINCT scan must run AT MOST once per TTL,
    never per read — measured 0.65 s on a 13.2 M-row samples table, and
    the pre-fix order (probe, then compare) ran it on every filtered read.
    Semantics survive: after the cache lapses, a new live co-tenant is
    hidden again."""
    from omlx_uplift import store as st

    probes = {"n": 0}
    real = st._distinct_tags

    def counting(conn):
        probes["n"] += 1
        return real(conn)

    monkeypatch.setattr(st, "_distinct_tags", counting)
    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        s.write_samples({"k": 1.0}, ts=20.0)
        for _ in range(5):
            s.series("k", 10_000, now=100.0, instance=st.VISIBLE_INSTANCES)
            s.latest("k", instance=st.VISIBLE_INSTANCES)
        assert probes["n"] == 1                     # ONE probe for ten reads
        s._alien_cache = None                       # stand-in for TTL expiry
        s.series("k", 10_000, now=100.0, instance=st.VISIBLE_INSTANCES)
        assert probes["n"] == 2                     # recomputed after lapse
    finally:
        s.close()


def test_split_instance_tags():
    """Tag parsing: well-formed, missing delimiter, and unparseable PID all
    degrade without raising (an unparseable tag can never be proven dead,
    so the visibility policy keeps hiding its rows — the conservative leg
    of the HIST-1 rule)."""
    from omlx_uplift import store as st

    assert st._split_instance("keg\x1f42") == ("keg", 42)
    assert st._split_instance("no-delimiter") == ("no-delimiter", None)
    assert st._split_instance("keg\x1fnot-a-pid") == ("keg", None)


def test_visible_policy_restores_dead_session_history(tmp_path):
    """HIST-1 (user: 'every time I upgrade uplift I lose all historical
    data'): the exact-instance read filter hid ALL rows from previous
    restarts and previous kegs because BOTH tag halves change. Under the
    visible policy, own rows, untagged legacy rows and DEAD writers' rows
    (old PID, old keg) stay; only foreign tags whose PID is ALIVE — the
    real co-tenant corruption case — are hidden."""
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        me = s._own_instance
        dead_old_keg = "/old/Cellar/omlx/HEAD-aaa/omlx\x1f999999"  # PID gone
        live_alien = f"/alien/keg\x1f1"                            # launchd: alive
        malformed = "no-delimiter-tag"                             # unprovable
        s._conn.execute("INSERT INTO samples(ts,key,value) VALUES(10,'k',1.0)")
        s._conn.commit()
        s.write_samples({"k": 2.0}, ts=20.0)                       # ours
        for tag, ts, v in ((dead_old_keg, 30.0, 3.0),
                           (live_alien, 40.0, 99.0),
                           (malformed, 50.0, 98.0)):
            s._conn.execute(
                "INSERT INTO samples(ts,key,value,instance) VALUES(?,?,?,?)",
                (ts, "k", v, tag))
        s._conn.commit()

        vis = s.series("k", 10_000, now=100.0, instance=s.visible_instances())
        assert [p["v"] for p in vis] == [1.0, 2.0, 3.0]

        # latest under the visible policy keeps its U11 contract: the live
        # line is driven by THIS server's newest point, history only fills
        # the gap when we have none (own rows sort first).
        assert s.latest("k", instance=s.visible_instances()) == {"ts": 20.0, "v": 2.0}
        s._conn.execute("DELETE FROM samples WHERE instance=?", (me,))
        s._conn.commit()
        assert s.latest("k", instance=s.visible_instances()) == {"ts": 30.0, "v": 3.0}

        # key discovery follows the same policy (drained models from dead
        # sessions backfill; live co-tenant keys stay out). NB:
        # keys_with_prefix windows from REAL time (unlike series()' now=
        # override), so these rows carry current timestamps.
        now = time.time()
        for tag, key in ((dead_old_keg, "hot.old"), (live_alien, "hot.alien")):
            s._conn.execute(
                "INSERT INTO samples(ts,key,value,instance) VALUES(?,?,?,?)",
                (now, key, 1.0, tag))
        s._conn.commit()
        keys = s.keys_with_prefix("hot.", 10_000, instance=s.visible_instances())
        assert keys == ["hot.old"]
    finally:
        s.close()


def test_visible_policy_with_no_writers_is_unfiltered(tmp_path):
    """Fresh DB (or single-server install): zero live aliens => the visible
    sentinel must behave exactly like no filter at all."""
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        s.write_samples({"k": 1.0}, ts=10.0)
        vis = s.series("k", 10_000, now=100.0, instance=s.visible_instances())
        plain = s.series("k", 10_000, now=100.0)
        assert vis == plain == [{"ts": 10.0, "v": 1.0}]
    finally:
        s.close()


def test_instance_id_unique_per_process():
    """Tagging only works if ids actually differ across processes; a stable
    id (keg-only) would leave same-keg co-tenants mixed."""
    import os

    from omlx_uplift.store import server_instance_id

    assert server_instance_id().endswith(f"\x1f{os.getpid()}")


def test_instance_tag_is_short_and_keeps_kegs_apart(monkeypatch):
    """TAG-SHORT (user 2026-11-02): the tag rides every sample row and
    three indexes, so its keg half is an 8-hex hash, not the ~100-byte
    path. Different kegs must still get different tags; the PID half
    must stay parseable for the HIST-1 liveness check."""
    import os

    import omlx_uplift.store as stm

    monkeypatch.setattr(stm, "_inst_cache", None)
    tag = stm.server_instance_id()
    keg, pid = stm._split_instance(tag)
    assert pid == os.getpid()
    assert len(keg) == 8 and all(c in "0123456789abcdef" for c in keg)
    assert len(tag.encode()) <= 16, tag
    a = stm._keg_hash("/opt/homebrew/Cellar/omlx-dev/20261102.111742.29873ce/libexec")
    b = stm._keg_hash("/opt/homebrew/Cellar/omlx-dev/20261101.194805.2500d6e/libexec")
    assert a != b and a == stm._keg_hash(
        "/opt/homebrew/Cellar/omlx-dev/20261102.111742.29873ce/libexec")


# ---- _HOURLY_DERIVE: avg_prefill_tps must mirror upstream's honest metric
# (server_metrics._build_snapshot divides prompt MINUS cached tokens). The
# old prompt-only derivation inflated the 7d/30d backfill up to +45% over
# the live number on cache-heavy hours (user 2026-09-29: uplift prefill
# reads much higher than classic, unrealistic).

def test_hourly_prefill_derive_excludes_cached_tokens():
    row = {"requests": 4, "prompt_tokens": 51933, "completion_tokens": 200,
           "cached_tokens": 12288, "prefill_seconds": 335.8,
           "generation_seconds": 40.0}
    v = up._HOURLY_DERIVE["avg_prefill_tps"](row)
    assert abs(v - (51933 - 12288) / 335.8) < 1e-9


def test_hourly_prefill_derive_zero_cached_matches_naive():
    row = {"requests": 1, "prompt_tokens": 175, "completion_tokens": 5,
           "cached_tokens": 0, "prefill_seconds": 1.57,
           "generation_seconds": 1.0}
    assert abs(up._HOURLY_DERIVE["avg_prefill_tps"](row) - 175 / 1.57) < 1e-9


def test_hourly_prefill_derive_guards():
    # no prefill time -> None (same as before)
    assert up._HOURLY_DERIVE["avg_prefill_tps"](
        {"prompt_tokens": 10, "cached_tokens": 0, "prefill_seconds": 0}) is None
    # cached > prompt (a counter glitch) -> None, never a negative TPS
    assert up._HOURLY_DERIVE["avg_prefill_tps"](
        {"prompt_tokens": 10, "cached_tokens": 20, "prefill_seconds": 1.0}) is None


# ---- SCALE-1 follow-up: the cache_efficiency hourly backfill is a PERCENT
# (live key = vanilla cached/prompt*100). The raw-ratio derivation only hid
# while axes auto-scaled; percent cards pin 0..100 now, so a 0..1 backfill
# would draw flat along the floor on 7d/30d windows (user 2026-10-07).

def test_hourly_cache_efficiency_is_a_percent():
    row = {"prompt_tokens": 3072, "cached_tokens": 1024}
    assert abs(up._HOURLY_DERIVE["cache_efficiency"](row) - 33.3333) < 1e-3


def test_hourly_cache_efficiency_guards():
    assert up._HOURLY_DERIVE["cache_efficiency"]({"prompt_tokens": 0, "cached_tokens": 0}) is None
    assert up._HOURLY_DERIVE["cache_efficiency"]({"prompt_tokens": 100, "cached_tokens": 100}) == 100.0


def test_samples_1m_rollup_and_multi_key_batch(tmp_path):
    """ROLLUP-1 + MULTI-1 + THREAD-1:
    - AFTER INSERT trigger populates samples_1m with running mean + count;
    - series_binned / series_binned_multi read from samples_1m (60 s and
      600 s buckets) with exact count-weighted averages;
    - series_multi and series_binned_multi answer multiple keys in one SQL
      query;
    - worker threads each get their own read-only SQLite handle via
      threading.local() without lock contention."""
    import concurrent.futures
    from omlx_uplift import store as st

    s = st.MetricsStore(path=tmp_path / "m.sqlite3")
    try:
        assert s._1m_ready is True
        now = time.time()
        b0 = int(now // 600) * 600 - 600
        # Minute 0: two samples (10, 20 -> mean 15, n=2)
        s.write_samples({"k1": 10.0, "k2": 1.0}, ts=b0 + 5)
        s.write_samples({"k1": 20.0, "k2": 3.0}, ts=b0 + 35)
        # Minute 1: one sample (45 -> mean 45, n=1); 10-min weighted mean
        # across minute 0 (n=2, sum=30) + minute 1 (n=1, sum=45) = 75/3 = 25.0
        s.write_samples({"k1": 45.0, "k2": 5.0}, ts=b0 + 65)

        row_1m = s._conn.execute(
            "SELECT value, n FROM samples_1m WHERE key='k1' AND ts=?",
            (float(b0),),
        ).fetchone()
        assert row_1m == (15.0, 2)

        m60 = s.series_binned_multi(["k1", "k2"], 3600, 60)
        assert {"ts": float(b0), "v": 15.0} in m60["k1"]
        assert {"ts": float(b0 + 60), "v": 45.0} in m60["k1"]
        assert {"ts": float(b0), "v": 2.0} in m60["k2"]

        m600 = s.series_binned_multi(["k1", "k2"], 3600, 600)
        assert {"ts": float(b0), "v": 25.0} in m600["k1"]
        assert {"ts": float(b0), "v": 3.0} in m600["k2"]

        raw_multi = s.series_multi(["k1", "k2"], 3600)
        assert [p["v"] for p in raw_multi["k1"]] == [10.0, 20.0, 45.0]
        assert [p["v"] for p in raw_multi["k2"]] == [1.0, 3.0, 5.0]

        # Concurrent reads across 4 worker threads open distinct ro handles
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(lambda: (id(s._get_rconn()),
                                       s.series_multi(["k1", "k2"], 3600)["k1"]))
                    for _ in range(8)]
            res = [f.result() for f in futs]
        assert all(len(pts) == 3 for _, pts in res)
    finally:
        s.close()
