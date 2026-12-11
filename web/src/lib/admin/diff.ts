export type DiffLineKind = "meta" | "hunk" | "add" | "remove" | "context";

export type DiffLine = { kind: DiffLineKind; text: string };

/** Classify the lines of a unified diff (file headers, hunk headers, additions, removals, context). */
export function classifyDiff(diff: string): DiffLine[] {
  if (!diff) return [];
  return diff.split("\n").map((text): DiffLine => {
    if (text.startsWith("+++") || text.startsWith("---")) return { kind: "meta", text };
    if (text.startsWith("@@")) return { kind: "hunk", text };
    if (text.startsWith("+")) return { kind: "add", text };
    if (text.startsWith("-")) return { kind: "remove", text };
    return { kind: "context", text };
  });
}
