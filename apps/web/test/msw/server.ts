import { setupServer } from "msw/node";
import { handlers } from "./handlers";
// Contract-faithful handlers (test-only; never a runtime simulation mode).
export const server = setupServer(...handlers);
