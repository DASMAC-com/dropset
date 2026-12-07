import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// @testing-library/react unmounts after each test only when it finds a global
// `afterEach`, and this runner leaves vitest's globals off. Without this, a
// hook a test rendered stays mounted into the next one: its effects keep
// their retains, listeners and poll chains alive.
afterEach(cleanup);
