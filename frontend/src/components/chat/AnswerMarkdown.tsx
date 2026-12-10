import Markdown, { type Components } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import { FOCUS_RING } from "@/lib/focus";
import { ANSWER_SANITIZE_SCHEMA, rehypeRawToText } from "@/lib/markdown";

const HEADING = "font-sans text-base leading-6 font-semibold";

/** react-markdown passes the hast `node`; it must not reach the DOM. */
function clean<T extends { node?: unknown }>(props: T): Omit<T, "node"> {
  const rest = { ...props };
  delete rest.node;
  return rest;
}

const COMPONENTS: Components = {
  h1: (p) => <h1 {...clean(p)} className={HEADING} />,
  h2: (p) => <h2 {...clean(p)} className={HEADING} />,
  h3: (p) => <h3 {...clean(p)} className={HEADING} />,
  h4: (p) => <h4 {...clean(p)} className={HEADING} />,
  h5: (p) => <h5 {...clean(p)} className={HEADING} />,
  h6: (p) => <h6 {...clean(p)} className={HEADING} />,
  strong: (p) => <strong {...clean(p)} className="font-semibold" />,
  ul: (p) => <ul {...clean(p)} className="list-disc space-y-1 pl-6" />,
  ol: (p) => <ol {...clean(p)} className="list-decimal space-y-1 pl-6" />,
  code: (p) => (
    <code
      {...clean(p)}
      className="rounded-sm bg-subtle px-1 font-mono text-[16.5px] leading-[27px]"
    />
  ),
  pre: (p) => (
    <pre
      {...clean(p)}
      className="overflow-x-auto rounded-[10px] bg-subtle p-3 font-mono text-[15px] leading-6 [&_code]:bg-transparent [&_code]:p-0 [&_code]:text-[15px] [&_code]:leading-6"
    />
  ),
  blockquote: (p) => (
    <blockquote
      {...clean(p)}
      className="border-l-2 border-border pl-4 text-fg-muted"
    />
  ),
  a: (p) => (
    <a
      {...clean(p)}
      target="_blank"
      rel="noopener noreferrer"
      className={`text-primary underline underline-offset-2 hover:text-primary-hover ${FOCUS_RING}`}
    />
  ),
  hr: (p) => <hr {...clean(p)} className="border-border" />,
};

export function AnswerMarkdown({ content }: { content: string }) {
  return (
    <div data-markdown="" className="space-y-4">
      <Markdown
        rehypePlugins={[
          rehypeRawToText,
          [rehypeSanitize, ANSWER_SANITIZE_SCHEMA],
        ]}
        components={COMPONENTS}
      >
        {content}
      </Markdown>
    </div>
  );
}
