"""OpenAI-compatible POST /uplift/v1/audio/speech endpoint and request/error helpers."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .. import say_engine
from .base import page_router

_STD_METHODS = ("POST",)


def _openai_err(status, message):
    _types = {401: "authentication_error", 404: "not_found_error",
              413: "invalid_request_error", 429: "rate_limit_error"}
    return JSONResponse(status_code=status, content={"error": {
        "message": message,
        "type": _types.get(status, "server_error" if status >= 500
                           else "invalid_request_error"),
        "param": None, "code": None}})



async def _std_body(request: Request) -> dict:
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype == "application/json":
        try:
            b = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        return b if isinstance(b, dict) else {}
    form = await request.form()          # urlencoded AND multipart
    out = {}
    for k in form.keys():
        val = form[k]
        # UploadFile parts (a client uploading a ref clip) are ignored:
        # reference audio belongs to the stored voice, never to the request
        if isinstance(val, str):
            out[k] = val
    return out



@page_router.api_route("/uplift/v1/audio/speech", methods=list(_STD_METHODS),
                       include_in_schema=True)
async def speech_std(request: Request):
    from . import voices as _v
    try:
        await _v._infer_auth(request)
    except HTTPException as e:
        return _openai_err(e.status_code, str(e.detail))
    body = await _std_body(request)
    text = str(body.get("input") or body.get("text") or "")
    if not text.strip():
        # vanilla's own create_speech answers 400 for empty input — mirror it
        return _openai_err(400, "'input' field must not be empty")
    fmt = str(body.get("response_format") or "mp3").strip().lower()
    fmt_given = bool(str(body.get("response_format") or "").strip())
    try:
        speed = float(body.get("speed") or 1.0)
    except (TypeError, ValueError):
        return _openai_err(400, "speed must be a float between 0.25 and 4.0.")
    if not 0.25 <= speed <= 4.0:
        return _openai_err(400, "speed must be between 0.25 and 4.0.")
    stream = str(body.get("stream", "")).lower() in ("1", "true", "yes", "on")
    name = str(body.get("voice") or "").strip()
    model = str(body.get("model") or "").strip()
    # 'Model:Voice' alias syntax is accepted in EITHER field (the SDK
    # habit of stuffing everything into `model` is just as common)
    v, model_use, lookup = _v._alias_lookup(name or model, model)
    # SAY-2: the say engine token may arrive in EITHER field — 'say'
    # (route by the request's language) or 'say:<voice>' (explicit OS
    # identifier or display name, no stored entry needed). A stored
    # voice whose WHOLE string matches still wins: the lookup above
    # tries the complete name first, exactly like every other alias.
    say_hit = None
    if v is None:
        is_say, say_tail = say_engine.say_split(name)
        if is_say:
            say_hit = say_tail
        else:
            is_say, say_tail = say_engine.say_split(model_use or model)
            if is_say:
                say_hit = say_tail
    if not v and name and say_hit is None:
        # spec: unknown voice is a request error; uplift hint (available
        # names) inside the OpenAI body shape
        avail = ", ".join(x["name"] for x in _v._load()["voices"]) or "(none yet)"
        return _openai_err(404, "Voice '%s' is not a stored uplift voice; "
                                "available: %s" % (name, avail))
    if not model_use and not v and say_hit is None:
        return _openai_err(400, "You must provide a 'model' (or a stored "
                                "voice name in 'voice').")

    try:
        if v:
            _tgt = model_use or v.get("model") or ""
            if say_engine.say_split(_tgt)[0] and not fmt_given:
                fmt = "wav"        # same honest default as the anonymous leg
            resp = await _v._synth(v, text, fmt=fmt, speed=speed, stream=stream,
                                language=body.get("language") or None,
                                instructions=body.get("instructions") or None,
                                model=model_use)
        elif say_hit is not None:
            # system-voice call with no stored voice: explicit
            # 'say:<Name>'/'say:<identifier>' or bare 'say' + language
            # (SAY-2 preferred routing). The spec's mp3 DEFAULT would
            # force an ffmpeg hop (or a 502 on a server without one) for
            # a caller that never asked for a format; a WAV answer
            # declared as WAV is the honest reading.
            resp = await _v._say_response(
                say_hit, text,
                speed=speed,
                response_format=fmt if fmt_given else "wav",
                language=body.get("language") or None)
        else:
            # no named voice: pass-through to vanilla — anonymous
            # ref_audio cloning (PR #676 fields) included verbatim.
            # TTS-1 adds the model-default tier: `name` is empty here
            # (a non-empty unknown name 404s above, a say name took the
            # say leg), so request > tts_defaults[model] for
            # language/instructions/speaker(=vanilla voice). No defaults
            # row = the exact pre-TTS-1 request, field for field.
            language, instructions, speaker = _v._tts_defaults_merge(
                model_use,
                body.get("language") or None,
                body.get("instructions") or None,
                name or None)
            kw = dict(model=model_use, input=text, response_format=fmt,
                      speed=speed, stream=stream,
                      language=language,
                      instructions=instructions,
                      voice=speaker)
            if body.get("ref_audio"):
                kw["ref_audio"] = body["ref_audio"]
                kw["ref_text"] = body.get("ref_text") or None
            resp = await _v._create_speech(kw)
    except HTTPException as e:
        return _openai_err(e.status_code, str(e.detail))
    return resp
