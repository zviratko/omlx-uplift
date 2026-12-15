"""Voice store helpers: audio WAV conversion, profile sanitization, locking, and TTS cache hooks."""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import weakref
from pathlib import Path
from typing import Optional

from fastapi import HTTPException

from .. import say_engine
from .. import tts_cache

_log = logging.getLogger("omlx_uplift.voices")

MAX_VOICE_AUDIO_BYTES = 14 * 1024 * 1024     # base64 then <= 20 MiB chars
MAX_NAME_CHARS = 64
MAX_REF_TEXT_CHARS = 4000
MAX_INSTRUCT_CHARS = 1000                    # VOICE-6: style instruction prose
# TTS-1 caps: model keys are ids, speaker/language short ids (same cap
# _sanitize gives a voice's own language/speaker); DEFAULT instruction
# prose rides EVERY synth of the model, so it stays tighter than the
# per-voice MAX_INSTRUCT_CHARS. The clip-less speak route's text cap is
# the say engine's own number — one honest limit for spoken utterances.
MAX_TTS_MODEL_CHARS = 128
MAX_TTS_ID_CHARS = 64
MAX_TTS_DEFAULT_INSTRUCT_CHARS = 500
MAX_SPEECH_INPUT_CHARS = say_engine.MAX_SAY_CHARS
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
AUDIO_EXTS = {".wav", ".mp3", ".flac"}


def _is_wav(data: bytes) -> bool:
    return data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _sniff_kind(data: bytes, ext: str) -> str:
    """Content wins over the extension hint; the guess only names ffmpeg's
    input file, ffmpeg probes the bytes themselves anyway."""
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF
                              and data[1] & 0xE0 == 0xE0):
        return "mp3"
    if data[:4] == b"fLaC":
        return "flac"
    return (ext or "").lstrip(".").lower() or "audio"


def _to_wav(data: bytes, kind: str) -> bytes:
    """The store's single audio format is WAV (module docstring: vanilla
    hardcodes the .wav tempfile suffix for ref bytes). WAV passes through
    untouched; anything else transcodes via ffmpeg or fails honestly —
    there is no other decoder on a ffmpeg-less keg."""
    if _is_wav(data):
        return data
    exe = shutil.which("ffmpeg")
    if not exe:
        raise HTTPException(status_code=415, detail=(
            "reference audio is %s, not WAV, and this server has no ffmpeg "
            "to convert it — install ffmpeg or provide a WAV clip" % kind))
    with tempfile.TemporaryDirectory(prefix="uplift-ref-") as td:
        src = Path(td) / ("src." + kind)
        dst = Path(td) / "dst.wav"
        src.write_bytes(data)
        try:
            proc = subprocess.run(
                [exe, "-hide_banner", "-loglevel", "error", "-y",
                 "-i", str(src), "-ac", "1", str(dst)],
                capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504,
                                detail="ffmpeg conversion timed out")
        if proc.returncode != 0 or not dst.is_file():
            why = proc.stderr.decode(errors="replace").strip()[-300:]
            raise HTTPException(status_code=400, detail=(
                "ffmpeg could not decode the reference audio: "
                + (why or "no output produced")))
        out = dst.read_bytes()
    if len(out) > MAX_VOICE_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail=(
            "reference audio exceeds %d MiB after conversion to WAV — use a "
            "shorter clip" % (MAX_VOICE_AUDIO_BYTES // (1024 * 1024))))
    return out


# BUG-8: writer routes load, await (say probes, WAV conversion) and then save.
# Without a lock a second writer could load the same old store in between and
# its save dropped the first change. One asyncio.Lock per event loop (tests run
# several loops; a lock is bound to the loop that first waits on it).
_store_alocks: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _store_alock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lk = _store_alocks.get(loop)
    if lk is None:
        lk = _store_alocks[loop] = asyncio.Lock()
    return lk


def _store_writer(fn):
    """Run a writer route with the store lock held from load to save."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        async with _store_alock():
            return await fn(*args, **kwargs)
    return wrapper


def _slug(name: str, taken: set) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-")[:32]
    if not base or not base[0].isalpha():
        base = "voice-" + base
    base = base[:32].rstrip("-")
    sid, n = base, 2
    while sid in taken or not ID_RE.match(sid):
        sid = (base[:28] + "-" + str(n))
        n += 1
    return sid


def _sanitize(raw: dict, existing: Optional[dict] = None) -> dict:
    name = str(raw.get("name") or "").strip()[:MAX_NAME_CHARS]
    model = str(raw.get("model") or "").strip()[:300]
    if not name:
        raise HTTPException(status_code=400, detail="voice name is required")
    if not model:
        raise HTTPException(status_code=400, detail="TTS model is required")
    ref_text = str(raw.get("ref_text") or "").strip()[:MAX_REF_TEXT_CHARS]
    v = dict(existing or {})
    v.update({"name": name, "model": model, "ref_text": ref_text})
    for k in ("language", "speed", "instructions", "speaker", "designed_from"):
        if raw.get(k) not in (None, ""):
            val = raw[k]
            # VOICE-5/6/7 caps: language/speaker are short ids, instruct
            # free text (vanilla feeds it to the model prompt; 1k chars is
            # generous prose and keeps voices.json sane)
            if k == "instructions":
                val = str(val).strip()[:MAX_INSTRUCT_CHARS]
            elif k in ("language", "speaker"):
                val = str(val).strip()[:64]
            elif k == "designed_from":       # VOICE-8: honest origin note
                val = str(val).strip()[:MAX_INSTRUCT_CHARS]
            v[k] = val
        elif k == "designed_from":
            # origin survives an edit that does not resend it (metadata,
            # never re-sent to the engine — only _sanitize's editable set pops)
            pass
        else:
            v.pop(k, None)
    return v


def _cleanup(path) -> None:
    """Delete a spool. Never loud: a temp file we could not remove must not
    turn a delivered reply into an error."""
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


# ---- SAY-CHAT (user 2026-10-21): macOS `say` voices in the Uplift web chat.
# Availability IS a store voice carrying model 'say:<identifier>': the chat
# picker lists store voices and every speech route already dispatches that
# marker to the say engine (SAY-1/2), so marking a system voice available
# needs no parallel plumbing. The first GET /voices on a Mac seeds the
# default answer of each SAY_CHAT_DEFAULT_LANGS once per store (key
# 'say_chat_seed') — deleting a seeded voice afterwards is a permanent
# user choice, never silently re-added.
SAY_CHAT_DEFAULT_LANGS = ("en", "cs")
_say_chat_lock = threading.Lock()


def _say_chat_tail(v: dict) -> str:
    """The say engine tail of a store voice, '' when it is not a say row."""
    is_say, tail = say_engine.say_split(v.get("model") or "")
    return tail if is_say else ""


def _say_chat_row(v: dict, taken: set) -> dict:
    """Catalog row -> store voice: model addresses by IDENTIFIER (display
    names collide — two system Samanthas), no clip, no speaker."""
    addr = v.get("identifier") or v["name"]
    return {"id": _slug(v["name"], taken), "name": v["name"],
            "model": say_engine.SAY_PREFIX + addr,
            "created": int(time.time())}


def _find(store: dict, key: str) -> Optional[dict]:
    """id first, then case-insensitive display name (the 'Jake' UX)."""
    key = (key or "").strip()
    for v in store["voices"]:
        if v["id"] == key:
            return v
    low = key.lower()
    for v in store["voices"]:
        if v["name"].lower() == low:
            return v
    return None


def _family_hint(hint: str, model: str) -> bool:
    """True when a 'Model:' prefix merely names the voice's own base
    model (exact or as a substring — 'Qwen3-TTS' inside
    'Qwen3-TTS-12Hz-0.6B-Base-8bit'). A family hint does NOT override
    the stored model; anything else is an explicit model choice."""
    h = (hint or "").lower().strip()
    m = (model or "").lower()
    return bool(h) and (h == m or h in m)


def _cache_owner(raw: dict):
    """VOICE-16b: the chat player sends {conv, msg, rev} with a chunk so the
    result can outlive this page — the bubble owns its audio. A request
    without that block (or a progressive stream) synthesizes uncached.

    `rev` is the bubble's plan revision: an edited bubble re-plans with a new
    one, and the previous chunks of that bubble stop being reachable (the chat
    save prunes them, and the next synth of the bubble replaces them here)."""
    c = raw.get("cache")
    if not isinstance(c, dict) or raw.get("stream"):
        return None
    conv = tts_cache.token(c.get("conv"), "conv")
    msg = tts_cache.token(c.get("msg"), "msg")
    if not conv or not msg:
        return None
    return {"conv": conv, "msg": msg,
            "rev": tts_cache.token(c.get("rev"), "rev") or "0"}


def _store_cache(resp, key: str, owner, voice: str):
    """Write-through for a synthesized chunk. A streamed (progressive) reply
    has no single body to store, and anything over the entry cap is passed
    through uncached rather than rejected — audio must keep working."""
    if not key or not owner:
        return resp
    body = getattr(resp, "body", None)
    try:
        if body and tts_cache.put(key, body,
                                  getattr(resp, "media_type", None) or "audio/wav",
                                  dict(owner, voice=voice)):
            resp.headers["X-Uplift-TTS-Cache"] = "stored"
        elif body:
            resp.headers["X-Uplift-TTS-Cache"] = "too-big"
    except Exception:
        # a cache that cannot be written must never eat the audio
        _log.debug("speech cache write failed", exc_info=True)
    return resp


def _live_owners() -> dict:
    """conv id -> the message ids the chat store still holds. Read here (not
    inside tts_cache) so the cache module stays free of the router graph."""
    from .chat import _load as _history
    convs = (_history() or {}).get("conversations") or {}
    live = {}
    for cid, conv in convs.items():
        msgs = (conv or {}).get("messages") or []
        live[str(cid)] = [str((m or {}).get("mid") or "")
                          for m in msgs if isinstance(m, dict)]
    return live

