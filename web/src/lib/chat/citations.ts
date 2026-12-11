/** Citation helpers for assistant Markdown (SPEC §7 "Citations"). */

/** Anchor prefix used to turn `[n]` markers into links the Markdown renderer maps to buttons. */
export const CITE_HREF_PREFIX = "#cite-";

const CODE_SEGMENT_RE = /(```[\s\S]*?(?:```|$)|`[^`\n]*`)/g;
const MARKER_RE = /\[(\d{1,3})\](?![(:])/g;

/** Apply `fn` to the parts of Markdown outside fenced/inline code. */
function mapOutsideCode(markdown: string, fn: (text: string) => string): string {
  return markdown
    .split(CODE_SEGMENT_RE)
    .map((part, index) => (index % 2 === 1 ? part : fn(part)))
    .join("");
}

/** Numbers of the `[n]` markers in `text` (outside code), in order of first appearance. */
export function parseCitationMarkers(text: string): number[] {
  const seen: number[] = [];
  mapOutsideCode(text, (part) => {
    for (const match of part.matchAll(/\[(\d{1,3})\](?!\()/g)) {
      const n = Number(match[1]);
      if (!seen.includes(n)) seen.push(n);
    }
    return part;
  });
  return seen;
}

/**
 * Rewrite `[n]` markers that have a citation into Markdown links `[n](#cite-n)`; markers without a
 * citation stay plain text. Adjacent markers (`[1][2]`) would otherwise parse as reference links.
 */
export function linkCitationMarkers(markdown: string, known: ReadonlySet<number>): string {
  return mapOutsideCode(markdown, (part) =>
    part.replace(MARKER_RE, (whole, digits: string) =>
      known.has(Number(digits)) ? `[${digits}](${CITE_HREF_PREFIX}${digits})` : whole,
    ),
  );
}

/** Citation number of a rewritten marker link, or null. */
export function citationFromHref(href: string | undefined): number | null {
  if (!href?.startsWith(CITE_HREF_PREFIX)) return null;
  const n = Number(href.slice(CITE_HREF_PREFIX.length));
  return Number.isInteger(n) && n > 0 ? n : null;
}

/**
 * Remove raw `[doc:<uuid>#p<n>]` tags from streamed model text (the authoritative `message.final`
 * replaces them with `[n]`), including a tag still being streamed at the end of the text.
 */
export function stripDocTags(text: string): string {
  return text
    .replace(/[ \t]*\[\s*doc:[^[\]\n]*\]/g, "")
    .replace(/[ \t]*\[\s*(?:d(?:o(?:c(?::[^[\]\n]*)?)?)?)?$/, "");
}
