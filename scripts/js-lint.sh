#!/bin/sh
# Correctness lint for omlx_uplift/static/*.js (undefined names, duplicate
# keys, ...). About 1 s; the first run installs the pinned ESLint into
# scripts/js-lint/node_modules (about 2 s, 14 MB, git-ignored).
# Runs as part of the node suite (tests/js-lint.test.cjs), so CI, the
# nightly and every end-of-work test run include it. By hand: scripts/js-lint.sh
# Exit: 0 clean, 1 lint errors, 2 tool missing (node/npm).
set -e
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
tool="$here/js-lint"
if ! command -v npm >/dev/null 2>&1; then
  echo "js-lint: npm not found - skipped" >&2
  exit 2
fi
if [ ! -x "$tool/node_modules/.bin/eslint" ]; then
  (cd "$tool" && npm install --silent --no-audit --no-fund --no-package-lock >/dev/null) || {
    echo "js-lint: could not install eslint (offline?) - skipped" >&2
    exit 2
  }
fi
# eslint ignores files outside its working directory: lint from static/
cd "$root/omlx_uplift/static"
exec "$tool/node_modules/.bin/eslint" --no-config-lookup \
  -c "$tool/eslint.config.mjs" --max-warnings 0 "$@" *.js
