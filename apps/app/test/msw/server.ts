import { setupServer } from "msw/node";
import { handlers } from "./handlers";

// A single MSW server for tests. Handlers return contract-faithful shapes drawn
// from the generated OpenAPI types (see handlers.ts). This is test-only and must
// never become a runtime simulation mode.
export const server = setupServer(...handlers);
