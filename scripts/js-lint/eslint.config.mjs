// Correctness-only lint for the dashboard scripts (scripts/js-lint.sh).
// No style rules: it exists to catch names that are not defined anywhere in
// reach (a ReferenceError when that branch runs), duplicate object keys and
// similar silent breakage that node --check and the node tests cannot see.
import globals from "globals";

export default [{
  files: ["*.js"],
  languageOptions: {
    ecmaVersion: "latest",
    sourceType: "script",
    globals: {
      ...globals.browser,
      ...globals.node,
      // vendor scripts loaded by index.html
      uPlot: "readonly", GridStack: "readonly", confetti: "readonly",
      // page globals that one script sets on window for the others
      t: "readonly", UpliftNativeBench: "readonly", UpliftNativeChat: "readonly",
      UpliftSkinBridge: "readonly",
    },
  },
  linterOptions: { reportUnusedDisableDirectives: "off" },
  rules: {
    "no-undef": "error",
    "no-dupe-keys": "error",
    "no-redeclare": "error",
    "no-const-assign": "error",
    "no-func-assign": "error",
    "no-dupe-args": "error",
    "no-dupe-else-if": "error",
    "no-duplicate-case": "error",
    "no-self-assign": "error",
    "no-obj-calls": "error",
    "no-setter-return": "error",
    "getter-return": "error",
    "no-unsafe-negation": "error",
    "no-unsafe-optional-chaining": "error",
    "use-isnan": "error",
    "valid-typeof": "error",
    "no-loss-of-precision": "error",
    "no-compare-neg-zero": "error",
  },
}];
