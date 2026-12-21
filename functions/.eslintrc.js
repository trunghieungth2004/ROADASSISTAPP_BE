module.exports = {
  root: true,
  env: {
    es6: true,
    node: true,
  },
  extends: [
    "eslint:recommended",
    "plugin:import/errors",
    "plugin:import/warnings",
    "plugin:import/typescript",
    "google",
    "plugin:@typescript-eslint/recommended",
  ],
  parser: "@typescript-eslint/parser",
  parserOptions: {
    project: ["tsconfig.eslint.json"],
    sourceType: "module",
  },
  ignorePatterns: [
    "/lib/**/*",
    "/generated/**/*",
    "/service/radio/outsideRegionLexicon.ts",
    "/test-report/**/*",
    ".eslintrc.js",
  ],
  plugins: [
    "@typescript-eslint",
    "import",
  ],
  rules: {
    "quotes": ["error", "double"],
    "require-jsdoc": 0,
    "import/no-unresolved": 0,
    "indent": ["error", 2],
    "@typescript-eslint/no-explicit-any": 1,
    "max-len": ["error", {"code": 100, "ignoreUrls": true}],
    "max-lines": ["error", {"max": 1000, "skipBlankLines": true, "skipComments": true}],
    "max-lines-per-function": ["error", {"max": 250, "skipBlankLines": true, "skipComments": true}],
    "complexity": ["error", 30],
  },
  overrides: [
    {
      files: ["test/**/*.ts"],
      rules: {
        "max-lines": "off",
        "max-lines-per-function": "off",
        "complexity": "off",
      },
    },
    {
      files: [
        "service/dispatch/tickets/transition.ts",
        "service/dispatch/tickets/assertTransition.ts",
      ],
      rules: {
        "max-lines-per-function": "off",
        "complexity": "off",
      },
    },
    {
      files: [
        "service/dispatch/accept.ts",
        "service/dispatch/tickets/create.ts",
        "service/dispatch/tickets/destination.ts",
        "service/dispatch/tickets/read.ts",
        "service/dispatch/tickets/tow.ts",
        "service/dispatch/shop/feed.ts",
        "service/dispatch/shop/mobile.ts",
        "service/dispatch/shop/estimate.ts",
        "service/provider/crud.ts",
        "service/push/service.ts",
        "service/paymentService.ts",
        "service/radio/radioService.ts",
      ],
      rules: {"complexity": "off"},
    },
    {
      files: ["service/radio/radioExtractService.ts"],
      rules: {"max-lines": "off"},
    },
    {
      files: ["routes/dispatchRoutes.ts"],
      rules: {"max-lines-per-function": "off"},
    },
    {
      files: ["*.js"],
      parser: "espree",
      parserOptions: {
        ecmaVersion: 2020,
      },
      rules: {
        "@typescript-eslint/no-require-imports": "off",
      },
    },
  ],
};
