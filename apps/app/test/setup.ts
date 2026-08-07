import "@testing-library/jest-dom/vitest";
import { afterAll, afterEach, beforeAll, beforeEach } from "vitest";
import { cleanup } from "@testing-library/react";
import { server } from "./msw/server";

// Contract-faithful API mocking with MSW; NO runtime simulation mode ships.
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
beforeEach(() => {
  // Default: an authenticated session exists so session-gated live queries run.
  // Session-safety tests override this explicitly.
  window.localStorage.setItem("purp_session", "test-token");
  window.localStorage.setItem("purp_address", "0xtestowner");
});
afterEach(() => {
  cleanup();
  server.resetHandlers();
  window.localStorage.clear();
});
afterAll(() => server.close());
