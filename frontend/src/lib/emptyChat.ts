export const EMPTY_CHAT_HINT = "Ask anything about company policies.";
export const EXAMPLES_LABEL = "Example questions";
export const EXAMPLE_QUESTIONS: readonly string[] = [
  "How many days of casual leave do employees get?",
  "What are the core hours for remote work?",
  "How soon must I report a security incident?",
];

export type TimeOfDay = "morning" | "afternoon" | "evening";

export function timeOfDay(now: Date): TimeOfDay {
  const h = now.getHours();
  if (h >= 5 && h < 12) return "morning";
  if (h >= 12 && h < 18) return "afternoon";
  return "evening";
}

export function firstNameFromEmail(
  email: string | null | undefined,
): string | null {
  if (!email) return null;
  const at = email.lastIndexOf("@");
  const local = at >= 0 ? email.slice(0, at) : email;
  const part = local.split(/[._+\-0-9]+/).find((p) => /[A-Za-z]/.test(p));
  if (part === undefined) return null;
  return part.charAt(0).toUpperCase() + part.slice(1).toLowerCase();
}

export function greeting(email: string | null | undefined, now: Date): string {
  const base = `Good ${timeOfDay(now)}`;
  const name = firstNameFromEmail(email);
  return name === null ? base : `${base}, ${name}`;
}
