"""macOS `say` voice catalog, language routing, streaming, and /voices/say* endpoints."""

from __future__ import annotations

import asyncio
import os
import tempfile

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from .. import say_engine
from .base import api_router, read_json_object, require_admin
from .voices_store import (
    SAY_CHAT_DEFAULT_LANGS,
    _cleanup,
    _log,
    _say_chat_row,
    _say_chat_tail,
    _store_writer,
)

def _seed_say_chat(store: dict) -> None:
    """Mutate the store: append the web-chat default voices, set the seed
    flag. Runs on the SAME routing chain the speech engine uses
    (language_voice), so a seeded row is exactly what a `say` request in
    that language speaks. Never duplicates a covered tail (identifier or
    legacy display name), never fights the store cap; a language the Mac
    cannot speak is simply skipped. The caller owns error handling: an
    exception here must leave the flag unset so the next GET retries."""
    from . import voices as _v
    pref = store.get("say_preferred")
    if not isinstance(pref, dict):
        pref = {}
    covered = {_say_chat_tail(v) for v in store["voices"]} - {""}
    for lang in SAY_CHAT_DEFAULT_LANGS:
        v = say_engine.language_voice(lang, pref)
        if not v:
            continue
        addr = v.get("identifier") or v["name"]
        if addr in covered or v.get("name") in covered:
            continue
        if len(store["voices"]) >= _v.MAX_VOICES:
            break
        store["voices"].append(
            _say_chat_row(v, {x["id"] for x in store["voices"]}))
        covered.add(addr)
    store["say_chat_seed"] = True


async def _say_tail_ok(tail: str) -> bool:
    """A stored voice may name an installed system voice OR a locale
    that routes today ('say:cs-CZ', SAY-2); an empty tail (bare 'say')
    routes per REQUEST language, so it is always a valid definition.
    Anything else would only ever 502 — refuse it at the door."""
    from . import voices as _v
    if not tail:
        return True
    if await asyncio.to_thread(say_engine.resolve, tail) is not None:
        return True
    if say_engine._LOCALEISH_RE.match(tail):
        return await asyncio.to_thread(
            say_engine.language_voice, tail, _v._say_preferred()) is not None
    return False


async def _say_response(name: str, text: str, speed=None,
                        response_format: str = "wav",
                        language=None, target=None) -> Response:
    """Render one utterance with the macOS engine. The two blocking steps
    (say subprocess, optional ffmpeg) run off the event loop; every failure
    answers with the reason instead of a fake silent wav. WAV stays
    byte-exact (no re-encode) — the common case pays nothing for formats
    it never asked for. SAY-2: an empty `name` is no longer an error — it
    routes through the preferred mark for `language`, the language's own
    default, the detected language of the text, or the Mac's default
    voice (say_engine.route)."""
    from . import voices as _v
    if not say_engine.available():
        raise HTTPException(status_code=404,
                            detail="macOS say is not available on this server")
    chunk_chars = await asyncio.to_thread(_v._say_chunk_chars)
    refused = say_engine.ceiling_refusal(len((text or "").strip()))
    if refused:
        # Fail or pass up front: no render time is spent on a reply that
        # cannot fit, and the log carries the same env hint the caller sees.
        _log.warning("macOS say refused before rendering: %s", refused)
        raise HTTPException(status_code=400, detail=refused)
    try:
        if len((text or "").strip()) <= say_engine.MAX_SAY_CHARS and \
                chunk_chars > 0:
            pieces = say_engine.split_text(text, chunk_chars)
        else:
            pieces = []
        if len(pieces) > 1:
            return await _say_response_spooled(
                name, pieces, speed, response_format, language,
                target=target)
        wav = await asyncio.to_thread(
            say_engine.synth_bytes, name or "", text, speed,
            language, _v._say_preferred(), target)
        data = await asyncio.to_thread(say_engine.convert_wav, wav,
                                       response_format)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        _log.warning("macOS say failed: %s", e)
        raise HTTPException(status_code=502, detail=str(e))
    return Response(content=data,
                    media_type=say_engine.media_type(response_format))


async def _say_response_spooled(name, pieces, speed, response_format,
                                language, target=None) -> Response:
    """The long-reply path: render each piece, accumulate on disk, send the
    file. One `say` render is held in memory at a time, so a ten minute answer
    costs about what one sentence always did.

    The reply leaves as a FileResponse rather than as bytes, which is why it is
    not written through the audio cache: `tts_cache` stores bytes, the chat
    already speaks in sentence-sized pieces so it never lands here, and a
    caller that asks for an hour of speech in one request is not the caller the
    cache was built for. The response says `spooled` in the cache header so a
    reader can tell that from a silent miss."""
    from . import voices as _v
    media = say_engine.media_type(response_format)
    if target is None:                 # unless the caller already chose the row
        try:
            target = await asyncio.to_thread(
                say_engine.route, name or "", language, _v._say_preferred(),
                " ".join(pieces))
        except LookupError as e:
            raise HTTPException(status_code=502, detail=str(e))
    fd, spool = tempfile.mkstemp(prefix="uplift-say-", suffix=".wav")
    os.close(fd)
    out = ""                                  # the file that gets sent
    try:
        await asyncio.to_thread(
            say_engine.spool_wav, pieces, target, speed,
            say_engine.max_audio_mb() * 1000000, spool)
        if response_format in ("wav", ""):
            out = spool
        else:
            suffix = say_engine._EXT_SUFFIX.get(response_format,
                                                response_format)
            fd2, out = tempfile.mkstemp(prefix="uplift-say-", suffix="." + suffix)
            os.close(fd2)
            await asyncio.to_thread(say_engine.convert_file, spool, out,
                                    response_format)
    except (ValueError, RuntimeError) as e:
        _cleanup(out)
        if out != spool:
            _cleanup(spool)
        if isinstance(e, ValueError):
            raise HTTPException(status_code=400, detail=str(e)) from e
        _log.warning("macOS say spool failed: %s", e)
        raise HTTPException(status_code=502, detail=str(e)) from e
    if out != spool:
        _cleanup(spool)                       # the WAV served no one
    return FileResponse(out, media_type=media,
                        headers={"X-Uplift-TTS-Cache": "spooled"},
                        background=BackgroundTask(_cleanup, out))


@api_router.get("/voices/say")
async def voices_say_list(_auth=Depends(require_admin)):
    """SAY-1: the macOS-voices tab catalog. Roster comes from `say -v ?`
    — what THIS Mac can actually speak — plus the quality tier parsed
    from the name and the 'additional' badge from on-disk voice bundles
    (only proven downloads are badged; nothing is guessed). 'added' marks
    voices already saved into the named-voice store so the tab can show
    them as in use instead of offering a duplicate.
    SAY-2: 'preferred' is the language→voice map, and each marked row
    carries 'preferred_for' with the locale it answers — the tab's
    preferred button.
    SAY-2c: 'system_language' + 'system_voice' tell the tab what THIS
    Mac answers by default; every row whose language would override it
    carries 'answers_default' so its button can read honestly instead
    of showing a star.
    SAY-6: 'chunk_chars' is the limit a long reply is cut by, so the panel
    shows what the server will actually do rather than what the code defaults
    to. The audio ceiling is deliberately absent: its knob is the
    OMLX_SAY_MAX_AUDIO_MB environment (say_engine.max_audio_mb), not the
    panel - a reply that cannot fit is refused before rendering, and one
    past the ceiling on a slow voice is aborted, never cut."""
    from . import voices as _v
    if not say_engine.available():
        return {"supported": False, "voices": []}
    voices = await asyncio.to_thread(say_engine.list_voices)
    sysl = await asyncio.to_thread(say_engine.system_language)
    dv = (await asyncio.to_thread(say_engine.default_voice)) or {}
    # TTS-4: 'default' answers "does THIS row speak its language by
    # default" — computed through the routing chain (best installed tier;
    # a downloaded Premium outranks the factory isDefault compact row),
    # never the raw AVFoundation flag, so the badge and the voice that
    # actually answers can never disagree
    eff = await asyncio.to_thread(say_engine.effective_default_addrs)
    store = _v._load()
    saved = set()
    for v in store["voices"]:
        is_say, tail = say_engine.say_split(v.get("model") or "")
        if is_say and tail:
            saved.add(tail)
    pref = _v._say_preferred()
    addr2loc = {}
    for loc, addr in pref.items():
        if addr:
            addr2loc[addr] = loc
    chunk_chars = await asyncio.to_thread(_v._say_chunk_chars)
    return {"supported": True, "preferred": pref,
            "chunk_chars": chunk_chars,
            "system_language": sysl, "system_voice": dv.get("name") or "",
            "voices": [dict(
                v, added=v["name"] in saved
                or v.get("identifier") in saved,
                preferred_for=addr2loc.get(v.get("identifier"))
                or addr2loc.get(v["name"]) or "",
                default=v.get("installed", True) is not False and (
                    (v.get("identifier") or v["name"]) in eff),
                answers_default=bool(sysl)
                and say_engine._locale_score(sysl, v.get("locale")) > 0)
                       for v in voices]}


@api_router.post("/voices/say/limits")
@_store_writer
async def voices_say_limits(request: Request, _auth=Depends(require_admin)):
    """SAY-6: the segment limit for long spoken replies. Body {chunk_chars} -
    how many characters go into one `say` call before the reply is cut at a
    sentence boundary and stitched back (0 = never split, one call whatever
    the length; every extra call costs about a second of setup). A key that is
    absent keeps its value. The audio ceiling is not offered on the panel:
    256 MB is about ninety minutes of speech, past any reply this panel
    speaks; the one knob is the OMLX_SAY_MAX_AUDIO_MB environment. A stray
    'max_audio_mb' from an older panel is ignored. Values are cleaned, never
    trusted."""
    from . import voices as _v
    raw = await read_json_object(request)
    store = _v._load()
    if "chunk_chars" in raw:
        store["say_chunk_chars"] = say_engine.clean_chunk_chars(raw["chunk_chars"])
    store.pop("say_max_audio_mb", None)   # the stored knob is gone for good
    _v._save(store)
    chunk_chars = _v._say_chunk_chars()
    _log.info("macOS say limits: %s chars per call, %d MB ceiling",
              chunk_chars or "unsplit", say_engine.DEFAULT_MAX_AUDIO_MB)
    return {"ok": True, "chunk_chars": chunk_chars}


@api_router.post("/voices/say/preferred")
@_store_writer
async def voices_say_preferred(request: Request, _auth=Depends(require_admin)):
    """SAY-2: mark which system voice answers for a language. Body
    {locale, identifier}: the pair 'cs-CZ' + 'com.apple.voice…Zuzana'
    means a `say` request carrying language cs-CZ (or plain cs) speaks
    with that voice instead of falling through to the language default.
    An empty identifier clears the mark. One voice per language; marking
    a second voice in the same language replaces the first."""
    from . import voices as _v
    raw = await read_json_object(request)
    locale = say_engine._norm_locale(str(raw.get("locale") or "").strip())
    if not locale:
        raise HTTPException(status_code=400, detail="'locale' is required")
    addr = str(raw.get("identifier") or "").strip()
    store = _v._load()
    pref = store.get("say_preferred")
    if not isinstance(pref, dict):
        pref = {}
    if addr:
        if not say_engine.available():
            raise HTTPException(status_code=400, detail=(
                "macOS say is not available on this server"))
        v = await asyncio.to_thread(say_engine.resolve, addr)
        if v is None:
            raise HTTPException(status_code=404, detail=(
                "'%s' is not an installed macOS voice" % addr[:64]))
        pref[locale] = v.get("identifier") or v["name"]
    else:
        pref.pop(locale, None)
    store["say_preferred"] = pref
    _v._save(store)
    return {"ok": True, "preferred": pref}


@api_router.post("/voices/say/chat")
@_store_writer
async def voices_say_chat(request: Request, _auth=Depends(require_admin)):
    """SAY-CHAT (user 2026-10-21): the per-voice 'make available for Uplift
    web chat' switch. Body {identifier, on}. on=true stores the voice as
    model 'say:<identifier>' — that store row IS the availability: the chat
    picker lists store voices and every speech route already dispatches the
    marker to the say engine, so no parallel plumbing exists to drift.
    on=false removes that store entry; the system voice itself is
    untouched. Idempotent both ways; validation mirrors POST /voices (the
    voice must be installed on THIS Mac)."""
    from . import voices as _v
    raw = await read_json_object(request)
    addr = str(raw.get("identifier") or "").strip()
    on = bool(raw.get("on"))
    if not addr:
        raise HTTPException(status_code=400, detail="'identifier' is required")
    if not say_engine.available():
        raise HTTPException(status_code=400, detail=(
            "macOS say is not available on this server"))
    v = await asyncio.to_thread(say_engine.resolve, addr)
    if v is None:
        raise HTTPException(status_code=404, detail=(
            "'%s' is not an installed macOS voice" % addr[:64]))
    ident = v.get("identifier") or v["name"]
    # every spelling of THIS row: an identifier address, the display name
    # the tab may have sent, and the resolved identifier. A legacy store
    # voice pointing at another tier of the same root ('say:Zuzana' vs
    # 'Zuzana (Premium)') matches neither and stays untouched.
    tails = {ident, addr, v.get("name")} - {""}
    store = _v._load()
    if on:
        for x in store["voices"]:
            if _say_chat_tail(x) in tails:
                return {"ok": True, "chat": True, "id": x["id"]}
        if len(store["voices"]) >= _v.MAX_VOICES:
            raise HTTPException(status_code=507,
                                detail="voice store is full (%d)" % _v.MAX_VOICES)
        row = _say_chat_row(v, {x["id"] for x in store["voices"]})
        store["voices"].append(row)
        _v._save(store)
        return {"ok": True, "chat": True, "id": row["id"]}
    kept, removed = [], None
    for x in store["voices"]:
        if removed is None and _say_chat_tail(x) in tails:
            removed = x["id"]
            continue
        kept.append(x)
    if removed is not None:
        store["voices"] = kept
        _v._save(store)
    return {"ok": True, "chat": False, "removed": removed}


@api_router.post("/voices/say/speech")
async def voices_say_speech(request: Request, _auth=Depends(require_admin)):
    """Audition a system voice from the tab before saving anything.
    Body {name, input?}: the default text is the voice's OWN greeting
    from the roster — every voice introduces itself in its own language."""
    from . import voices as _v
    raw = await read_json_object(request)
    name = str(raw.get("name") or "").strip()
    v = await asyncio.to_thread(say_engine.resolve, name)
    if v is None and name:
        # SAY-CHAT: the TTS tab auditions stored rows by their model
        # tail — an IDENTIFIER (the chat toggle's shape) or, on legacy
        # rows, a LOCALE ('say:cs-CZ'). resolve cannot find a locale;
        # the router can — the voice answering that language owns the
        # greeting. An unresolvable name still 404s honestly.
        try:
            # The token goes to route() WHOLE. Splitting it into a name plus a
            # language field would weaken it: a voice named on its own wins
            # over a language field (the `say -v` contract), so 'Shelley:cs-CZ'
            # would answer with some other Shelley instead of refusing.
            addr = await asyncio.to_thread(say_engine.route, name, None,
                                           _v._say_preferred())
        except LookupError as e:
            # 'Shelley' exists in fourteen languages; asking for one the
            # Mac does not carry is answerable better than "not installed".
            raise HTTPException(status_code=404, detail=str(e)) from e
        if addr:
            v = await asyncio.to_thread(say_engine.resolve, addr)
    if v is None:
        raise HTTPException(status_code=404,
                            detail="'%s' is not an installed macOS voice"
                                   % name[:64])
    text = str(raw.get("input") or v.get("sample")
               or "Hello! My name is %s." % v["name"].split(" (")[0])
    # Say the row that was just resolved, not whatever its display name
    # happens to route to a second time: names collide (the Eloquence family
    # ships one 'Shelley' per language, the system two 'Samantha's), and an
    # audition that answers a DIFFERENT voice than the row clicked is worse
    # than no audition at all.
    return await _say_response(v["name"], text, speed=raw.get("speed"),
                               target=v.get("identifier") or v["name"])

