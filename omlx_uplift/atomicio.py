"""Atomic file writes for uplift's small JSON stores.

Write to a private temp file in the target directory, then os.replace().
A fixed temp name (``store.json.tmp``) lets two writers rename the same
file: the second rename fails with FileNotFoundError and one change is
lost. mkstemp gives every write its own name. Callers still hold their own
lock around load-modify-save; this module only makes the final step safe.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def write_text_atomic(path, text: str, *, fsync: bool = False,
                      encoding: str = "utf-8") -> Path:
    """Replace PATH with TEXT in one rename. Parent dirs are created."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=f".{p.name}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p
