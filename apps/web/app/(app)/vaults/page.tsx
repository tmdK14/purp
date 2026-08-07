import { redirect } from "next/navigation";

// The legacy "Agent Vaults" performance surface has been removed: it presented
// an archived vault-performance estate (return, vs-hold, drawdown) as an ongoing
// track record, which is not a live product. Historical strategy research now
// lives only in the separately-labeled, non-predictive backtest feature (in the
// agent app). This old URL redirects to the live feed rather than 404ing.
export default function VaultsRemovedRedirect() {
  redirect("/feed");
}
