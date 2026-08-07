import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { Navbar } from "./navbar";
import { expectNoA11yViolations } from "../test/a11y";

describe("Navbar", () => {
  it("links to the live surfaces and NOT to the removed vaults page", () => {
    render(<Navbar />);
    expect(screen.getByRole("link", { name: /feed/i })).toHaveAttribute("href", "/feed");
    expect(screen.getByRole("link", { name: /screener/i })).toHaveAttribute("href", "/screener");
    // The forward-paper "Agent Vaults" entry is gone — no dead link.
    expect(screen.queryByText(/agent vaults/i)).toBeNull();
    expect(screen.queryByRole("link", { name: /vault/i })).toBeNull();
    for (const a of screen.getAllByRole("link")) {
      expect(a.getAttribute("href") ?? "").not.toMatch(/\/vaults/);
    }
  });

  it("has no serious/critical accessibility violations", async () => {
    const { container } = render(<Navbar />);
    await expectNoA11yViolations(container);
  });
});
