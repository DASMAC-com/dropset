import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// @testing-library/react sets itself up only when it finds vitest's globals,
// which this runner leaves off, so this file does that setup by hand.

// Without it React never warns about an update outside act(), so a test that
// lets one slip would pass silently.
(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

// Unmount after each test; otherwise a hook a test rendered stays mounted
// into the next one, its retains, listeners and poll chains still alive.
afterEach(cleanup);
