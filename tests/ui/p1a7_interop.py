#!/usr/bin/env python3
"""P1A-7 interop test: a Uplift-style global-settings round-trip through
the real oMLX admin API must not change the persisted settings file.

Flow (mirrors what the Uplift dashboard does in live mode):
  1. read ~/.omlx/settings.json, or ~/.omlx-dev/settings.json on a dev-only box
  2. POST /admin/api/login with the admin api_key -> session cookie
  3. GET  /admin/api/global-settings
  4. POST /admin/api/global-settings with the GET payload UNCHANGED
     (this is exactly what Uplift sends when the user saves without
     editing; masked api_key must survive)
  5. read the same settings file (after); semantic equality required.

SYNC-1 run 27 exception: the server's save() serializes the FULL effective
settings, so the first save after an upgrade materializes dataclass defaults
that were absent from the file (upstream c8213a1 #5337: splash_activations
='bf16'). Classic's own saves do exactly the same, so a key that only APPEARS
with the value the GET reported as effective is not payload drift and passes
with a note.

SYNC-1 run 50 exception, secrets: a key the GET reports only as a `<k>_set`
flag (huggingface.token, upstream c22ebdd8 #5974) materializes as "" while the
flag is false. Only that exact pair passes; a non-empty value still fails.

SYNC-1 run 35 exception, the retire direction: when a vendored patch is
retired and its fields deleted from the server (upstream merged our #5076 as
a single toggle; the PR draft's language keys died with it), the stale keys
stay in settings.json until the first save drops them. A key that DISAPPEARS
while the GET never reported it is the file converging to the server's own
state - accepted with a note, like materialization. Any value change, any
deletion of a key the server still reports, and any new section whose values
do not match what the GET reported still fails. SYNC-1 run 52 (upstream
ec8ba8e1 #5835) extends the materialization to the SECTION level: a section
the file never carried that appears with exactly the GET-reported effective
values is the server serializing a new dataclass default (tls) - accepted
with a note.

The test only rewrites settings.json with its own content via the API.
On any post-save failure or mismatch it restores the original bytes and
reports changed section names only, never setting values or credentials.

Usage: p1a7_interop.py [--base URL] [--settings PATH]
Defaults: base http://127.0.0.1:<server.port from the settings file>,
settings ~/.omlx/settings.json, falling back to ~/.omlx-dev/settings.json.
Exit: 0 pass, 2 skipped (server unreachable - e.g. CI without oMLX), 1 fail.
"""
import argparse, json, sys, urllib.request, urllib.error, pathlib, http.cookiejar


def default_settings(home=None):
    """Prefer a vanilla config, but run the real check on a dev-only box."""
    home = pathlib.Path.home() if home is None else pathlib.Path(home)
    vanilla = home / ".omlx/settings.json"
    return vanilla if vanilla.exists() else home / ".omlx-dev/settings.json"


def req(opener, url, data=None, headers=None, method=None):
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, method=method or ("POST" if data is not None else "GET"))
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    return opener.open(r, timeout=15)


def norm(x):
    return json.dumps(x, sort_keys=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None)
    ap.add_argument("--settings", default=None)
    args = ap.parse_args()
    spath = (pathlib.Path(args.settings).expanduser() if args.settings
             else default_settings())
    if not spath.exists():
        print(f"SKIP: settings file {spath} not found"); return 2

    before_raw = spath.read_bytes()
    before = json.loads(before_raw)
    if args.base is None:
        # R12-1: oMLX owns the port; read it from its own settings.
        port = before.get("server", {}).get("port", 8000)
        args.base = f"http://127.0.0.1:{port}"
    key = before.get("auth", {}).get("api_key") or ""

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    posted = False
    passed = False
    try:
        try:
            r = req(opener, f"{args.base}/admin/api/login", {"api_key": key})
            if r.status != 200:
                print(f"SKIP: login returned {r.status} (no oMLX at {args.base}?)"); return 2
            got = json.load(req(opener, f"{args.base}/admin/api/global-settings"))
            posted = True
            r = req(opener, f"{args.base}/admin/api/global-settings", got)
            if r.status != 200:
                print(f"FAIL: settings POST returned {r.status}"); return 1
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                print(f"SKIP: auth rejected ({e.code}) - wrong api_key or different box"); return 2
            print(f"FAIL: HTTP {e.code}"); return 1
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            print(f"SKIP: server unreachable at {args.base}: {e}"); return 2

        after = json.loads(spath.read_text())
        if norm(before) == norm(after):
            passed = True
            print("PASS: round-trip left settings.json semantically identical")
            return 0
        # Materialization exception (see docstring): a key that only APPEARS,
        # with the value the GET reported as the effective one, is the server
        # serializing its own defaults - not payload drift.
        ok = True
        notes = []
        for sec in sorted(set(before) | set(after)):
            b, a = before.get(sec), after.get(sec)
            # SYNC-1 run 52 (upstream ec8ba8e1 #5835): the key-level
            # materialization rule at SECTION level. A section absent from the
            # file before the save that APPEARS carrying exactly the values
            # the GET reported as effective is the server serializing a new
            # dataclass default (tls). A section that disappears, changes a
            # value, or changes shape any other way still fails.
            if (sec not in before and isinstance(a, dict)
                    and norm(a) == norm(got.get(sec))):
                notes.append(f"section {sec} materialized (server default)")
                continue
            if not isinstance(b, dict) or not isinstance(a, dict):
                if norm(b) != norm(a):
                    ok = False
                    notes.append(f"section {sec} changed shape")
                continue
            g = got.get(sec) if isinstance(got.get(sec), dict) else {}
            for k in sorted(set(b) | set(a)):
                if k in b and k in a and norm(b[k]) == norm(a[k]):
                    continue
                if k not in b and k in a and norm(a[k]) == norm(g.get(k)):
                    notes.append(f"{sec}.{k} materialized (server default)")
                    continue
                # SYNC-1 run 50 (upstream c22ebdd8 #5974): a SECRET the GET
                # reports only as a `<k>_set` flag (huggingface.token ->
                # token_set). Its default materializes as "" while the flag
                # says unset; any non-empty value still fails.
                if (k not in b and k in a and a[k] == ""
                        and g.get(k + "_set") is False):
                    notes.append(f"{sec}.{k} materialized (empty secret, GET reports {k}_set=false)")
                    continue
                if k in b and k not in a and k not in g:
                    notes.append(f"{sec}.{k} dropped (server no longer owns it)")
                    continue
                ok = False
                notes.append(f"{sec}.{k} changed or removed")
        if ok and notes:
            passed = True
            print("PASS: round-trip only converged to the server's own keys: "
                  + ", ".join(notes))
            return 0
        print("FAIL: settings.json changed after unchanged round-trip; original bytes restored")
        print("  detail:", "; ".join(notes) or f"sections {sorted(set(before) | set(after))}")
        return 1
    finally:
        if posted and not passed:
            try:
                spath.write_bytes(before_raw)
            except OSError as exc:
                print(f"ERROR: could not restore {spath}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
