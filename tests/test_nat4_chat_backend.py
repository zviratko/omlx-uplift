"""NAT-4: native chat backend (key handout + history store) tests.

Doctrine: real temp store path (no venv, no server), every claim the
router docstring makes is pinned here — size caps, role whitelist,
multimodal stripping, count caps, store-full 507, migration-friendly
shapes. The key route is tested with the settings-file fallback only
(no live server state on the test machine; the server-state branch is
the runtime-preferred path and is covered by the live drill).
"""
from __future__ import annotations

import json
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# facade FIRST: routers self-register into the shared api_router singleton
# at import time, and the facade pins bench->chat order — importing
# routers.chat directly here used to reorder the global route list and
# turn the NAT-3 golden test red (file-order-dependent, exactly the
# doctrine test_repl1 learned before).
from omlx_uplift import router as _up  # noqa: F401
from omlx_uplift.routers import chat as CH


@pytest.fixture()
def client(monkeypatch, tmp_path):
    from omlx_uplift import router as up
    from omlx_uplift.routers import base as up_base
    monkeypatch.setattr(CH, "store_path", lambda: tmp_path / "chat_history.json")
    app = FastAPI()
    app.include_router(up.api_router, prefix="/uplift/api")
    app.dependency_overrides[up_base.require_admin] = lambda: True
    return TestClient(app)


def _conv(cid="c1", n=3, **kw):
    c = {"id": cid, "title": "T", "model": "m", "systemPrompt": "",
         "messages": [{"role": "user", "content": f"u{i}"} for i in range(n)]}
    c.update(kw)
    return c


def test_save_list_get_roundtrip(client):
    assert client.get("/uplift/api/chat/history").json() == []
    r = client.post("/uplift/api/chat/history", json=_conv())
    assert r.status_code == 200 and r.json()["messages"] == 3
    lst = client.get("/uplift/api/chat/history").json()
    assert lst[0]["id"] == "c1" and lst[0]["message_count"] == 3
    full = client.get("/uplift/api/chat/history/c1").json()
    assert full["messages"][0]["content"] == "u0"


def test_active_profile_name_roundtrips_sanitized(client):
    """6/6c: the store keeps the profile NAME only (content stays in the
    shared localStorage mirror). Oversized/None degrade like title does."""
    r = client.post("/uplift/api/chat/history", json=_conv(activeProfile="Coder"))
    assert r.status_code == 200
    full = client.get("/uplift/api/chat/history/c1").json()
    assert full["activeProfile"] == "Coder"
    client.post("/uplift/api/chat/history", json=_conv(activeProfile="x" * 80))
    assert len(client.get("/uplift/api/chat/history/c1").json()["activeProfile"]) == 48
    client.post("/uplift/api/chat/history", json=_conv(activeProfile=""))
    assert client.get("/uplift/api/chat/history/c1").json()["activeProfile"] is None
    # a conv saved without the field never grows one
    client.post("/uplift/api/chat/history", json=_conv(cid="c2"))
    assert client.get("/uplift/api/chat/history/c2").json()["activeProfile"] is None


def test_custom_prompt_stash_roundtrips(client):
    """CHAT-3R: the safe-go-back stash persists (server-whitelisted field)."""
    client.post("/uplift/api/chat/history",
                json=_conv(activeProfile="Other", customPrompt="my own rules"))
    full = client.get("/uplift/api/chat/history/c1").json()
    assert full["customPrompt"] == "my own rules"
    client.post("/uplift/api/chat/history", json=_conv(customPrompt="x" * 9000))
    assert len(client.get("/uplift/api/chat/history/c1").json()["customPrompt"]) == 8000
    client.post("/uplift/api/chat/history", json=_conv(cid="c2"))
    assert client.get("/uplift/api/chat/history/c2").json()["customPrompt"] == ""


def test_custom_state_stash_roundtrips(client):
    """ROUND 9: the full-page stash {prompt, settings} persists, whitelist
    only — junk keys drop, non-dicts collapse, oversized blobs refuse."""
    st = {"prompt": "mine", "settings": {
        "thinking": "limit", "thinkingBudget": 400, "generation": {"temperature": 0.7},
        "webSearch": True, "voice": "zuzana", "autospeak": "1", "chunk": "line",
        "sttModel": "qwen3-asr", "sttLang": "cs", "sttAutosend": "0",
        "sttMode": "ptt", "model": "SHOULD-NOT-PERSIST", "evil": "<script>"}}
    client.post("/uplift/api/chat/history", json=_conv(customState=st))
    full = client.get("/uplift/api/chat/history/c1").json()
    assert full["customState"]["prompt"] == "mine"
    got = full["customState"]["settings"]
    assert got["thinking"] == "limit" and got["thinkingBudget"] == 400
    assert got["generation"] == {"temperature": 0.7} and got["webSearch"] is True
    assert "model" not in got and "evil" not in got   # exception pinned: model
    client.post("/uplift/api/chat/history", json=_conv(customState={"prompt": "junk"}))
    assert client.get("/uplift/api/chat/history/c1").json()["customState"]["settings"] is None
    client.post("/uplift/api/chat/history", json=_conv(customState="not a dict"))
    assert client.get("/uplift/api/chat/history/c1").json()["customState"] is None


def test_variants_per_profile_copies(client):
    """ROUND 11: per-profile working copies persist; junk entries drop,
    caps hold, and the model never rides along."""
    vs = {"Coder": {"prompt": "edited", "settings": {
              "thinking": "on", "webSearch": True, "temperature": 1,
              "model": "NOPE", "sttMode": "ptt"}},
          "Bad": {"prompt": "x", "settings": None},
          "": {"prompt": "nameless"},
          "x" * 60: {"prompt": "too long"},
          "Junk": "not a dict"}
    client.post("/uplift/api/chat/history", json=_conv(activeProfile="Coder",
                                                       variants=vs))
    got = client.get("/uplift/api/chat/history/c1").json()["variants"]
    assert got["Coder"]["prompt"] == "edited"
    assert got["Coder"]["settings"]["thinking"] == "on"
    assert got["Coder"]["settings"]["webSearch"] is True
    assert "model" not in got["Coder"]["settings"]
    assert "temperature" not in got["Coder"]["settings"]   # not a state key
    assert got["Bad"]["prompt"] == "x" and got["Bad"]["settings"] is None
    assert "" not in got and "Junk" not in got             # nameless/junk drop
    assert all(len(k) <= 48 for k in got)
    client.post("/uplift/api/chat/history", json=_conv(variants="junk"))
    assert client.get("/uplift/api/chat/history/c1").json()["variants"] == {}
    huge = {f"p{i}": {"prompt": "y" * 1750, "settings": {"thinking": "on"}}
            for i in range(12)}
    client.post("/uplift/api/chat/history", json=_conv(variants=huge))
    assert client.get("/uplift/api/chat/history/c1").json()["variants"] == {}


def test_validation(client):
    assert client.post("/uplift/api/chat/history", json={"messages": []}).status_code == 400
    r = client.post("/uplift/api/chat/history", json={"id": "x", "messages": "no"})
    assert r.status_code == 400
    assert client.get("/uplift/api/chat/history/nope").status_code == 404
    assert client.delete("/uplift/api/chat/history/nope").status_code == 404


def test_message_cleaning(client):
    conv = _conv(cid="c2", messages=[
        {"role": "hacker", "content": "kept as user"},                 # role whitelist
        {"role": "assistant", "content": [                              # multimodal strip
            {"type": "text", "text": "the text"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
        "not-a-dict",                                                   # dropped
        {"role": "user", "content": "x" * 300_000},                     # capped
    ])
    r = client.post("/uplift/api/chat/history", json=conv)
    assert r.status_code == 200
    msgs = client.get("/uplift/api/chat/history/c2").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[1]["content"] == "the text"          # image parts stripped
    assert len(msgs[2]["content"]) == 200_000        # per-message cap


def test_reasoning_content_persists(client):
    # 4/6: thinking survives reload like classic's per-message reasoning
    conv = _conv(cid="cr", messages=[
        {"role": "user", "content": "why?", "reasoning_content": "user spoof"},
        {"role": "assistant", "content": "because", "reasoning_content": " hmm "},
    ])
    assert client.post("/uplift/api/chat/history", json=conv).status_code == 200
    msgs = client.get("/uplift/api/chat/history/cr").json()["messages"]
    assert msgs[1]["reasoning_content"] == " hmm "
    assert "reasoning_content" not in msgs[0]      # assistant-only (classic)
    conv2 = _conv(cid="cr2", messages=[{"role": "assistant", "content": "x",
                                        "reasoning_content": " "}])
    client.post("/uplift/api/chat/history", json=conv2)
    m2 = client.get("/uplift/api/chat/history/cr2").json()["messages"]
    assert "reasoning_content" not in m2[0]        # blank reasoning dropped


def test_message_and_title_caps(client):
    conv = _conv(cid="c3", n=250)
    conv["title"] = "long " * 40
    r = client.post("/uplift/api/chat/history", json=conv)
    assert r.status_code == 200
    got = client.get("/uplift/api/chat/history/c3").json()
    assert len(got["messages"]) == CH.MAX_MESSAGES
    assert len(got["title"]) <= CH.TITLE_CHARS


def test_conversation_count_cap(client):
    for i in range(CH.MAX_CONVOS + 5):
        c = _conv(cid=f"c{i}", n=1)
        c["updated"] = 0
        r = client.post("/uplift/api/chat/history", json=c)
        assert r.status_code == 200
    lst = client.get("/uplift/api/chat/history").json()
    assert len(lst) == CH.MAX_CONVOS
    assert "c0" not in {x["id"] for x in lst}       # oldest evicted


def test_store_full_returns_507(client, monkeypatch):
    monkeypatch.setattr(CH, "MAX_STORE_BYTES", 50)
    r = client.post("/uplift/api/chat/history", json=_conv(cid="big"))
    assert r.status_code == 507


def test_corrupt_store_recovers(client, monkeypatch, tmp_path):
    (tmp_path / "chat_history.json").write_text("{not json")
    assert client.get("/uplift/api/chat/history").json() == []


def test_delete(client):
    client.post("/uplift/api/chat/history", json=_conv(cid="del"))
    assert client.delete("/uplift/api/chat/history/del").status_code == 200
    assert client.get("/uplift/api/chat/history/del").status_code == 404


def test_key_handout_from_settings_file(client, monkeypatch, tmp_path):
    # force the file-fallback branch deterministically: a None sys.modules
    # entry makes `from omlx.server import ...` raise ImportError on any
    # machine (on the dev box the live-server branch could otherwise win
    # and leak the real key into the assertion)
    monkeypatch.setitem(sys.modules, "omlx.server", None)
    fake = tmp_path / ".omlx-dev" / "settings.json"
    fake.parent.mkdir()
    fake.write_text(json.dumps({"auth": {"api_key": "sekrit"}}))
    monkeypatch.setenv("OMLX_BASE_PATH", str(fake.parent))
    r = client.post("/uplift/api/chat/key")
    assert r.status_code == 200
    assert r.json() == {"api_key": "sekrit"}
    assert r.headers.get("cache-control") == "no-store"
    assert client.get("/uplift/api/chat/key").status_code in (404, 405)


def test_generation_overrides_persist_with_zero(client):
    # U46: classic persists its sidebar sampling fields per session; the
    # store keeps the numeric subset. 0 / 0.0 are VALID values (greedy
    # sampling) so presence is per-key — a truthiness filter would drop
    # them and change generation behaviour on reload.
    r = client.post("/uplift/api/chat/history", json=_conv(generation={
        "temperature": 0, "max_tokens": 128, "top_p": 0.0, "top_k": 40,
        "presence_penalty": -0.5,
    }))
    assert r.status_code == 200
    full = client.get("/uplift/api/chat/history/c1").json()["generation"]
    assert full == {"temperature": 0, "max_tokens": 128, "top_p": 0.0,
                    "top_k": 40, "presence_penalty": -0.5}
    # junk and non-numerics are not set; bools are not numbers here
    client.post("/uplift/api/chat/history", json=_conv(generation={
        "temperature": "hot", "top_p": True, "min_p": 0.1}))
    assert client.get("/uplift/api/chat/history/c1").json()["generation"] == {"min_p": 0.1}
    # wrong type entirely -> None (absent), never a crash
    client.post("/uplift/api/chat/history", json=_conv(generation=[1, 2]))
    assert client.get("/uplift/api/chat/history/c1").json()["generation"] is None
    # absent -> None as well
    client.post("/uplift/api/chat/history", json=_conv())
    assert client.get("/uplift/api/chat/history/c1").json()["generation"] is None


def test_thinking_mode_and_budget_roundtrip_sanitized(client):
    """BUG-7: thinking mode string ('auto'|'off'|'on'|'limit') and
    thinkingBudget persist per conversation instead of coercing thinking to
    bool True or accepting bool as thinkingBudget."""
    for mode in ("auto", "off", "on", "limit"):
        r = client.post("/uplift/api/chat/history",
                        json=_conv(thinking=mode, thinkingBudget=4096))
        assert r.status_code == 200
        got = client.get("/uplift/api/chat/history/c1").json()
        assert got["thinking"] == mode
        assert got["thinkingBudget"] == 4096
    # invalid / boolean / missing thinking -> 'auto'; boolean / negative budget -> None
    # UP-37 relaxed the vocabulary to a stop SHAPE (effort levels like
    # 'medium' are legitimate; the picker decides legality), so the
    # invalid examples are now shape violations, not unknown words.
    for bad_t, bad_b in ((True, True), (False, -1), ("Invalid CAPS", "400"),
                         ("a b", None), ("z" * 20, None), (None, None)):
        client.post("/uplift/api/chat/history",
                    json=_conv(thinking=bad_t, thinkingBudget=bad_b))
        got = client.get("/uplift/api/chat/history/c1").json()
        assert got["thinking"] == "auto"
        assert got["thinkingBudget"] is None


def test_pinned_roundtrip_and_summary(client):
    """UP-39: the pin flag persists per conversation, rides the list
    summary for pinned-first sorting, is kept when absent from a partial
    save (migrateLegacy shape), and only JSON true pins."""
    assert client.post("/uplift/api/chat/history", json=_conv(pinned=True)).status_code == 200
    assert client.get("/uplift/api/chat/history/c1").json()["pinned"] is True
    assert client.get("/uplift/api/chat/history").json()[0]["pinned"] is True
    # a save without the key keeps the stored value
    assert client.post("/uplift/api/chat/history", json=_conv()).status_code == 200
    assert client.get("/uplift/api/chat/history/c1").json()["pinned"] is True
    # explicit false unpins; non-bool never pins
    client.post("/uplift/api/chat/history", json=_conv(pinned=False))
    assert client.get("/uplift/api/chat/history/c1").json()["pinned"] is False
    client.post("/uplift/api/chat/history", json=_conv(pinned=True))
    client.post("/uplift/api/chat/history", json=_conv(pinned="yes"))
    assert client.get("/uplift/api/chat/history/c1").json()["pinned"] is False


def test_attachment_meta_roundtrips_capped(client):
    """UP-43: attachment meta (names+kinds) persists; bytes never do;
    kinds whitelist, 8-entry cap, non-list garbage dropped."""
    big = "x" * 200
    conv = _conv(messages=[
        {"role": "user",
         "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                     {"type": "text", "text": "look"}],
         "att": [{"n": "a.png", "k": "image"}, {"n": big + ".pdf", "k": "weird"}]
                 + [{"n": f"f{i}", "k": "file"} for i in range(12)]},
        {"role": "assistant", "content": "ok", "att": "garbage"},
    ])
    assert client.post("/uplift/api/chat/history", json=conv).status_code == 200
    got = client.get("/uplift/api/chat/history/c1").json()["messages"]
    assert got[0]["content"] == "look", "array collapses to text — bytes out"
    assert "data:image" not in json.dumps(got), "no bytes anywhere"
    att = got[0]["att"]
    assert len(att) == 8, "capped at 8"
    assert att[0] == {"n": "a.png", "k": "image"}
    assert len(att[1]["n"]) == 120 and att[1]["k"] == "file", "name cap + kind normalize"
    assert "att" not in got[1], "non-list att dropped"


def test_u29_variant_markers_roundtrip(client):
    """UP-29: variant markers persist on assistant rows, never on user
    rows; caps and value whitelists hold; parked vs shown distinguishable."""
    long = "z" * 60
    conv = _conv(messages=[
        {"role": "user", "content": "q", "vg": "g1", "vid": "v1", "vsel": 1},
        {"role": "assistant", "content": "old", "vg": "g1", "vid": "v1", "vsel": 0,
         "rmodel": "M-A"},
        {"role": "assistant", "content": "new", "vg": long, "vid": long, "vsel": 2,
         "rmodel": "M" * 200},
    ])
    assert client.post("/uplift/api/chat/history", json=conv).status_code == 200
    got = client.get("/uplift/api/chat/history/c1").json()["messages"]
    assert "vg" not in got[0] and "vsel" not in got[0], "user rows carry no markers"
    assert got[1]["vg"] == "g1" and got[1]["vid"] == "v1" and got[1]["vsel"] == 0
    assert got[1]["rmodel"] == "M-A"
    assert "vg" not in got[2] and "vid" not in got[2], \
        "oversized opaque ids are dropped whole, never truncated"
    assert "vsel" not in got[2], "vsel only 0/1"
    assert len(got[2]["rmodel"]) == 120, "rmodel capped"


def test_up38_usage_roundtrips_capped(client):
    """UP-16/UP-38: token counts + measured TPS persist on assistant rows — the
    context ring and the footer chip rebuild from them after a reload, so a
    dropped key made the ring read 0% until the next live turn. Unknown keys,
    bools, negatives, non-numbers and absurd magnitudes never enter the store;
    user rows carry no usage at all."""
    conv = _conv(messages=[
        {"role": "user", "content": "q", "usage": {"prompt_tokens": 5}},
        {"role": "assistant", "content": "a",
         "usage": {"prompt_tokens": 1200, "completion_tokens": 80,
                   "total_tokens": 1280, "cached_tokens": 900,
                   "reasoning_tokens": 12, "tps": 254.8}},
        {"role": "assistant", "content": "b",
         "usage": {"prompt_tokens": True, "completion_tokens": -5,
                   "tps": "fast", "total_tokens": 10 ** 13,
                   "secret": "x", "blob": {"a": 1}}},
        {"role": "assistant", "content": "c", "usage": "nope"},
    ])
    assert client.post("/uplift/api/chat/history", json=conv).status_code == 200
    got = client.get("/uplift/api/chat/history/c1").json()["messages"]
    assert "usage" not in got[0], "user rows carry no usage"
    assert got[1]["usage"] == {
        "prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280,
        "cached_tokens": 900, "reasoning_tokens": 12, "tps": 254.8}
    assert "usage" not in got[2], \
        "all-junk usage is dropped whole, never a partial dict of garbage"
    assert "usage" not in got[3], "non-dict usage dropped"


def test_u37_effort_stops_and_per_model_settings(client):
    """UP-37: an effort-level thinking stop persists (not just the fixed
    four), the per-model knob set survives with caps, junk collapses to
    defaults instead of a 500, and params carry reasoning_effort."""
    junk = {"M" + str(i): {"thinking": "high"} for i in range(40)}
    junk["x" * 200] = {"thinking": "low"}
    conv = _conv(thinking="medium", modelSettingsByModel={
        "ModelA": {"thinking": "high", "thinkingBudget": 2048,
                   "generation": {"temperature": 0.3}},
        "ModelB": {"thinking": "bogus!!", "thinkingBudget": -5},
    }, messages=[
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a",
         "params": {"reasoning_effort": "low", "temperature": 0.5}},
    ])
    assert client.post("/uplift/api/chat/history", json=conv).status_code == 200
    got = client.get("/uplift/api/chat/history/c1").json()
    assert got["thinking"] == "medium", "effort stop persists"
    ms = got["modelSettingsByModel"]
    assert ms["ModelA"] == {"thinking": "high", "thinkingBudget": 2048,
                            "generation": {"temperature": 0.3}}
    assert ms["ModelB"] == {"thinking": "auto", "thinkingBudget": None,
                            "generation": None}, "illegal values default"
    assert len(ms) <= 16, "entry cap"
    assert " " not in ms
    m = got["messages"][1]
    assert m["params"]["reasoning_effort"] == "low"
    bad = _conv(cid="c9", thinking="'; DROP", modelSettingsByModel="junk")
    assert client.post("/uplift/api/chat/history", json=bad).status_code == 200
    g2 = client.get("/uplift/api/chat/history/c9").json()
    assert g2["thinking"] == "auto" and g2["modelSettingsByModel"] == {}


@pytest.mark.parametrize("body", [b"x", b'"str"', b"[1]", b"null"])
def test_save_malformed_body_is_400(client, body):
    """BUG-9 sibling: the history save route read body.get() unguarded."""
    r = client.post("/uplift/api/chat/history", content=body,
                    headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["detail"] == "invalid JSON body"
