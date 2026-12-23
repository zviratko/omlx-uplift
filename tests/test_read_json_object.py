"""read_json_object: malformed or non-object JSON bodies answer 400."""
import asyncio

import pytest
from fastapi import HTTPException

from omlx_uplift.routers.base import read_json_object


class FakeRequest:
    def __init__(self, raw: bytes):
        self._raw = raw

    async def json(self):
        import json
        return json.loads(self._raw)


@pytest.mark.parametrize("raw,expected", [
    (b'{"a": 1}', {"a": 1}),
    (b"null", {}),
])
def test_object_bodies_pass(raw, expected):
    assert asyncio.run(read_json_object(FakeRequest(raw))) == expected


@pytest.mark.parametrize("raw", [b"{not json", b"[1, 2]", b'"x"', b"3"])
def test_bad_bodies_are_400(raw):
    with pytest.raises(HTTPException) as ei:
        asyncio.run(read_json_object(FakeRequest(raw)))
    assert ei.value.status_code == 400


@pytest.mark.parametrize("raw", [b"null", b"[]"])
async def test_required_object_preserves_route_error(raw):
    with pytest.raises(HTTPException) as exc:
        await read_json_object(FakeRequest(raw), allow_null=False,
                               object_detail="settings object expected")
    assert exc.value.status_code == 400
    assert exc.value.detail == "settings object expected"


@pytest.mark.parametrize("raw", [b'{"name": 4}', b'{"name": "test", "display_name": true}'])
async def test_profile_name_must_be_text(monkeypatch, raw):
    from omlx_uplift.routers import settings

    monkeypatch.setattr(settings, "settings_manager", lambda: object())
    with pytest.raises(HTTPException) as exc:
        await settings.upsert_model_profile("m", FakeRequest(raw), is_admin=True)
    assert exc.value.status_code == 400


@pytest.mark.parametrize("path", ["models/m/settings", "models/m/deferred-settings",
                                  "models/m/profiles", "model-updates/ignore"])
@pytest.mark.parametrize("raw", [b"{", b"[]", b"null"])
def test_required_route_bodies_are_400(path, raw, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from omlx_uplift import router
    from omlx_uplift.routers import base, settings

    monkeypatch.setattr(settings, "settings_manager", lambda: object())
    app = FastAPI()
    app.include_router(router.api_router, prefix="/uplift/api")
    app.dependency_overrides[base.require_admin] = lambda: True
    response = TestClient(app).post("/uplift/api/" + path, content=raw)
    assert response.status_code == 400
