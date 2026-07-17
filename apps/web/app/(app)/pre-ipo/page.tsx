import { redirect } from "next/navigation";

// Pre-IPO now lives inside the Feed as a tab. Keep the old URL working for
// bookmarks and inbound links rather than letting it 404.
export default function PreIpoRedirect() {
  redirect("/feed?bucket=pre_ipo");
}
