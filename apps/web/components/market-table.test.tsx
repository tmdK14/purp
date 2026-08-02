import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MarketTable } from "./market-table";
import { marketRow } from "../test/msw/handlers";
import { expectNoA11yViolations } from "../test/a11y";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
}));

describe("MarketTable", () => {
  it("renders a contract-shaped market row", () => {
    render(<MarketTable rows={[marketRow]} />);
    expect(screen.getByText("BTC")).toBeInTheDocument();
  });

  it("shows an honest empty state (no fabricated rows) when there is no data", () => {
    render(<MarketTable rows={[]} />);
    expect(screen.getByText(/No markets match/i)).toBeInTheDocument();
  });

  it("has no serious/critical accessibility violations", async () => {
    const { container } = render(<MarketTable rows={[marketRow]} />);
    await expectNoA11yViolations(container);
  });
});
