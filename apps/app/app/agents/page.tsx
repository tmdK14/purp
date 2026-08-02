import { redirect } from "next/navigation";

// Legacy paper-era workspace route. The live agents list is now the home page,
// so this redirects there instead of showing a stale "unavailable" stub.
export default function LegacyAgentsRedirect() {
  redirect("/");
}
