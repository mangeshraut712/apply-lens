import assert from "node:assert/strict"
import { test } from "node:test"
import { runInNewContext } from "node:vm"
import { asExtracted, captureTitle, extractPage, MAX_LINKS, MAX_TEXT_CHARS } from "../src/extract.js"

test("browser and host count Unicode code points like the Python scorer", () => {
  for (const prefix of [
    "a".repeat(23_999) + "😀",
    "𠮷".repeat(24_000),
    "😀".repeat(10) + "a".repeat(23_983) + " Python",
    "x".repeat(24_000),
  ]) {
    const text = prefix + " excluded"
    const document = { body: { innerText: text }, querySelectorAll: () => [] }
    // Exercise the serialized callback in isolation, as page.evaluate does.
    const page = runInNewContext(`(${extractPage.toString()})(limits)`, {
      document,
      limits: { maxText: MAX_TEXT_CHARS, maxLinks: MAX_LINKS },
    })
    assert.equal(page.text, prefix)
    assert.equal(asExtracted(page).text, prefix)
    assert.equal(asExtracted({ text, links: [] }).text, prefix)
  }
})

test("page titles stay on one line and retain whole code points", () => {
  for (const prefix of ["a".repeat(299) + "😀", "𠮷".repeat(300), "x".repeat(300)]) {
    assert.equal(captureTitle(prefix + " extra"), prefix)
  }
  assert.equal(captureTitle("東京\nDeveloper"), "東京 Developer")
})
