import { redirect } from "next/navigation";

// Removed together with the vaults list (the forward-paper vault detail: NAV
// curve, return figures, and historical trade log). Old deep links redirect to
// the live feed instead of 404ing.
export default function VaultDetailRemovedRedirect() {
  redirect("/feed");
}
