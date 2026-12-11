/**
 * Locate a citation snippet in a page's text for `<mark>` highlighting. Snippets are whitespace-
 * flattened, may start/end with "…" and may be cut mid-word, so matching is whitespace-insensitive,
 * then case-insensitive, then falls back to the longest matching run of whole words.
 */

type Normalized = { text: string; map: number[] };

/** Collapse whitespace runs to one space, keeping a map from normalized to original indices. */
function normalize(source: string): Normalized {
  let text = "";
  const map: number[] = [];
  let pendingSpace = false;
  for (let i = 0; i < source.length; i++) {
    const ch = source[i];
    if (/\s/.test(ch)) {
      pendingSpace = text.length > 0;
      continue;
    }
    if (pendingSpace) {
      text += " ";
      map.push(i - 1);
      pendingSpace = false;
    }
    text += ch;
    map.push(i);
  }
  return { text, map };
}

const MIN_WORDS = 4;

function locate(haystack: string, needle: string): [number, number] | null {
  if (!needle) return null;
  let index = haystack.indexOf(needle);
  if (index < 0) index = haystack.toLowerCase().indexOf(needle.toLowerCase());
  return index < 0 ? null : [index, index + needle.length];
}

/** `[start, end)` range of the snippet in `pageText` (original indices), or null. */
export function findSnippetRange(pageText: string, snippet: string): [number, number] | null {
  const page = normalize(pageText);
  const parts = snippet
    .split("…")
    .map((part) => part.replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .sort((a, b) => b.length - a.length);
  if (parts.length === 0) return null;
  const cleaned = parts[0];
  const toOriginal = ([start, end]: [number, number]): [number, number] => [
    page.map[start],
    page.map[end - 1] + 1,
  ];

  const direct = locate(page.text, cleaned);
  if (direct) return toOriginal(direct);

  // Drop possibly cut words at both ends, then search the longest run of words that matches.
  const words = cleaned.split(" ").slice(1, -1);
  for (let size = words.length; size >= MIN_WORDS; size--) {
    for (let start = 0; start + size <= words.length; start++) {
      const found = locate(page.text, words.slice(start, start + size).join(" "));
      if (found) return toOriginal(found);
    }
  }
  return null;
}
