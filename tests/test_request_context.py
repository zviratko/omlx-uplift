"""Attribution is request-local, never inferred from the last active model."""
import asyncio
from ipaddress import IPv6Address
from types import SimpleNamespace

import pytest

from omlx_uplift.request_log import RequestTracker


async def test_concurrent_peers_and_aliases_do_not_cross_requests():
    from omlx_uplift import request_context as ctx

    manager = SimpleNamespace(get_model_id_for_alias=lambda a: "m" if a in {"blue", "green"} else None)
    server = SimpleNamespace(_serving_model_id=lambda lease, requested_model: lease,
                             _server_state=SimpleNamespace(settings_manager=manager))
    ctx.observe_model(server)
    wrapped = server._serving_model_id
    ctx.observe_model(server)
    assert server._serving_model_id is wrapped
    tracker = RequestTracker()

    async def endpoint(scope, receive, send):
        rid = scope["rid"]
        assert server._serving_model_id("m", rid) == "m"
        await asyncio.sleep(0)
        tracker.note_birth(rid, "m", None)
        tracker.note_finalize(rid, "m", {"has_output": True, "output_text": "ok"})

    app = ctx.InferenceContext(endpoint)

    async def post(rid, address):
        await app({"type": "http", "method": "POST", "path": "/v1/chat/completions",
                   "rid": rid, "client": (address, 90)}, None, None)
        assert ctx.current("m") == {}

    await asyncio.gather(*(post(name, str(IPv6Address(i)))
                           for i, name in enumerate(("blue", "green", "fallback"), 1)))
    for rid, peer in (("blue", str(IPv6Address(1))), ("green", str(IPv6Address(2)))):
        row = tracker.lookup(rid)
        assert (row["client_ip"], row["model_alias"]) == (peer, rid)
    assert "model_alias" not in tracker.lookup("fallback")
    assert all("client_ip" not in r and "model_alias" not in r for r in tracker.list_rows())


def test_client_only_rides_active_dashboard_rows():
    tracker = RequestTracker()
    tracker.note_birth("live", "m", None)
    address = str(IPv6Address(1))
    tracker._active["live"].update(client_ip=address, model_alias="blue")
    visible = tracker.list_rows(include_clients=True)[0]
    assert visible["client_ip"] == address and "model_alias" not in visible
    assert "client_ip" not in tracker.list_rows()[0]
    tracker.note_finalize("live", "m", {"has_output": True, "output_text": "ok"})
    assert "client_ip" not in tracker.list_rows(include_clients=True)[0]
    assert tracker.lookup("live")["client_ip"] == address


def test_only_admin_detail_reveals_labels_and_is_not_cacheable(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from omlx_uplift import router, store
    from omlx_uplift.routers import base, requests

    tracker = RequestTracker()
    tracker.note_birth("test", "m", None)
    tracker._active["test"]["client_ip"] = str(IPv6Address(1))
    tracker._active["test"]["model_alias"] = "blue"
    monkeypatch.setattr(requests, "get_request_tracker", lambda: tracker)
    monkeypatch.setattr(requests, "engine_pool", lambda: None)
    monkeypatch.setattr(store, "get_store", lambda: SimpleNamespace(request_by_id=lambda rid: None))
    app = FastAPI()
    app.include_router(router.api_router, prefix="/uplift/api")
    app.dependency_overrides[base.require_admin] = lambda: True
    response = TestClient(app).get("/uplift/api/requests/test")
    assert response.status_code == 200
    assert response.json()["row"]["model_alias"] == "blue"
    assert response.json()["row"]["client_ip"] == str(IPv6Address(1))
    assert "no-store" in response.headers.get("cache-control", "")


async def test_missing_metadata_and_handler_failure_leave_no_context():
    from omlx_uplift import request_context as ctx

    async def fail(scope, receive, send):
        assert ctx.current("m") == {}
        raise RuntimeError("original failure")

    with pytest.raises(RuntimeError, match="original failure"):
        await ctx.InferenceContext(fail)({"type": "http", "method": "POST",
                                         "path": "/v1/messages", "client": None}, None, None)
    assert ctx.current("m") == {}
