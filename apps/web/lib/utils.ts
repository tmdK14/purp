import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

/** Join class names, resolving conflicting Tailwind utilities last-wins.
 *
 * The merge is the point, not a nicety: components pasted in from shadcn/magicui
 * carry opinionated base classes (`px-6 py-3`, `rounded-2xl`) that a caller is
 * expected to override. With a plain join both survive and stylesheet order —
 * not call order — silently decides the winner.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
