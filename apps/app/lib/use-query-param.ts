"use client";
import { useEffect, useState } from "react";
/** Read a URL query param client-side (avoids the useSearchParams Suspense
 * requirement under static export). Returns null on the server/first paint. */
export function useQueryParam(name: string): string | null {
  const [value, setValue] = useState<string | null>(null);
  useEffect(() => {
    const read = () => setValue(new URLSearchParams(window.location.search).get(name));
    read();
    window.addEventListener("popstate", read);
    return () => window.removeEventListener("popstate", read);
  }, [name]);
  return value;
}
