"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

export default function LegacyNewAgentPage() {
  const router = useRouter();
  useEffect(() => router.replace("/create"), [router]);
  return <div className="p-12 text-sm text-muted">Opening agent launcher…</div>;
}
