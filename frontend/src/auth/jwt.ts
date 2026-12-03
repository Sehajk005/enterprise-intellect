/** Reads the `sub` claim without verifying it: used only to compare two tokens. */
export function subOf(jwt: string | null): string | null {
  if (!jwt) return null;
  try {
    const part = jwt.split(".")[1];
    if (!part) return null;
    const claims: unknown = JSON.parse(
      atob(part.replace(/-/g, "+").replace(/_/g, "/")),
    );
    const sub = (claims as { sub?: unknown } | null)?.sub;
    return typeof sub === "string" || typeof sub === "number"
      ? String(sub)
      : null;
  } catch {
    return null;
  }
}
