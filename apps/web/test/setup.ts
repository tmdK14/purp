import "@testing-library/jest-dom/vitest";
import { afterAll, afterEach, beforeAll } from "vitest";
import { cleanup } from "@testing-library/react";
import { server } from "./msw/server";

// "error" surfaces any request the tests forgot to mock instead of letting it
// silently hit a real backend.
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  // cleanup touches the DOM; skip it in the node-environment contract tests.
  if (typeof document !== "undefined") cleanup();
  server.resetHandlers();
});
afterAll(() => server.close());
