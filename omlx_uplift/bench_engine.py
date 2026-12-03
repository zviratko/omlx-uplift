"""REPL-1: native throughput bench — in-process reuse of classic's engine.

NAT-2 froze the component choice; the card's question here was reuse-vs-
copy. VERDICT: REUSE — no copy needed (facts from the installed dev-keg
module, omlx/admin/benchmark.py):

- Everything the classic routes use is module-level public API:
  BenchmarkRequest, create_run, get_run, get_active_run, cleanup_old_runs,
  run_benchmark(run, engine_pool). The BenchmarkRun object itself carries
  the SSE delivery model (append-only `events` under `cond` + `terminal`),
  so replay-after-reconnect and multi-tab attach need ZERO ported logic —
  classic's own route only reads those fields (its
  test_benchmark_sse_replay.py pins that model upstream; we reuse the
  loop shape verbatim in event_stream()).
- The only route-level logic we own is the contention policy (409 trio),
  model validation and the auth gate — importing classic's route
  FUNCTIONS instead would drag their Depends(require_admin) along.
- Community upload is AUTO in classic (run_benchmark → _upload_to_omlx_ai
  on every completed standard-local run; no settings gate exists there).
  The card demands 'upload must remain opt-in and skippable', so our
  wrapper defaults to SKIP and only runs classic's unmodified upload path
  when the caller passes upload:true. Implementation = module-attribute
  swap of B._upload_to_omlx_ai RESTORED in finally: safe to scope because
  throughput runs are 1-at-a-time ACROSS both paths (classic's start checks
  the same get_active_run registry this module writes to, and since #4918
  classic_busy() adds classic's queue to that claim - see classic_busy()),
  and the classic source file stays untouched. External-endpoint runs never
  upload — classic's own rule (benchmark.py:2285), we do not override it.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator, Optional

logger = logging.getLogger("omlx_uplift.bench")


def _engine():
    """Lazy import: this module must stay importable without omlx (CI)."""
    from omlx.admin import benchmark as B
    return B


def request_model():
    return _engine().BenchmarkRequest


def _cache_seam():
    """Capability probe for vanilla's runtime cache switch (the exact
    function omlx/admin/routes.py update_global_settings uses on
    cache_changed). Older/patched kegs may not carry it."""
    from omlx.admin.routes import _apply_cache_settings_runtime
    return _apply_cache_settings_runtime


def _restore_snapshot(gs, snap) -> None:
    gs.cache.hot_cache_only, gs.cache.hot_cache_max_size = snap


def _seam_kwargs(seam, gs) -> dict:
    """Keywords for one seam call, cut to the signature THIS server ships.

    Upstream 28f50bb dropped the ssd_cache_dir / ssd_cache_max_size
    parameters: the runtime cache switch now reads the directory and the
    limit out of global_settings itself, so the only arguments left are
    enabled / global_settings / hot_cache_max_size. Sending a dropped
    keyword is not ignored — it raises TypeError and the whole benchmark
    start fails with 409, which is what this adapter exists to prevent.

    Signature probe, never a version string (same doctrine as
    decision_engine.forced_capability): one adapter covers the old keg and
    the new one, and the optional keys join the call only while the seam
    still asks for them.
    """
    import inspect

    try:
        params = inspect.signature(seam).parameters
    except (TypeError, ValueError) as e:      # builtins, C functions
        raise Conflict(
            "Could not toggle caches for the benchmark: the server's cache "
            f"switch has an unreadable signature ({e.__class__.__name__}).") from e
    var_kw = any(p.kind is p.VAR_KEYWORD for p in params.values())
    wanted = {"enabled": None, "global_settings": gs,
              "hot_cache_max_size": gs.cache.hot_cache_max_size}
    for legacy in ("ssd_cache_dir", "ssd_cache_max_size"):
        if legacy in params:                  # pre-28f50bb keg
            wanted[legacy] = None
    sent = {k: v for k, v in wanted.items() if var_kw or k in params}
    required = [p.name for p in params.values()
                if p.default is p.empty and p.kind in
                (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)]
    missing = [n for n in required if n not in sent]
    if missing:
        raise Conflict(
            "Could not toggle caches for the benchmark: this server's cache "
            f"switch needs {', '.join(missing)}, which this build cannot "
            "supply — the cache-off options need an uplift update.")
    return sent


async def _enable_cache_off(no_hot_cache: bool, no_ssd_cache: bool):
    """Write the temporary cache config and return (restore, flags).

    Facts from the installed keg (omlx/admin/routes.py):
    - cache.hot_cache_only=True is vanilla 'Hot Cache Only': no SSD
      writes, no writer thread  ->  no_ssd_cache.
    - cache.hot_cache_max_size='0' is vanilla 'hot cache disabled'
      ->  no_hot_cache.
    - cache.enabled is not touched.
    The seam syncs pool._scheduler_config and unloads loaded engines, so
    every model loaded AFTER this point (the bench's) uses the temp
    config. IN-MEMORY ONLY: settings.json is never written — we mutate
    the live global_settings object and restore it in _runner's finally.
    The call mirrors the admin route's cache_changed branch: enabled stays
    None (cache.enabled is never ours to change), the hot size rides the
    live string, and _seam_kwargs trims the argument list to what the
    installed seam actually accepts."""
    try:
        seam = _cache_seam()
    except ImportError as e:
        raise BadInput(
            "This server build cannot toggle the prefix caches for "
            f"benchmarks ({e.__class__.__name__}: {e}).") from e
    # same server-state access pattern as embed_engine/context_engine
    # (routers/base.global_settings() reads this exact attribute)
    from omlx.server import _server_state
    gs = getattr(_server_state, "global_settings", None)
    if gs is None or getattr(gs, "cache", None) is None:
        raise BadInput("Global settings are not available: cannot toggle "
                       "the prefix caches for this benchmark.")
    snap = (gs.cache.hot_cache_only, gs.cache.hot_cache_max_size)
    if no_ssd_cache:
        gs.cache.hot_cache_only = True
    if no_hot_cache:
        gs.cache.hot_cache_max_size = "0"

    async def _apply():
        return await seam(**_seam_kwargs(seam, gs))

    try:
        ok, msg = await _apply()
    except Exception as e:
        _restore_snapshot(gs, snap)
        raise Conflict("Could not toggle caches for the benchmark: "
                       f"{e.__class__.__name__}: {e}") from e
    if not ok:
        _restore_snapshot(gs, snap)
        raise Conflict(f"Could not toggle caches for the benchmark: {msg}")

    async def restore():
        _restore_snapshot(gs, snap)
        ok2, msg2 = await _apply()   # seam re-reads the restored fields
        if not ok2:
            logger.warning(f"uplift bench cache restore incomplete: {msg2}")

    flags = (["hot"] if no_hot_cache else []) + (["ssd"] if no_ssd_cache else [])
    return restore, flags


async def _lift_concurrency(pool, batch_sizes):
    """Temporarily raise the server's concurrent-request admission cap.

    The batch test submits `batch_size` requests at once, but the
    scheduler admits only `scheduler.max_concurrent_requests` at a time
    (vanilla default 8, user-settable on the System page), so a batch
    wider than the cap QUEUES instead of overlapping - the run measures
    the cap, not the requested parallelism (user bug report 2026-11-16).
    The lift RAISES the live value to max(batch_sizes) for the run
    window through the same pair of seams the admin settings route uses:
    the live `global_settings.scheduler.max_concurrent_requests` write
    (future engines derive their config from it) plus
    `pool.apply_max_concurrent_requests` (loaded engines, the pool
    template, and the live decode cap). IN-MEMORY ONLY: settings.json is
    never written; the snapshot is restored in _runner's finally.

    RAISE only: a batch of 4 on a server capped at 8 keeps the 8 - the
    user's own ceiling is never demoted. No-op (None, None) when there
    are no batch tests, the cap is already wide enough, or this build
    exposes no server settings to read (measurement then runs under the
    server's own limits, exactly the prefill probe's pin philosophy).
    When a lift IS needed but the pool has no live-apply seam, refuse:
    a silently capped batch row is the bug this function exists to kill.
    """
    if not batch_sizes:
        return None, None
    needed = max(int(b) for b in batch_sizes)
    try:
        from omlx.server import _server_state
    except ImportError:
        logger.debug("uplift bench: no server settings access; concurrency "
                     "cap left as configured")
        return None, None
    gs = getattr(_server_state, "global_settings", None)
    sched = getattr(gs, "scheduler", None) if gs is not None else None
    current = getattr(sched, "max_concurrent_requests", None)
    if not isinstance(current, int) or isinstance(current, bool) \
            or current >= needed:
        return None, None
    apply = getattr(pool, "apply_max_concurrent_requests", None)
    if apply is None:
        raise BadInput(
            f"The batch test needs {needed} concurrent requests but this "
            f"server cannot raise its limit of {current} for the run - the "
            "row would measure the limit, not the batch size. Update the "
            "server, or set the Concurrent Requests limit to at least "
            f"{needed}.")
    gs.scheduler.max_concurrent_requests = needed
    try:
        await apply(needed)
    except Exception as e:
        gs.scheduler.max_concurrent_requests = current
        raise Conflict("Could not raise the concurrent-request limit for "
                       f"the benchmark: {e.__class__.__name__}: {e}") from e

    async def restore():
        # Keep a cap the user changed during the run (upstream
        # _restore_concurrency semantics): once the live value is no longer
        # what WE lifted it to, someone else owns it - writing the pre-run
        # snapshot back would silently undo their save until a restart.
        if gs.scheduler.max_concurrent_requests != needed:
            logger.info("uplift bench concurrency lift: the cap changed "
                        "during the run; keeping the new value")
            return
        gs.scheduler.max_concurrent_requests = current
        try:
            await apply(current)   # back to the user's own ceiling
        except Exception as e:
            logger.warning(f"uplift bench concurrency restore failed: {e}")

    return restore, {"from": current, "to": needed}


async def _finalize_restore(restore, what: str = "cache") -> None:
    """Run a temporary-setting restore (cache or concurrency) so it
    completes EVEN inside a cancelled run
    task. asyncio delivers one CancelledError per cancel() request, and a
    bench task can be cancelled again while its finally is executing
    (double-click cancel, wait_for teardown) — a bare await could die
    mid-restore and leave the temp config live. Pattern: restore runs as
    its own shielded task; every CancelledError that lands while it is
    still running is absorbed and we re-await until it settles.
    Best-effort: failures are logged, never raised into the run."""
    task = asyncio.ensure_future(restore())
    while True:
        try:
            await asyncio.shield(task)
            return
        except asyncio.CancelledError:
            if task.done():
                break                  # settled; inspect below
            continue                   # keep waiting: config must not stay temp
        except Exception as e:
            logger.warning(f"uplift bench {what} restore failed: {e}")
            return
    if not task.cancelled() and task.exception() is not None:
        logger.warning(f"uplift bench {what} restore failed: {task.exception()}")


class Conflict(Exception):
    pass


class NotFound(Exception):
    pass


class BadInput(Exception):
    pass


class NotRunning(Exception):
    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


# --------------------------------------------------------------------------
# lifecycle
# --------------------------------------------------------------------------

async def start(body: dict, pool: Any, *, upload: bool = False,
                no_hot_cache: bool = False,
                no_ssd_cache: bool = False) -> dict:
    """Validate + launch one throughput run. Mirrors classic's route
    contract: 409 contention (bench/context/ANE), 404 unknown model,
    400 invalid request. No awaits between the active-run checks and
    create_run — the single event loop makes the claim atomic, and
    classic's start checks the same registry, so the 1-at-a-time rule
    holds across the classic and native paths together.

    no_hot_cache / no_ssd_cache: temporary IN-MEMORY prefix-cache off
    switches around this run (see _enable_cache_off); never persisted,
    restored in _runner's finally — including under cancellation.

    Local batch tests additionally get a temporary concurrency lift: the
    server's max_concurrent_requests admission cap is raised to the
    widest batch size for the run window and restored at the end (see
    _lift_concurrency). No flag, no body key - the panel's batch sizes
    are the promise, the cap must never silently shrink them."""
    B = _engine()

    active = B.get_active_run()
    if active is not None:
        raise Conflict(
            "A throughput benchmark is already running "
            f"(bench_id={active.bench_id}, model_id={active.request.model_id}).")
    # SYNC-1 run 39 (upstream f8f165bc #4918): classic can hold runs in its own
    # queue and launch them from the finishing run's task, so the active check
    # above is no longer the whole story. bench_queue._busy_throughput() keeps
    # the pump off this window; this is the race backstop, and a Conflict is
    # retried by the pump exactly like the other contention guards.
    if classic_busy():
        raise Conflict("Throughput benchmarks are waiting in the queue.")
    try:
        from omlx.admin import context_benchmark as CTX
        if CTX.get_active_run() is not None:
            raise Conflict("A context benchmark is already running.")
    except ImportError:  # keg layout without the module: no contention to check
        pass
    try:
        from omlx.admin import ane_tuning as ANE
        if ANE.get_active_run() is not None:
            raise Conflict("ANE tuning is already running.")
    except ImportError:
        pass

    try:
        bench_request = B.BenchmarkRequest(**body)
    except Exception as e:
        raise BadInput(str(e)) from e

    if bench_request.external is None:
        entry = pool.get_entry(bench_request.model_id)
        if entry is None:
            raise NotFound(f"Model not found: {bench_request.model_id}")
        if entry.model_type not in ("llm", "vlm", None):
            raise BadInput(
                f"Model {bench_request.model_id} is not a supported model "
                f"(type: {entry.model_type})")
        # SYNC-1 run 46 (upstream 364dfd7d #5851): classic refuses a cluster
        # deployment up front - the throughput bench measures THIS Mac, and a
        # model served across machines has no single-Mac number. Same 400
        # contract, same message, so both surfaces reject alike.
        deployment = getattr(pool, "_distributed_deployment_for_entry", None)
        if deployment is not None and deployment(entry) is not None:
            raise BadInput(
                f"Model {bench_request.model_id} is a cluster deployment; "
                "the throughput benchmark runs only on models served by "
                "this Mac.")

    if (no_hot_cache or no_ssd_cache) and bench_request.external is not None:
        # synchronous validation — nothing reserved yet at this point
        raise BadInput("Cache-off options apply to local models only.")

    B.cleanup_old_runs()
    # CLAIM FIRST: create_run registers with status 'running', which is
    # exactly what get_active_run() above checks — the original 'no awaits
    # between the active-run checks and create_run' atomicity rule holds.
    # The cache-off apply then runs INSIDE the claim: it awaits (it unloads
    # engines), so it must never happen before the claim or a concurrent
    # start could pass the active checks and double-launch. Task creation
    # happens only after the apply succeeded, so the bench's model load
    # still sees the temp config.
    run = B.create_run(bench_request)
    cache_restore = None
    cache_off: list[str] = []
    concurrency_restore = None
    concurrency_lift = None
    try:
        if no_hot_cache or no_ssd_cache:
            cache_restore, cache_off = await _enable_cache_off(
                no_hot_cache, no_ssd_cache)
            run._uplift_cache_off = cache_off
            logger.info(
                "uplift bench cache-off mode: "
                f"hot={'off' if no_hot_cache else 'on'} "
                f"ssd={'off' if no_ssd_cache else 'on'} (restored at run end)")
        if bench_request.external is None:
            # local batch tests only: an external run's parallelism belongs
            # to the remote server, never ours to lift
            concurrency_restore, concurrency_lift = await _lift_concurrency(
                pool, bench_request.batch_sizes)
            if concurrency_lift is not None:
                run._uplift_concurrency_lift = concurrency_lift
                logger.info(
                    "uplift bench concurrency lift: "
                    f"{concurrency_lift['from']} -> {concurrency_lift['to']} "
                    "(restored at run end)")
        upload_allowed = upload and bench_request.external is None
        run.task = asyncio.create_task(
            _runner(run, pool, upload_allowed, cache_restore,
                    concurrency_restore))
    except BaseException as e:
        if run.task is None:
            # a claimed run whose task never launched would sit
            # status='running' forever and block every later bench —
            # put it terminal here (no consumer knows the id; no event)
            run.status = "error"
            run.error_message = str(e)
            run.terminal = True
        # toggled ON but the run never launched: nothing exists whose
        # finally could restore, so put the config back right here.
        for undo in (cache_restore, concurrency_restore):
            if undo is not None:
                try:
                    await undo()
                except Exception as rerr:
                    logger.warning(f"uplift bench restore failed: {rerr}")
        raise
    # U64: persistent history — snapshot when the run task settles, even
    # if the browser tab closed before the result was ever polled
    from . import bench_history
    run.task.add_done_callback(
        lambda _t: bench_history.capture_run(run))
    total_tests = len(bench_request.prompt_lengths) + len(bench_request.batch_sizes) * 2
    logger.info(
        f"uplift native bench started: {run.bench_id} model={bench_request.model_id} "
        f"tests={total_tests} upload={'on' if upload_allowed else 'off'}")
    return {"bench_id": run.bench_id, "status": "started",
            "total_tests": total_tests, "upload": upload_allowed}


async def _runner(run, pool: Any, upload_allowed: bool,
                  cache_restore=None, concurrency_restore=None) -> None:
    B = _engine()
    try:
        if upload_allowed:
            await B.run_benchmark(run, pool)
            return
        # opt-out: neutralize the auto-upload for THIS run window only, then
        # restore the module attribute (classic path untouched afterwards).
        orig = B._upload_to_omlx_ai

        async def _skipped(run_arg, _pool_arg):
            run_arg.upload_state["phase"] = "skipped"
            run_arg.upload_state["skipped_reason"] = "uplift_opt_out"
            await B._send_event(run_arg, {
                "type": "upload_skipped",
                "reason": "uplift_opt_out",
                "features": list(getattr(run_arg, "feature_flags", [])),
            })

        B._upload_to_omlx_ai = _skipped
        try:
            await B.run_benchmark(run, pool)
        finally:
            B._upload_to_omlx_ai = orig
        # belt & braces: guarantee a terminal event exists even if the engine
        # died outside classic's covered try-blocks (pre-try raise)
        if not run.terminal:
            await B._send_event(run, {"type": "error",
                                      "message": "benchmark ended without terminal event"})
    finally:
        # temporary windows: the snapshots must go back whether the run
        # completed, failed or was cancelled (shielded awaits — see
        # _finalize_restore for why a bare await is not enough)
        if cache_restore is not None:
            await _finalize_restore(cache_restore, "cache")
        if concurrency_restore is not None:
            await _finalize_restore(concurrency_restore, "concurrency")


# --------------------------------------------------------------------------
# read/control surface (classic route contract shapes)
# --------------------------------------------------------------------------

def classic_busy() -> bool:
    """True while classic owns the throughput slot, in either sense.

    SYNC-1 run 39 (upstream f8f165bc #4918): classic grew a queue. A start
    that arrives while a run is active is parked in `_queue` and launched by
    the FINISHING run's own `run_queue` task. That opens a window where
    `get_active_run()` already reads None (the run flipped to done, uploads
    still streaming) while a parked run is certain to start. Classic's own
    route guards it with `queue_busy()` alongside the active check, and the
    same two signals guard Uplift's pump: claiming the slot on the active
    check alone would run two throughput benches on one engine, and would
    break the 1-at-a-time assumption that scopes the `_upload_to_omlx_ai`
    swap in start() (see this module's header).

    An engine older than #4918 has no `queue_busy`; it owns nothing beyond
    the active run, so the answer degrades to the active check.
    """
    B = _engine()
    if B.get_active_run() is not None:
        return True
    probe = getattr(B, "queue_busy", None)
    if probe is None:
        return False
    return bool(probe())


def active_summary() -> dict:
    B = _engine()
    run = B.get_active_run()
    if run is None:
        return {"running": False, "bench_id": None, "model_id": None,
                "context_profile": None}
    return {
        "running": True,
        "bench_id": run.bench_id,
        "model_id": run.request.model_id,
        "context_profile": run.request.context_profile.value,
        "force_lm_engine": run.request.force_lm_engine,
        # cache-off window active for this run ([] when not)
        "cache_off": list(getattr(run, "_uplift_cache_off", [])),
        # concurrency lift active for this run (null when the cap already
        # covered the widest batch or no batch tests ran)
        "concurrency_lift": getattr(run, "_uplift_concurrency_lift", None),
        # classic parity: never expose base_url/api_key — model_id already
        # carries the external model name.
        "external": run.request.external is not None,
    }


def get(bench_id: str):
    return _engine().get_run(bench_id)


async def cancel(run) -> dict:
    if run.status != "running":
        raise NotRunning(run.status)
    if run.task and not run.task.done():
        run.task.cancel()
    return {"status": "cancelled", "bench_id": run.bench_id}


def results_payload(run) -> dict:
    return {
        "bench_id": run.bench_id,
        "status": run.status,
        "context_profile": run.request.context_profile.value,
        "results": run.results,
        "error": run.error_message if run.error_message else None,
        "upload_state": run.upload_state,
    }


async def event_stream(run, *, keepalive_s: float = 60.0) -> AsyncIterator[str]:
    """Replay-then-attach SSE generator reading only the classic run
    object's documented fields — the delivery model pinned upstream by
    test_benchmark_sse_replay.py (terminal events: upload_done /
    upload_skipped / error; `done` only marks tests→upload boundary)."""
    seen = 0
    try:
        while True:
            async with run.cond:
                while seen >= len(run.events) and not run.terminal:
                    # NOT wait_for: on 3.11 its child task can outlive a
                    # client disconnect and leave run.cond unbalanced
                    # (rationale pinned in classic routes.py).
                    try:
                        async with asyncio.timeout(keepalive_s):
                            await run.cond.wait()
                    except TimeoutError:
                        break
                new = list(run.events[seen:])
                seen = len(run.events)
                done = run.terminal
            for ev in new:
                yield f"data: {json.dumps(ev)}\n\n"
            if not new and not done:
                yield ": keepalive\n\n"
            if done:
                break
    except asyncio.CancelledError:
        pass
