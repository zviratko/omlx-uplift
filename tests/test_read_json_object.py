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
