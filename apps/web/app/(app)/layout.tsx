import { Navbar } from "@/components/navbar";

// App shell for the product pages (feed / screener / detail): fixed navbar,
// the page body owns its own scroll. The marketing landing at "/" sits outside
// this group but renders the same Navbar, so the chrome matches everywhere.
export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <Navbar className="z-30 shrink-0" />
      <main className="min-h-0 flex-1 overflow-y-auto">{children}</main>
    </div>
  );
}
