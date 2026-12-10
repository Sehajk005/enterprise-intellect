import { useEffect, useRef, useState } from "react";
import { FileText } from "lucide-react";
import type { Citation } from "@/api/types";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  CITATION_VISIBLE_LIMIT,
  citationDetails,
  citationLabel,
  moreLabel,
  splitCitations,
} from "@/lib/citations";
import { FOCUS_RING } from "@/lib/focus";

const CHIP =
  "inline-flex min-h-8 max-w-full items-center gap-1 rounded-sm border border-border bg-subtle px-2 py-1 text-[12.5px] leading-[18px] text-fg-muted hover:text-fg pointer-coarse:min-h-11";

function CitationChip({ citation }: { citation: Citation }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className={`${CHIP} ${FOCUS_RING}`}>
          <FileText size={16} strokeWidth={1.75} aria-hidden="true" />
          <span className="truncate">{citationLabel(citation)}</span>
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        collisionPadding={16}
        aria-label="Source details"
        className="w-72 max-w-[calc(100vw-32px)] rounded-[10px] border border-border bg-surface p-3 text-fg shadow-(--shadow-overlay) ring-0 duration-150 motion-reduce:animate-none"
      >
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 font-sans text-[12.5px] leading-[18px]">
          {citationDetails(citation).map((d) => (
            <div key={d.term} className="contents">
              <dt className="text-fg-muted">{d.term}</dt>
              <dd className="min-w-0 [overflow-wrap:anywhere]">{d.value}</dd>
            </div>
          ))}
        </dl>
      </PopoverContent>
    </Popover>
  );
}

export function CitationList({
  citations,
}: {
  citations: readonly Citation[];
}) {
  const [expanded, setExpanded] = useState(false);
  const listRef = useRef<HTMLUListElement>(null);
  const focusRevealed = useRef(false);
  useEffect(() => {
    if (!expanded || !focusRevealed.current) return;
    focusRevealed.current = false;
    listRef.current
      ?.querySelectorAll<HTMLButtonElement>(":scope > li > button")
      [CITATION_VISIBLE_LIMIT]?.focus();
  }, [expanded]);
  if (citations.length === 0) return null;
  const { visible, hidden } = splitCitations(citations, expanded);
  return (
    <ul
      ref={listRef}
      aria-label="Sources"
      className="mt-3 flex animate-in flex-wrap gap-2 font-sans duration-150 fade-in-0 motion-reduce:animate-none"
    >
      {visible.map((c, i) => (
        <li
          key={`${c.document_id}:${c.page ?? "-"}:${i}`}
          className="max-w-full"
        >
          <CitationChip citation={c} />
        </li>
      ))}
      {hidden > 0 && (
        <li>
          <button
            type="button"
            aria-expanded="false"
            onClick={() => {
              focusRevealed.current = true;
              setExpanded(true);
            }}
            className={`${CHIP} ${FOCUS_RING}`}
          >
            {moreLabel(hidden)}
          </button>
        </li>
      )}
    </ul>
  );
}
