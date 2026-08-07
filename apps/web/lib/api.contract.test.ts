// @vitest-environment node
//
// The API client is exercised in a NODE environment (not jsdom): apps/web's
// getJson uses an AbortController, and jsdom's AbortSignal is rejected by Node's
// fetch. Node env keeps fetch + AbortController consistent so MSW can intercept.
import { describe, expect, it } from "vitest";
import { api } from "./api";
import { marketRow, venue } from "../test/msw/handlers";

describe("apps/web API client (contract-faithful MSW)", () => {
  it("markets() returns rows matching the MarketRow contract", async () => {
    const rows = await api.markets({ sort_by: "quality" });
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ symbol: marketRow.symbol, venue: marketRow.venue, rank: 1 });
    // Contract fields the UI depends on are present and correctly typed.
    expect(typeof rows[0].quality_score).toBe("number");
    expect(Array.isArray(rows[0].status_tags)).toBe(true);
  });

  it("venues() returns the Venue contract", async () => {
    const venues = await api.venues();
    expect(venues).toEqual([venue]);
  });

  it("no longer exposes the removed paper-vault marketplace methods", () => {
    const client = api as unknown as Record<string, unknown>;
    expect(client.strategies).toBeUndefined();
    expect(client.strategyDetail).toBeUndefined();
    expect(client.strategyCandles).toBeUndefined();
  });
});
