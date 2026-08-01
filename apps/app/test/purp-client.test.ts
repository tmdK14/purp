import { describe, expect, it } from "vitest";
import { createPurpClient, PurpApiError, liveKeys } from "@purp/client";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";

const BASE = "http://localhost:8000";

function client(token: string | null = "tok") {
  return createPurpClient({ baseUrl: BASE, getToken: () => token });
}

describe("@purp/client integration", () => {
  it("sends the bearer token and returns the typed readiness projection", async () => {
    let seenAuth: string | null = null;
    server.use(
      http.get(`${BASE}/v1/live/agents/:id/readiness`, ({ request }) => {
        seenAuth = request.headers.get("authorization");
        return HttpResponse.json({
          lifecycle_state: "DRAFT",
          readiness_state: "BLOCKED",
          display_state: "MAINNET_BLOCKED",
          environment: "mainnet",
          snapshot_version: "s1",
          blockers: [],
        });
      })
    );
    const r = await client("mytoken").get<{ readiness_state: string }>(
      "/v1/live/agents/1/readiness"
    );
    expect(seenAuth).toBe("Bearer mytoken");
    expect(r.readiness_state).toBe("BLOCKED");
  });

  it("sends the Idempotency-Key header on commands", async () => {
    let key: string | null = null;
    server.use(
      http.post(`${BASE}/v1/live/agents/:id/halt`, ({ request }) => {
        key = request.headers.get("idempotency-key");
        return HttpResponse.json({ ok: true, operation_reference: "halt:1" });
      })
    );
    await client().post("/v1/live/agents/1/halt", {
      body: { reason: "stop" },
      idempotencyKey: "idem-123",
    });
    expect(key).toBe("idem-123");
  });

  it("maps a typed error envelope to PurpApiError with a stable code", async () => {
    server.use(
      http.post(`${BASE}/v1/live/agents/:id/activation`, () =>
        HttpResponse.json(
          { error: { code: "MAINNET_BLOCKED", message: "blocked" } },
          { status: 409 }
        )
      )
    );
    await expect(
      client().post("/v1/live/agents/1/activation", { body: {}, idempotencyKey: "k" })
    ).rejects.toMatchObject({ code: "MAINNET_BLOCKED", status: 409 });
    // Type guard
    try {
      await client().post("/v1/live/agents/1/activation", { body: {}, idempotencyKey: "k" });
    } catch (e) {
      expect(e).toBeInstanceOf(PurpApiError);
    }
  });

  it("query-key factories include the agent id", () => {
    expect(liveKeys.readiness(7)).toEqual(["live", "agents", 7, "readiness"]);
  });
});
