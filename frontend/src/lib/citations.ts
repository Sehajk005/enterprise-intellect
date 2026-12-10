import type { Citation } from "@/api/types";

/** UI spec §7: up to 4 chips shown, then "+N more". */
export const CITATION_VISIBLE_LIMIT = 4;

type CitationParts = Pick<Citation, "filename" | "page" | "section">;

function cleanSection(section: string | null): string | null {
  if (section === null) return null;
  const t = section.trim();
  return t === "" ? null : t;
}

/** "file · p. N · section"; page and section are omitted when missing. */
export function citationLabel(c: CitationParts): string {
  return [
    c.filename,
    c.page !== null ? `p. ${c.page}` : null,
    cleanSection(c.section),
  ]
    .filter((p): p is string => p !== null && p !== "")
    .join(" · ");
}

export interface CitationDetail {
  term: "File" | "Page" | "Section";
  value: string;
}

export function citationDetails(c: CitationParts): CitationDetail[] {
  const rows: CitationDetail[] = [{ term: "File", value: c.filename }];
  if (c.page !== null) rows.push({ term: "Page", value: String(c.page) });
  const section = cleanSection(c.section);
  if (section !== null) rows.push({ term: "Section", value: section });
  return rows;
}

export function splitCitations<T>(
  items: readonly T[],
  expanded: boolean,
): { visible: readonly T[]; hidden: number } {
  if (expanded || items.length <= CITATION_VISIBLE_LIMIT)
    return { visible: items, hidden: 0 };
  return {
    visible: items.slice(0, CITATION_VISIBLE_LIMIT),
    hidden: items.length - CITATION_VISIBLE_LIMIT,
  };
}

export function moreLabel(hidden: number): string {
  return `+${hidden} more`;
}
