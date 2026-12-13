import { useId, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { apiClient, type ApiClient } from "@/api/client";
import { useGenerateKeyPoints, useGenerateSummary } from "@/api/useDocument";
import type { DocumentDetailOut, KeyPoint } from "@/api/types";
import { AnswerMarkdown } from "@/components/chat/AnswerMarkdown";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { FOCUS_RING } from "@/lib/focus";
import {
  GENERATE_KEY_POINTS_LABEL,
  GENERATE_SUMMARY_LABEL,
  GENERATED_FROM_DOCUMENT_MESSAGE,
  generationErrorView,
  isInProgress,
  KEY_POINTS_TAB_LABEL,
  keyPointRefLabel,
  PREPARING_DOCUMENT_MESSAGE,
  REGENERATE_LABEL,
  RESULTS_LABEL,
  SUMMARISING_LABEL,
  SUMMARY_TAB_LABEL,
} from "@/lib/myDocuments";
import { PANEL_ACTION } from "./styles";

type Kind = "summary" | "key_points";
type Message = { text: string; tone: "note" | "error" };

const MESSAGE = "text-[12.5px] leading-[18px] [overflow-wrap:anywhere]";

function Skeleton() {
  return (
    <div data-skeleton="" className="space-y-2">
      <div className="h-4 w-full rounded-[6px] bg-subtle motion-safe:animate-pulse" />
      <div className="h-4 w-full rounded-[6px] bg-subtle motion-safe:animate-pulse" />
      <div className="h-4 w-3/4 rounded-[6px] bg-subtle motion-safe:animate-pulse" />
    </div>
  );
}

function KeyPointsList({ points }: { points: KeyPoint[] }) {
  return (
    <ol className="list-decimal space-y-3 pl-6 text-[15px] leading-6 text-fg marker:text-fg-muted">
      {points.map((p, i) => {
        const chip = keyPointRefLabel(p);
        return (
          <li key={i} className="[overflow-wrap:anywhere]">
            {p.point}
            {chip !== null && (
              <div className="mt-1">
                <span
                  data-chip=""
                  className="inline-flex items-center rounded-sm border border-border bg-subtle px-2 py-1 text-[12.5px] leading-[18px] text-fg-muted"
                >
                  {chip}
                </span>
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function Footer({
  label,
  disabled,
  onRegenerate,
}: {
  label: string;
  disabled: boolean;
  onRegenerate: () => void;
}) {
  return (
    <p className="mt-4 flex items-center gap-1 text-[12.5px] leading-[18px] text-fg-muted">
      <span>{GENERATED_FROM_DOCUMENT_MESSAGE} ·</span>
      <button
        type="button"
        aria-label={label}
        disabled={disabled}
        onClick={onRegenerate}
        className={`min-h-8 px-1 text-primary underline underline-offset-2 hover:text-primary-hover disabled:opacity-40 pointer-coarse:min-h-11 ${FOCUS_RING}`}
      >
        {REGENERATE_LABEL}
      </button>
    </p>
  );
}

export function DocumentResults({
  chatId,
  documentId,
  doc,
  client = apiClient,
}: {
  chatId: string;
  documentId: string;
  doc: DocumentDetailOut;
  client?: ApiClient;
}) {
  const sum = useGenerateSummary(documentId, chatId, client);
  const kp = useGenerateKeyPoints(documentId, chatId, client);
  const captionId = useId();
  const sumMsgId = useId();
  const kpMsgId = useId();
  const guard = useRef<Record<Kind, boolean>>({
    summary: false,
    key_points: false,
  });
  const [errors, setErrors] = useState<Record<Kind, Message | null>>({
    summary: null,
    key_points: null,
  });
  const [tab, setTab] = useState<Kind>(doc.summary ? "summary" : "key_points");

  const ready = doc.status === "ready";
  const inProgress = isInProgress(doc.status);
  const summary = doc.summary ?? null;
  const points = doc.key_points ?? null;
  const pending: Record<Kind, boolean> = {
    summary: sum.isPending,
    key_points: kp.isPending,
  };

  async function run(kind: Kind, regenerate: boolean) {
    if (guard.current[kind]) return;
    guard.current[kind] = true;
    setErrors((e) => ({ ...e, [kind]: null }));
    setTab(kind);
    try {
      if (kind === "summary") await sum.mutateAsync({ regenerate });
      else await kp.mutateAsync({ regenerate });
    } catch (err) {
      setErrors((e) => ({ ...e, [kind]: generationErrorView(err) }));
    } finally {
      guard.current[kind] = false;
    }
  }

  const visible: Kind[] = [
    ...(summary || pending.summary ? (["summary"] as const) : []),
    ...(points || pending.key_points ? (["key_points"] as const) : []),
  ];
  const selected = visible.includes(tab) ? tab : visible[0];

  const describedBy = (kind: Kind) => {
    if (inProgress) return captionId;
    return errors[kind] ? (kind === "summary" ? sumMsgId : kpMsgId) : undefined;
  };

  const message = (kind: Kind, id: string) => {
    const m = errors[kind];
    if (m === null) return null;
    return m.tone === "note" ? (
      <p id={id} className={`${MESSAGE} text-fg-muted`}>
        {m.text}
      </p>
    ) : (
      <p id={id} role="alert" className={`${MESSAGE} text-danger`}>
        {m.text}
      </p>
    );
  };

  const button = (kind: Kind) => {
    const busy = pending[kind];
    const label =
      kind === "summary"
        ? busy
          ? SUMMARISING_LABEL
          : GENERATE_SUMMARY_LABEL
        : GENERATE_KEY_POINTS_LABEL;
    return (
      <Button
        type="button"
        variant="outline"
        size="lg"
        disabled={!ready || busy}
        aria-busy={busy ? "true" : undefined}
        aria-describedby={describedBy(kind)}
        onClick={() => void run(kind, false)}
        className={`${PANEL_ACTION} gap-2`}
      >
        {busy && (
          <Loader2
            strokeWidth={1.75}
            aria-hidden="true"
            className="size-[18px] animate-spin motion-reduce:animate-none"
          />
        )}
        {label}
      </Button>
    );
  };

  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        {button("summary")}
        {button("key_points")}
      </div>
      {inProgress && (
        <p id={captionId} className="text-[12.5px] leading-[18px] text-warning">
          {PREPARING_DOCUMENT_MESSAGE}
        </p>
      )}
      {message("summary", sumMsgId)}
      {message("key_points", kpMsgId)}

      {selected !== undefined && (
        <Tabs
          value={selected}
          onValueChange={(v) => setTab(v as Kind)}
          className="mt-4"
        >
          <TabsList aria-label={RESULTS_LABEL}>
            {visible.includes("summary") && (
              <TabsTrigger value="summary">{SUMMARY_TAB_LABEL}</TabsTrigger>
            )}
            {visible.includes("key_points") && (
              <TabsTrigger value="key_points">
                {KEY_POINTS_TAB_LABEL}
              </TabsTrigger>
            )}
          </TabsList>
          {visible.includes("summary") && (
            <TabsContent value="summary">
              {pending.summary ? (
                <Skeleton />
              ) : (
                summary && (
                  <div className="font-serif text-[16.5px] leading-[27px] text-fg">
                    <AnswerMarkdown content={summary.summary} />
                  </div>
                )
              )}
              {summary && (
                <Footer
                  label="Regenerate summary"
                  disabled={pending.summary}
                  onRegenerate={() => void run("summary", true)}
                />
              )}
            </TabsContent>
          )}
          {visible.includes("key_points") && (
            <TabsContent value="key_points">
              {pending.key_points ? (
                <Skeleton />
              ) : (
                points && <KeyPointsList points={points.points} />
              )}
              {points && (
                <Footer
                  label="Regenerate key points"
                  disabled={pending.key_points}
                  onRegenerate={() => void run("key_points", true)}
                />
              )}
            </TabsContent>
          )}
        </Tabs>
      )}
    </div>
  );
}
