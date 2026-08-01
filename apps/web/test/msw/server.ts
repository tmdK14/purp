import { setupServer } from "msw/node";
// Contract-faithful handlers (test-only; never a runtime simulation mode).
export const server = setupServer();
