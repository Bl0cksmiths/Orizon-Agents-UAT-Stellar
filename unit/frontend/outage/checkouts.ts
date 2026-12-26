import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/** A sibling product repo's checkout, or null when there is none. */
export function siblingRepo(
  name: string,
  env: string,
  marker: string,
): string | null {
  const named = process.env[env];
  if (named) return path.resolve(named);
  for (let dir = path.dirname(fileURLToPath(import.meta.url)); ; dir = path.dirname(dir)) {
    const candidate = path.join(dir, name);
    if (existsSync(path.join(candidate, marker))) return candidate;
    if (dir === path.dirname(dir)) return null;
  }
}
