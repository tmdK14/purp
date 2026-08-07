import { http, HttpResponse } from "msw";
import type { Schemas } from "@purp/client";

const BASE = "http://localhost:8000";

// Contract-faithful fixtures typed against the generated schema, so a drift in
// the backend contract surfaces as a TypeScript error here.
const readiness: Schemas["LiveReadinessOut"] = {
  lifecycle_state: "TESTNET_READY",
  readiness_state: "BLOCKED",
  display_state: "MAINNET_BLOCKED",
  environment: "mainnet",
  snapshot_version: "snap-abc",
  blockers: [
    {
      code: "SIGNING_DOMAIN_VERIFICATION",
      status: "BLOCKED",
      evidence_ref: null,
      last_checked: "2026-08-02T00:00:00Z",
      externally_verifiable: true,
      blocked_required: true,
      user_action_available: false,
    },
    {
      code: "EMAIL_VERIFIED",
      status: "PENDING",
      evidence_ref: null,
      last_checked: "2026-08-02T00:00:00Z",
      externally_verifiable: false,
      blocked_required: false,
      user_action_available: true,
    },
  ],
};

export const handlers = [
  http.get(`${BASE}/v1/live/agents`, () =>
    HttpResponse.json([] as Schemas["LiveAgentSummaryOut"][])
  ),
  http.get(`${BASE}/v1/live/agents/:id/readiness`, () => HttpResponse.json(readiness)),
];
