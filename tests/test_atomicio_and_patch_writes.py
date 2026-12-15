"""Store writes: private temp names, and one patch-manifest writer at a time."""
import threading
import time

from omlx_uplift.atomicio import write_text_atomic
from omlx_uplift.routers import patches as rp


def test_concurrent_atomic_writes_never_collide(tmp_path):
    target = tmp_path / "store.json"
    errors = []

    def writer(i):
        try:
            for _ in range(50):
                write_text_atomic(target, f'{{"w": {i}}}')
        except Exception as e:      # a shared temp name raised FileNotFoundError
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert target.read_text().startswith('{"w": ')
    assert [p.name for p in tmp_path.iterdir()] == ["store.json"]   # no temp left


def test_patch_routes_serialize_manifest_writers():
    inside = []
    overlap = []

    def op():
        if inside:
            overlap.append(True)
        inside.append(1)
        time.sleep(0.02)
        inside.pop()

    threads = [threading.Thread(target=rp._serial, args=(op,)) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert overlap == []
