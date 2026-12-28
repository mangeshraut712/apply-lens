import { oneLine } from "./net.js"

export const MAX_TEXT_CHARS = 24_000
export const MAX_LINKS = 100

export function captureTitle(title: string): string {
  const limit = 300
  // Allow two UTF-16 units per code point before clipping the cleaned title.
  return Array.from(oneLine(title, undefined, limit * 2)).slice(0, limit).join("")
}

export function extractPage({ maxText, maxLinks }: { maxText: number; maxLinks: number }) {
  // This callback runs in the page without access to module helpers.
  // Bound the input before counting code points as Python does.
  const raw = document.body?.innerText ?? ""
  const text = Array.from(raw.slice(0, maxText * 2)).slice(0, maxText).join("")
  const anchors = document.querySelectorAll<HTMLAnchorElement | HTMLAreaElement | SVGAElement>(
    "a[href], area[href], svg a[*|href]",
  )
  const links: string[] = []
  const positions = new Map<string, number>()
  for (const node of anchors) {
    if (links.length >= maxLinks) {
      break
    }
    // SVG anchors expose an SVGAnimatedString, not a resolved URL string.
    let href = node.href
    if (typeof href !== "string") {
      // The browser resolves href before xlink:href on older diagrams.
      const path = href?.baseVal
      if (!path) continue
      try {
        href = new URL(path, node.baseURI).href
      } catch {
        continue
      }
    }
    if (!href) continue
    // The planner visits a document once regardless of its section links.
    // Keep an original URL for validation, preferring a shorter fragment.
    const key = href.split("#", 1)[0]
    const position = positions.get(key)
    if (position !== undefined) {
      if (href.length < links[position].length) links[position] = href
      continue
    }
    positions.set(key, links.length)
    links.push(href)
  }
  return { text, links }
}

export function asExtracted(value: unknown): { text: string; links: string[] } {
  if (typeof value !== "object" || value === null) {
    throw new Error("page extraction returned an unexpected value")
  }
  const record = value as { text?: unknown; links?: unknown }
  if (typeof record.text !== "string" || !Array.isArray(record.links)) {
    throw new Error("page extraction returned an unexpected value")
  }
  const links: string[] = []
  for (const link of record.links) {
    if (typeof link !== "string") {
      continue
    }
    links.push(link)
    if (links.length >= MAX_LINKS) {
      break
    }
  }
  const prefix = record.text.slice(0, MAX_TEXT_CHARS * 2)
  return { text: Array.from(prefix).slice(0, MAX_TEXT_CHARS).join(""), links }
}
