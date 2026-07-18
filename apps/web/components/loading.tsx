import { DualArc } from "./dual-arc";
import { cn } from "@/lib/utils";

/** Spinner.
 *
 * Size is an inline style, not a class: `cn` here is a plain join (no
 * tailwind-merge), so a default `h-8 w-8` would silently win over a caller's
 * `h-4 w-4` depending on stylesheet order. Colour is left unset so it inherits
 * through `currentColor` — wrap it, or pass a `text-*` class.
 */
function Spinner({ className, size = 32 }: { className?: string; size?: number }) {
  return <DualArc className={className} style={{ width: size, height: size }} />;
}

/** Centred spinner in the site's standard card slot — the shape every page's
 *  loading state already occupied, so it drops in without shifting layout. */
function Loading({ className }: { className?: string }) {
  return (
    <div
      className={cn(
        "flex items-center justify-center rounded-xl border border-edge bg-card p-10 text-accent",
        className,
      )}
    >
      <Spinner />
    </div>
  );
}

export { Loading, Spinner };
