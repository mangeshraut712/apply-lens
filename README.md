# Apply Lens

[![CI](https://github.com/mangeshraut712/apply-lens/actions/workflows/ci.yml/badge.svg)](https://github.com/mangeshraut712/apply-lens/actions/workflows/ci.yml)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Python](https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Solari](https://img.shields.io/badge/Solari-browser%20%2B%20sandbox-0F172A)](https://docs.getsolari.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[Compare the sample posting](https://mangeshraut712.github.io/apply-lens/)

Job postings are marketing. The live product is the evidence.

Run the [full CLI locally](#run).

Apply Lens opens a **stealth Solari cloud browser** (residential US egress, session recording), reads a posting the way a candidate would, opens the company site, follows a few product and docs links there, then scores the JD against that capture inside a **Solari sandbox**. The report tells you what the company actually ships, which JD skills never appear on the site, and interview questions grounded in the live pages.

Built for the [Pinetree / Solari SWE intern challenge](https://x.com/harrychow_/status/2094437473912844480) by [Mangesh Raut](https://mangeshraut712.github.io/mangeshrautarchive/).

<img src="docs/screenshots/01-cli-run.png" alt="Apply Lens CLI: stealth browser capture then sandbox report with a 7.8 support score" width="900" />

<p>
<img src="docs/screenshots/02-report.png" alt="Apply Lens report: JD tech vs live-site tech, missing skills, interview questions" width="440" />
&nbsp;
<img src="docs/screenshots/03-report-json.png" alt="Apply Lens report.json from the sandbox scorer" width="440" />
</p>

<sub>Screenshots from a real <code>src/score.py</code> run against <a href="docs/fixtures/">docs/fixtures</a> (the same scorer the Solari sandbox executes). Replay with <code>npm run score:fixtures</code> — no API key required.</sub>

Select a technology in the sample posting and compare the product excerpt. A missing mention leaves an open question about internal use.

Check the sample at 320 and 781 CSS pixels wide with text enlarged to 200%.
Select Playwright. The heading, SDK package names and interview question
should wrap inside their panels without horizontal scrolling.

To check keyboard navigation, tab to a technology and press Enter or Space.
The focus outline should remain visible on the selected term. Tab to the next
term and check that the outline moves while the selection stays in place.
If Tab skips buttons in Safari on macOS, use Option+Tab.

[Captured examples](docs/fixtures) · [CLI entry point](index.ts) · [Scoring tests](tests)

## Why this, not a resume

People waste weeks applying to roles whose public product does not match the posting. I wanted something I would use this week: paste a URL, get a truth report, decide whether to apply.

Harry asked for a use case people truly need. This is that.

## What Solari is doing here

| Piece | Why a laptop browser is not enough |
| --- | --- |
| `@solarisdk/browser` stealth + `proxy: "us"` | Careers and docs sites often treat datacenter crawlers differently than a person at home |
| Session recording | Replay the exact pages the score was built from |
| `@solarisdk/sdk` sandbox | Untrusted scoring code and captured pages stay off your machine |

Cookbook fork: https://github.com/mangeshraut712/solari-cookbook

## Run

```bash
# key from https://console.getsolari.com  (docs: http://docs.getsolari.com)
export SOLARI_API_KEY=slr_live_...

npm install
npx tsx index.ts --url https://docs.getsolari.com
```

If the posting is on a job board and the product is elsewhere:

```bash
npx tsx index.ts --url 'https://job-board.example/role' --company https://docs.getsolari.com
```

With no `--company`, the company page is the posting's origin. That page is opened in addition to the posting. Apply Lens then follows up to three links on the company site whose path looks like docs, product, pricing, changelog, blog, about, careers, engineering, SDK, or API — including links the posting itself makes to that site. A link like `/Developer%20API` matches the word API and keeps its original URL. Distinct pages take priority over trailing-slash variants of product links. If a slot remains, a variant can supply text missing from an earlier capture. Variants of the posting itself are skipped. If the company page redirects from HTTP to HTTPS on the same host, links are selected from the HTTPS site. A redirect that leaves the requested host is not captured. A bare URL without `--url`, or a repeated flag, is an error.

Score the checked-in fixtures without Solari (same Python the sandbox runs). Scoring uses a private temporary directory, so a leftover or symlinked `/tmp/apply-lens` cannot change the result:

```bash
npm run score:fixtures
```

## Output

Only each page’s URL, title and text go into its scoring file. Links stay with the browser navigation step.

HTML anchors, image map areas and inline SVG links share the page limit of 100 distinct link URLs. Relative SVG links resolve against the document base, including older `xlink:href` links. If both attributes are present, `href` wins. Links to sections of one page share a slot, while different query strings keep separate slots.

- Page capture and scoring both keep the first 24,000 Unicode code points. Titles use the same rule with a limit of 300 code points. The character 😀 counts once.

- The scorer compares full normalized page URLs before shortening them to 300 characters for display. Pages that differ only after that cutoff still count separately.
- The scorer ignores soft hyphens and rejoins known technology labels and buzzwords split by invisible word joiners. For example, with `|` standing for a joiner, `Python|C|+|+` matches Python and C++, while `machine|learning` keeps two separate words. Captured character counts still reflect the original text.
- Each technology summary shows up to 24 labels. When more are detected, Markdown shows the count and JSON includes `jd_tech_total` or `product_tech_total` for that summary. The score and both gap lists still use all labels.
- Support score: token overlap between the posting and live pages after normalizing known technology aliases. For example, `AI agent` and `AI agents` match without creating a gap in either direction. C++ standard labels such as C++17 and C++20 count once as C++ for language overlap. Compact Python labels such as Python3, Python3.12+ and Python3.12.1 count as Python for overlap. The scorer matches .NET with dotnet and keeps it separate from phrases like “net sales”. The lists retain the original labels so you can check version requirements separately.
- Repeated product URLs count once. If a first capture has no usable words, the report uses the first retry with usable text and shows that capture’s title and URL. A repeat of the posting never counts as product evidence.
- If the posting or product capture has no usable text, the Markdown report marks the comparison as unscored. The JSON report keeps a numeric score of zero for compatibility. Check the verdict before interpreting that score. Neither report lists gaps without evidence from both sides.
- The verdict counts distinct missing technologies. If the posting mentions both React and React.js and the product mentions neither, the report shows both spellings and counts one gap.
- Standalone navigation lines such as `Go back`, `← Go back` and `Go to main content →` do not establish Go experience. A separate `Go` heading or a sentence such as `We use Go to build APIs` still counts.
- Tech in the JD vs tech on the site
- Skills listed in the posting that never appear on the product
- Buzzwords in the posting (included in the markdown report and in `report.json`)
- A technology followed by `-based`, `-powered`, `-backed` or `-compatible` counts as a mention. The sample’s Playwright-compatible APIs mention Playwright without establishing that the team uses it internally. For example, `React.js-based` matches React. When every part is a known technology, a pair such as `Python–Django` or `React+Node.js` counts as two mentions. A line break or space after the plus in `React+ Node.js` keeps both mentions. Other hyphenated words such as `go-to` stay intact. A directly negated label such as `non-React.js-based`, `not React.js` or `not “React.js”` adds neither a technology nor a scoring term. A hyphen before a quoted label, as in `non-“React.js”-based`, also works. A single pair of backticks can quote a label. Spaces and trailing sentence punctuation inside the quotes are allowed, including `।`, `॥`, `。`, `！` and `？`. A separate positive mention still counts. The idiom `no-go` and filenames such as `not-found.js` count as ordinary words, while `no Go` excludes the language.
- Explicit denials such as `we do not use Python` and `it doesn't use Python, Java, or Go` exclude the named technologies. Contractions also accept curly, modifier-letter and fullwidth apostrophes. A colon after `use` also works, as in `We do not use: Python or Java`. Both `Why not use Python?` and `we do not use Python exclusively` still count as mentions.
- A pair such as `neither Python nor Node.js` excludes both recognized labels from the score. Longer lists such as `neither Python, Java, nor Go` and `neither Python nor Java nor Go` also exclude the named technologies. Each label can be quoted individually, as in “neither ‘Python’ nor Node.js”. Spaces and trailing punctuation inside the quotes are allowed. A separate mention of Python still counts.
- Interview questions derived from the live site, not from the JD template

## Stack

TypeScript, Playwright-compatible Solari browsers, Python 3 in a Solari microVM.

[Repository guide](REPOSITORY_GUIDE.md) · [Contributing](CONTRIBUTING.md) · [Agent instructions](AGENTS.md)
