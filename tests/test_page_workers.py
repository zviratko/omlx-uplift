"""Serving page bytes must not block the event loop shared with SSE."""
import asyncio
import gzip
import threading
from pathlib import Path

from starlette.requests import Request

from omlx_uplift import router as _uplift_router  # noqa: F401 (register routes in order)
from omlx_uplift.routers import pages


async def test_page_reads_and_gzip_off_loop(monkeypatch):
    loop_thread = threading.get_ident()
    reads, compressions = [], []
    read_bytes, compress = Path.read_bytes, gzip.compress

    async def admin(request):
        assert threading.get_ident() == loop_thread
        return True

    def read(path):
        if path.name in ("index.html", "uplift.js"):
            reads.append((path.name, threading.get_ident()))
        return read_bytes(path)

    def encode(data, level):
        compressions.append(threading.get_ident())
        return compress(data, level)

    monkeypatch.setattr(pages, "require_admin", admin)
    monkeypatch.setattr(pages, "_GZIP_CACHE", {})
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(pages.gzip, "compress", encode)

    def req():
        return Request({"type": "http", "query_string": b"",
                        "headers": [(b"accept-encoding", b"gzip")]})

    index, alias, js, legacy = await asyncio.gather(
        pages.uplift_index(req()), pages.uplift_static("index.html", req()),
        pages.uplift_static("uplift.js", req()),
        pages.uplift_static_legacy("uplift.js", req()))
    assert {name for name, _ in reads} == {"index.html", "uplift.js"}
    assert all(thread != loop_thread for _, thread in reads)
    assert len(compressions) == 2 and loop_thread not in compressions
    assert index.body == alias.body and js.body == legacy.body
    assert b"data-vstamp=" in gzip.decompress(index.body)
    assert gzip.decompress(js.body) == read_bytes(pages.STATIC_DIR / "uplift.js")
