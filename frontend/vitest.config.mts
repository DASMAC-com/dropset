import { defineConfig } from "vitest/config";

// The frontend's unit runner, as two projects that `vitest run` runs together.
//
// `node` is pure logic — the price/decimal conversions, the icon-source
// resolution, the market feed — because that is the class of bug that has
// actually shipped here. Part of that price logic has a Rust counterpart that
// is covered (util/src/decimals.rs); the rest of it, and all of the icon
// resolution, is covered nowhere else.
//
// `hooks` is the React lifecycle around that logic: `*.hook.test.ts(x)` files
// render a hook under jsdom with @testing-library/react, its collaborators
// mocked. It is not an integration harness: the availability-latch class of
// bug needs a live validator, which is a separate build.
//
// `.mts` because the config uses ESM syntax and package.json has no
// `"type": "module"` — a plain `.ts` here is loaded as CommonJS.
const HOOK_TESTS = "**/*.hook.test.{ts,tsx}";

// Each project's own `exclude` replaces vitest's default list rather than
// extending it, so anything that must stay unmatched has to be named here.
const EXCLUDE = ["node_modules/**", ".next/**", "dist/**", "coverage/**"];

export default defineConfig({
  resolve: {
    // Resolves the `@/*` alias from tsconfig.json so tests import modules the
    // same way the app does. Native since Vite 7; the vite-tsconfig-paths
    // plugin is no longer needed for this.
    tsconfigPaths: true,
  },
  test: {
    // Modules under lib/ read their config through lib/env, which throws on a
    // missing value for any of its three `required` vars. Unit tests must not
    // depend on a developer's .env.local (CI has none), and nothing here makes
    // a network call, so pin syntactically valid placeholders rather than
    // reachable endpoints. Every other var in lib/env has a default.
    env: {
      NEXT_PUBLIC_GET_MULTIPLE_ACCOUNTS_BATCH_SIZE: "10",
      NEXT_PUBLIC_RPC_URL: "http://127.0.0.1:8899",
      NEXT_PUBLIC_WS_URL: "ws://127.0.0.1:8900",
    },
    // Include and exclude live only in the projects: `extends` merges arrays
    // by concatenation, so a root list would leak into both.
    projects: [
      {
        extends: true,
        test: {
          name: "node",
          environment: "node",
          // `.mjs` is here for the build scripts and `.tsx` so a pure-logic
          // test in a `.tsx` file is not silently missed; a bare
          // `**/*.test.ts` would miss it. This project has no DOM: a test
          // that renders belongs in `hooks`, whose include would need
          // widening for a component test.
          include: ["**/*.test.{ts,tsx,mjs}"],
          exclude: [...EXCLUDE, HOOK_TESTS],
        },
      },
      {
        extends: true,
        test: {
          name: "hooks",
          environment: "jsdom",
          include: [HOOK_TESTS],
          exclude: EXCLUDE,
          setupFiles: ["./vitest.hooks.setup.ts"],
        },
      },
    ],
  },
});
