/** Join class names, dropping falsy values.
 *
 * Deliberately dependency-free — the shadcn `cn` pulls in clsx + tailwind-merge to
 * resolve conflicting Tailwind utilities, which nothing here needs: components
 * using this take colour from `currentColor` and size from the caller, so the base
 * and override classes never collide.
 */
export function cn(...classes: (string | false | null | undefined)[]): string {
  return classes.filter(Boolean).join(" ");
}
