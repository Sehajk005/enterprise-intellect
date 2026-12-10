import { defaultSchema, type Options as SanitizeSchema } from "rehype-sanitize";

interface HastLikeNode {
  type: string;
  value?: string;
  children?: HastLikeNode[];
}

function rawToText(node: HastLikeNode): void {
  if (node.type === "raw") node.type = "text";
  if (node.children) for (const child of node.children) rawToText(child);
}

/**
 * Rehype plugin: every `raw` (HTML) node becomes a `text` node at any depth,
 * so rehype-sanitize keeps the HTML as literal text instead of dropping it.
 */
export function rehypeRawToText(): (tree: HastLikeNode) => void {
  return (tree) => rawToText(tree);
}

/** GitHub-style default schema minus `img` (no remote loads from answer text). */
export const ANSWER_SANITIZE_SCHEMA: SanitizeSchema = {
  ...defaultSchema,
  tagNames: (defaultSchema.tagNames ?? []).filter((t) => t !== "img"),
};
