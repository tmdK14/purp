import { redirect } from "next/navigation";

// The forward-paper "Agent Vaults" performance surface has been removed: it
// presented paper-vault performance (return, vs-hold, drawdown) as an ongoing
// track record, which is not a live product. Historical strategy research now
// lives only in the separately-labeled, non-predictive backtest feature (in the
// agent app). This old URL redirects to the live feed rather than 404ing.
export default function VaultsRemovedRedirect() {
  redirect("/feed");
}
