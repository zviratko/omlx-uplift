# Development

Tests live in `tests/` (`pytest` for Python and `node:test` for JavaScript). CI (`.github/workflows/tests.yml`) runs both test suites on every push to `main` from a clean checkout. Because `omlx` is not on PyPI and requires Apple Silicon, the CI runner cannot install it, so the ~13 tests that exercise oMLX internals skip there (`conftest.py` prints the reason for each). To run the full suite, use an Apple Silicon macOS machine and the Python inside your Homebrew `omlx` package ("keg"), which is the only interpreter that has both `fastapi` and `omlx`:

```bash
# one-time helper libs (system python3 lacks pytest); the interpreter is
# the omlx keg's libexec python - classic keg if installed, else omlx-dev
/opt/homebrew/opt/omlx/libexec/bin/pip install -q --target ~/hermes/TMP/pylibs \
    pytest pytest-asyncio

cd ~/git/omlx-uplift-repo && \
PYTHONPATH=$HOME/hermes/TMP/pylibs:. /opt/homebrew/opt/omlx/libexec/bin/python \
    -m pytest tests -q            # ~540 tests, ~30 s

for f in omlx_uplift/static/*.js; do node --check "$f"; done \
    && node --test tests/*.cjs
# (`node --check a.js b.js` validates ONLY the first argument - never
#  trust the glob form; scripts/nightly-tests.sh loops for the same reason)
```

Make sure `PYTHONPATH` lists your local clone BEFORE the installed package copy, otherwise tests silently run against the installed version instead of your edits. Confirm which copy Python loads with `python -c "import omlx_uplift; print(omlx_uplift.__file__)"`.
