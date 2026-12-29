#!/usr/bin/env python3
"""Score a job description against product pages captured in this sandbox."""

from __future__ import annotations

import argparse
import contextlib
import errno
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict
from urllib.parse import urlsplit, urlunsplit

# Sandbox contract: index.ts writes captures here. `npm run score:fixtures`
# passes a private --root and does not use this shared path.
_DEFAULT_ROOT = "/tmp/apply-lens"  # noqa: S108
MAX_PAGE_BYTES = 512 * 1024
MAX_TEXT_CHARS = 24_000
MAX_PAGES = 32
_TECH_LIST_LIMIT = 24

STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "your",
    "you",
    "are",
    "our",
    "will",
    "have",
    "has",
    "was",
    "were",
    "been",
    "being",
    "into",
    "onto",
    "over",
    "under",
    "about",
    "than",
    "then",
    "them",
    "they",
    "their",
    "there",
    "here",
    "what",
    "when",
    "where",
    "which",
    "who",
    "how",
    "why",
    "not",
    "but",
    "can",
    "all",
    "any",
    "more",
    "most",
    "other",
    "also",
    "just",
    "like",
    "use",
    "using",
    "used",
    "work",
    "working",
    "role",
    "team",
    "join",
    "across",
    "within",
    "including",
    "plus",
    "etc",
    "via",
    "per",
    "each",
    "both",
}

_CPP_STANDARDS = {"c++98", "c++03", "c++11", "c++14", "c++17", "c++20", "c++23", "c++26"}
_CPP_STANDARDS |= {f"{label}+" for label in _CPP_STANDARDS}

# Match compact major and minor labels, not package names such as python3-dev.
_PYTHON_VERSIONS = {"python2", "python3", "python2.7"}
_PYTHON_VERSIONS.update(f"python3.{minor}" for minor in range(16))
_PYTHON_VERSIONS |= {f"{label}+" for label in _PYTHON_VERSIONS}

_VERSION_LABELS = _CPP_STANDARDS | _PYTHON_VERSIONS

TECH = {
    "python",
    ".net",
    "dotnet",
    *_PYTHON_VERSIONS,
    "java",
    "typescript",
    "javascript",
    "golang",
    "rust",
    "c++",
    *_CPP_STANDARDS,
    "react",
    "nextjs",
    "next.js",
    "vue",
    "node",
    "fastapi",
    "django",
    "spring",
    "aws",
    "gcp",
    "azure",
    "kubernetes",
    "docker",
    "terraform",
    "postgres",
    "postgresql",
    "mysql",
    "redis",
    "mongodb",
    "kafka",
    "graphql",
    "grpc",
    "playwright",
    "puppeteer",
    "llm",
    "rag",
    "mcp",
    "agent",
    "agents",
    "sandbox",
    "browser",
    "chrome",
    "cdp",
    "nosql",
    "sqlite",
    "nodejs",
    "reactjs",
    "vuejs",
    "k8s",
    "node.js",
    "react.js",
    "vue.js",
}

# Spellings already in TECH (and go in _SHORT_TECH) that name the same tool.
_TECH_ALIASES = {
    **dict.fromkeys(_PYTHON_VERSIONS, "python"),
    **dict.fromkeys(_CPP_STANDARDS, "c++"),
    "dotnet": ".net",
    "reactjs": "react",
    "react.js": "react",
    "vuejs": "vue",
    "vue.js": "vue",
    "nextjs": "next.js",
    "nodejs": "node",
    "node.js": "node",
    "postgresql": "postgres",
    "k8s": "kubernetes",
    "golang": "go",
    "agents": "agent",
}


def _is_python_patch(word: str) -> bool:
    # Require a supported major.minor prefix and a complete numeric patch.
    minor, _, patch = word.removesuffix("+").rpartition(".")
    return (
        "." in minor and minor in _PYTHON_VERSIONS and not minor.endswith("+")
        and patch.isascii() and patch.isdigit()
    )


def _canonical_tech(word: str) -> str:
    if _is_python_patch(word):
        return "python"
    return _TECH_ALIASES.get(word, word)


def _normalized_tokens(words: Iterable[str]) -> set[str]:
    return {_canonical_tech(word) for word in words if not _negated_tech(word)}


_SHORT_TECH = frozenset({"go", "c#", "f#"})
# Keep the leading period on .NET without treating "net sales" as a technology.
_LABEL_WORD = r"(?:[a-z0-9]|\.(?=net(?![a-z0-9])))[a-z0-9.+#-]+"
_TOKEN_RE = re.compile(_LABEL_WORD)
# Browser innerText puts block navigation controls on their own lines.
# Never consume a line break after a standalone Go heading.
_NAV_EDGE = r"[ \t\u00a0\u2190\u2192\u2039\u203a]*"
_GO_NAVIGATION = re.compile(
    rf"^{_NAV_EDGE}go[ \t\u00a0]+(?:back|home|"
    r"(?:back[ \t\u00a0]+)?to[ \t\u00a0]+(?:the[ \t\u00a0]+)?"
    r"(?:main[ \t\u00a0]+content|home(?:page)?|docs|documentation|dashboard|"
    rf"(?:previous|next)[ \t\u00a0]+page))[.!]?{_NAV_EDGE}\r?$",
    re.MULTILINE,
)
_WRAPPED_PLUS = re.compile(rf"(?<![a-z0-9.+#-])({_LABEL_WORD})\+(?=\s+({_LABEL_WORD}))")
# Browser innerText retains both discretionary breaks and invisible word joiners.
_COMPOUND_DASHES = str.maketrans("\u2010\u2011\u2013", "---", "\u00ad")
_TECH_MODIFIER = r"(?:based|powered|backed|compatible)"
_TECH_MODIFIER_RE = re.compile(
    rf"(?<![a-z0-9.+#-])({_LABEL_WORD})-"
    rf"{_TECH_MODIFIER}(?![a-z0-9+#-]|\.[a-z0-9])"
)
_PAGE_NAME = re.compile(r"page-(\d+)\.json")
# JSON escapes can decode to lone surrogates, which UTF-8 reports cannot encode.
_CONTROL_RE = re.compile(
    r"[\x00-\x1f\x7f\u0080-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\ud800-\udfff]+"
)
_DASHES = str.maketrans(
    {
        "\u00ad": None,
        "\u2010": " ",
        "\u2011": " ",
        "\u2012": " ",
        "\u2013": " ",
        "\u2014": " ",
        "\u2212": " ",
        "-": " ",
        "/": " ",
        "_": " ",
    }
)

_BUZZ_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        label,
        re.compile(rf"(?<![a-z0-9])(?:{expr})(?![a-z0-9])"),
    )
    for label, expr in (
        ("world class", r"world\s+class"),
        ("fast paced", r"fast\s+paced"),
        ("ninja", r"ninjas?"),
        ("rockstar", r"rock\s*stars?"),
        ("disrupt", r"disrupt(?:ions?|ing|ive|ed|s)?"),
        ("synergy", r"synerg(?:y|ies|istic)"),
        ("10x", r"10x"),
        ("unlimited pto", r"unlimited\s+pto"),
    )
)

_AGREE = "JD and live product roughly agree."
_DIVERGE = "JD and live product diverge — read the site before you apply."
_NO_POSTING_TEXT = "The posting had no usable text — recapture it before comparing it to the site."
_NO_PRODUCT = "No live product pages were captured — capture the company site before you apply."
_NO_PRODUCT_TEXT = "Live product pages had no usable text — the site may have blocked capture."


class ScoreError(Exception):
    """A capture could not be scored safely."""


class CapturedPage(TypedDict):
    url: str
    title: str
    text: str


class PageSummary(TypedDict):
    url: str
    title: str
    chars: int


class Report(TypedDict):
    job_url: str
    job_title: str
    pages_captured: list[PageSummary]
    support_score: float
    jd_tech: list[str]
    product_tech: list[str]
    jd_tech_total: NotRequired[int]
    product_tech_total: NotRequired[int]
    listed_in_jd_missing_on_site: list[str]
    on_site_not_in_jd: list[str]
    buzzwords: list[str]
    interview_questions: list[str]
    verdict: str


@dataclass(frozen=True, slots=True)
class CliConfig:
    root: Path


def _known_label(word: str) -> bool:
    return word in TECH or word in _SHORT_TECH or _is_python_patch(word)


def _technology_parts(word: str) -> list[str]:
    # Only split a stack when every component is a known label. A filename
    # or an ordinary compound ending in .js is not enough to infer a stack.
    # A single plus can separate labels, but the plus signs in C++ cannot.
    parts = re.split(r"-|(?<=[a-z0-9#])\+(?=[a-z0-9]|\.net)", word)
    if all(_known_label(part) for part in parts):
        return parts
    return []


_MAX_LABEL_CHARS = max(map(len, TECH | _SHORT_TECH))


def _minimum_pattern(version: str) -> str:
    # Allow invisible breaks inside a label, including its optional patch number.
    pattern = r"\u2060*".join(map(re.escape, version))
    if version in _PYTHON_VERSIONS and "." in version:
        pattern += r"(?:\u2060*\.(?:\u2060*[0-9])+)?"
    return pattern + r"\u2060*\+"


_MINIMUM_VERSION_BREAK = re.compile(
    "(" + "|".join(
        _minimum_pattern(version)
        for version in sorted(_VERSION_LABELS) if not version.endswith("+")
    ) + r")\u2060+"
)


def _resolve_joiners(text: str) -> str:
    """Rejoin known labels without turning separate words into a new token."""
    if "\u2060" not in text:
        return text

    # A break within example.net must not turn its suffix into a standalone skill.
    text = re.sub(r"(?<=[a-z0-9])\u2060*\.\u2060*n\u2060*e\u2060*t(?![a-z0-9])", ".net", text)

    def resolve(match: re.Match[str]) -> str:
        run = match[0]
        if "\u2060" not in run:
            return run
        joined = run.replace("\u2060", "")
        label = joined.rstrip(".") if joined.startswith(".net") else joined.strip(".")
        # Prefer a valid spaced spelling (rock star) over collapsing two words.
        spaced = run.replace("\u2060", " ")
        for _, pattern in _BUZZ_PATTERNS:
            if pattern.fullmatch(spaced.strip(".")):
                return spaced
            if pattern.fullmatch(label):
                return joined
        if _technology_parts(label):
            # Preserve a minimum version's final plus before a word boundary.
            # Other pluses can still separate stacks such as React+Node.js.
            if "+\u2060" in run and ("c++" in label or "python" in label):
                run = _MINIMUM_VERSION_BREAK.sub(r"\1 ", run)
                return run.replace("\u2060", "")
            return joined
        # A joiner can separate words and also split a label in the same run.
        # Keep the longest known label without joining ordinary neighbours.
        pieces = re.split(r"\u2060+", run)
        words = []
        start = 0
        while start < len(pieces):
            word = candidate = pieces[start]
            stop = start + 1
            for end in range(stop, len(pieces)):
                if len(candidate) >= _MAX_LABEL_CHARS:
                    break
                candidate += pieces[end]
                key = candidate.rstrip(".")
                if _known_label(key):
                    word, stop = candidate, end + 1
            # A split stack can follow an unrelated word boundary.
            if (words and words[-1].endswith("+") and words[-1] not in _VERSION_LABELS
                    and not _is_python_patch(words[-1])
                    and _technology_parts(words[-1] + word)):
                word = words.pop() + word
            words.append(word)
            start = stop
        return " ".join(words)

    return re.sub(r"[a-z0-9.+#\u2060]+", resolve, text)


_CLOSING_QUOTE = {"`": "`", '"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}
# An apostrophe before a word can start a contraction or a possessive.
_QUOTE_TRAIL = r"\s,;:!?\u2026\u0964\u0965\u3002\uff01\uff1f"
_QUOTE_END = re.compile(rf"""[.{_QUOTE_TRAIL}]*(["`\u201d]|['\u2019](?!\w))""")
_QUOTED_PAIR_WORD = "|".join(
    rf"{opening}\s*{_LABEL_WORD}[{_QUOTE_TRAIL}]*{closing}(?![\w+#-]|\.[a-z0-9])\.*"
    for opening, closing in _CLOSING_QUOTE.items()
)
_LIST_LABEL = rf"(?:{_LABEL_WORD}|{_QUOTED_PAIR_WORD})"
_NOR_ITEM = re.compile(rf",?\s+nor\s+({_LIST_LABEL})")
_NEITHER_NOR = re.compile(
    rf"(?<![a-z0-9.+#-])neither\s+({_LIST_LABEL}(?:,\s*{_LIST_LABEL})*)"
    rf"((?:{_NOR_ITEM.pattern})+)"
)
_OR_ITEM = re.compile(rf",?\s+or\s+({_LIST_LABEL})")
# Require the auxiliary so "Why not use Python?" stays positive. Only
# extend across commas when an explicit "or" completes the list.
_NONUSE = re.compile(
    rf"(?<![a-z0-9.+#-])do(?:es)?(?:\s+not|n['\u2019\u02bc\uff07]t)\s+use(?:\s*[:\uff1a]\s*|\s+)"
    rf"({_LIST_LABEL}(?:(?:,\s*{_LIST_LABEL})+(?=,?\s+or\s+{_LIST_LABEL}))?)"
    rf"((?:{_OR_ITEM.pattern})*)"
)
_EXCLUSIVE_USE = re.compile(
    r"\s+(?:exclusively|alone|only|solely|by\s+(?:itself|themselves)|on\s+(?:its|their)\s+own)\b"
)
_LABEL_NEGATION = re.compile(
    r"""(?<![a-z0-9.+#-])(non|not|no)(?:\s+|-(?=["'`\u201c\u2018]))"""
    rf"""(?:(["'`\u201c\u2018])\s*)?({_LABEL_WORD})"""
    rf"""(?:(?:[{_QUOTE_TRAIL}][.{_QUOTE_TRAIL}]*)?(["'`\u201d\u2019])"""
    rf"""-{_TECH_MODIFIER}(?![a-z0-9+#-]|\.[a-z0-9]))?"""
)


def _strip_tech_modifier(word: str) -> str:
    return re.sub(rf"-{_TECH_MODIFIER}$", "", word)


def _negated_tech(word: str) -> bool:
    # Quoted and spaced phrases were validated before tokenization. For hyphenated
    # identifiers require known labels: a suffix alone also matches not-found.js.
    if word.startswith(("no ", "not ", "non ")):
        return True
    prefix, dash, label = word.partition("-")
    if not dash or prefix not in {"non", "not", "no"} or word == "no-go":
        return False
    return bool(_technology_parts(_strip_tech_modifier(label)))


def tokens(text: str) -> set[str]:
    """Return significant lowercase tokens from ``text``."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    found: set[str] = set()
    # Strip modifiers only from recognized labels. Ordinary compounds,
    # package names and negations such as "Python-free" stay intact.
    # Both passes must agree on compound boundaries, including mixed hyphens.
    lowered = _resolve_joiners(text.lower().translate(_COMPOUND_DASHES))

    lowered = _GO_NAVIGATION.sub("", lowered)

    def separate_stack(match: re.Match[str]) -> str:
        # Treat a line break after a separator like spaces on both sides.
        # Keep the plus in minimum versions and leave unknown compounds alone.
        left, right = match.groups()
        if _technology_parts(match[0]) or not _technology_parts(left):
            return match[0]
        right = right.rstrip(".")
        if not _technology_parts(_strip_tech_modifier(right)) and not (
            right.endswith("+") and _technology_parts(right[:-1])
        ):
            return match[0]
        return left

    lowered = _WRAPPED_PLUS.sub(separate_stack, lowered)

    def keep_negation(match: re.Match[str]) -> str:
        # Use a space so both no Go and no-"Go" remain distinct from the idiom no-go.
        # A quote around a longer phrase need not negate its first word.
        # Consume an outer modifier without attaching it to the label.
        # In '"not React"-based' the quote encloses the whole negation.
        prefix, quote, word, closing = match.groups()
        if quote and closing:
            if closing != _CLOSING_QUOTE[quote]:
                return match[0]
        elif quote:
            end = _QUOTE_END.match(match.string, match.end())
            if not end or end[1] != _CLOSING_QUOTE[quote]:
                return match[0]
        word = word.rstrip(".")
        label = _strip_tech_modifier(word)
        if not (_is_tech(label) or _technology_parts(label)):
            return match[0]
        found.add(f"{prefix} {word}")
        return " "

    def keep_negated_list(match: re.Match[str]) -> str:
        # "We don't use Python alone" still describes a Python stack.
        # Inspect the full match so a list cannot backtrack to a shorter denial.
        if (
            match.re is _NONUSE
            and not match[0].endswith(".")
            and _EXCLUSIVE_USE.match(match.string, match.end())
        ):
            return match[0]

        # Read whole labels so punctuation inside quotes never separates items.
        def label(word: str) -> str:
            word = word.rstrip(".")
            if word[0] not in _CLOSING_QUOTE:
                return word
            return re.sub(rf"[.{_QUOTE_TRAIL}]+$", "", word[1:-1].lstrip())

        words = [label(item) for item in re.findall(_LIST_LABEL, match[1])]
        if not all(_technology_parts(_strip_tech_modifier(word)) for word in words):
            return match[0]
        end = 0
        continuation = _OR_ITEM if match.re is _NONUSE else _NOR_ITEM
        for item in continuation.finditer(match[2]):
            word = label(item[1])
            if not _technology_parts(_strip_tech_modifier(word)):
                # Preserve a valid pair before an unrelated continuation.
                if not end and match.re is _NEITHER_NOR:
                    return match[0]
                break
            words.append(word)
            end = item.end()
        return " ".join(f"not {word}" for word in words) + match[2][end:]

    lowered = _NEITHER_NOR.sub(keep_negated_list, lowered)
    lowered = _NONUSE.sub(keep_negated_list, lowered)
    lowered = _LABEL_NEGATION.sub(keep_negation, lowered)
    lowered = _TECH_MODIFIER_RE.sub(
        lambda m: m[1] if _is_tech(m[1]) or _technology_parts(m[1]) else m[0], lowered
    )
    for match in _TOKEN_RE.finditer(lowered):
        word = match.group(0).rstrip(".")
        if not word or word in STOP:
            continue
        if ("-" in word or "+" in word) and (parts := _technology_parts(word)):
            found.update(parts)
        elif len(word) > 2 or word in _SHORT_TECH:
            found.add(word)
    return found


def load_pages(root: Path) -> list[CapturedPage]:
    """Load ``page-<n>.json`` captures from ``root`` in numeric order."""
    directory = _validate_root(root)
    matches: list[tuple[int, str]] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                match = _PAGE_NAME.fullmatch(entry.name)
                if match is None:
                    continue
                matches.append((int(match.group(1)), entry.name))
    except OSError as exc:
        raise ScoreError("could not read capture directory") from exc
    if not matches:
        raise ScoreError("no captured pages")
    matches.sort()
    indexes = [index for index, _name in matches]
    if len(indexes) != len(set(indexes)):
        raise ScoreError("duplicate page index")
    if len(matches) > MAX_PAGES:
        raise ScoreError(f"too many captured pages ({len(matches)}); limit is {MAX_PAGES}")
    pages: list[CapturedPage] = []
    for _index, name in matches:
        path = directory / name
        parsed = _load_page_json(path)
        pages.append(_normalize_page(parsed, name))
    return pages


def build_report(pages: Sequence[Mapping[str, object]]) -> Report:
    """Score ``pages[0]`` as the posting and the rest as the live product."""
    normalized = [
        _normalize_page(page, f"page-{index:02d}.json") for index, page in enumerate(pages)
    ]
    deduped = _dedupe_pages(normalized)
    if not deduped:
        raise ScoreError("no captured pages")
    if len(deduped) > MAX_PAGES:
        raise ScoreError(f"too many captured pages ({len(deduped)}); limit is {MAX_PAGES}")

    job = deduped[0]
    product = deduped[1:]
    jd_tok = tokens(job["text"])
    prod_tok: set[str] = set()
    for page in product:
        prod_tok.update(tokens(page["text"]))

    jd_tech = _tech_list(jd_tok)
    prod_tech = _tech_list(prod_tok)
    # Use the same alias-normalized keys for the technology lists and score.
    # Ordinary words are unchanged, and source spellings remain in the report.
    prod_keys = _normalized_tokens(prod_tok)
    jd_keys = _normalized_tokens(jd_tok)
    missing = (
        sorted(word for word in jd_tech if _canonical_tech(word) not in prod_keys)
        if prod_tok
        else []
    )
    extra = sorted(word for word in prod_tech if _canonical_tech(word) not in jd_keys)
    overlap = jd_keys & prod_keys
    support = round(100 * len(overlap) / max(len(jd_keys), 1), 1)
    verdict = _verdict(len(product), prod_tok, support, missing)

    questions = _questions(prod_tech, missing)
    report: Report = {
        "job_url": _one_line(job["url"]),
        "job_title": job["title"],
        "pages_captured": [
            {"url": _one_line(page["url"]), "title": page["title"], "chars": len(page["text"])}
            for page in deduped
        ],
        "support_score": support,
        "jd_tech": jd_tech[:_TECH_LIST_LIMIT],
        "product_tech": prod_tech[:_TECH_LIST_LIMIT],
        "listed_in_jd_missing_on_site": missing,
        "on_site_not_in_jd": extra if jd_tok else [],
        "buzzwords": _buzzwords(job["text"]),
        "interview_questions": questions,
        "verdict": verdict if jd_tok else _NO_POSTING_TEXT,
    }
    if len(jd_tech) > _TECH_LIST_LIMIT:
        report["jd_tech_total"] = len(jd_tech)
    if len(prod_tech) > _TECH_LIST_LIMIT:
        report["product_tech_total"] = len(prod_tech)
    return report


def _tech_summary(labels: list[str], total: int | None) -> str:
    summary = ", ".join(labels) or "_(none detected)_"
    if total is not None and total > len(labels):
        return f"{summary} _(showing {len(labels)} of {total})_"
    return summary


def render_markdown(report: Report) -> str:
    """Render ``report`` as the markdown file the CLI prints."""
    unscored = report["verdict"] in {_NO_POSTING_TEXT, _NO_PRODUCT, _NO_PRODUCT_TEXT}
    score = "_(not scored)_" if unscored else report["support_score"]
    empty_comparison = "_(not compared)_" if unscored else "_(none)_"
    lines = [
        "# Apply Lens report",
        "",
        f"**Posting:** {report['job_title']}  ",
        f"**URL:** {report['job_url']}  ",
        f"**Support score:** {score}  ",
        f"**Verdict:** {report['verdict']}",
        "",
        "## Tech listed in the posting",
        _tech_summary(report["jd_tech"], report.get("jd_tech_total")),
        "",
        "## Tech visible on the live site",
        _tech_summary(report["product_tech"], report.get("product_tech_total")),
        "",
        "## In the JD, missing from the site",
        ", ".join(report["listed_in_jd_missing_on_site"]) or empty_comparison,
        "",
        "## On the site, missing from the JD",
        ", ".join(report["on_site_not_in_jd"]) or empty_comparison,
        "",
        "## Buzzwords in the posting",
        ", ".join(report["buzzwords"]) or "_(none)_",
        "",
        "## Interview questions from the live product",
    ]
    lines.extend(f"- {question}" for question in report["interview_questions"])
    return "\n".join(lines) + "\n"


def write_reports(root: Path, report: Report) -> None:
    """Atomically write ``report.json`` and ``report.md`` inside ``root``."""
    directory = _validate_root(root)
    _atomic_write(directory / "report.json", json.dumps(report, indent=2))
    _atomic_write(directory / "report.md", render_markdown(report))


def parse_args(argv: list[str] | None = None) -> CliConfig:
    """Parse CLI arguments. ``APPLY_LENS_ROOT`` overrides the default directory."""
    parser = argparse.ArgumentParser(
        description="Score a job description against captured product pages."
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Directory of page-N.json captures (default: APPLY_LENS_ROOT or the sandbox dir)",
    )
    namespace = parser.parse_args(argv)
    chosen = namespace.root
    if chosen is not None and not chosen.strip():
        parser.error("--root requires a non-blank directory")
    if chosen is None:
        chosen = os.environ.get("APPLY_LENS_ROOT", "").strip() or _DEFAULT_ROOT
    return CliConfig(root=Path(chosen))


def main(argv: list[str] | None = None) -> None:
    """Load captures from ``--root``, write the report, and print the markdown."""
    config = parse_args(argv)
    try:
        pages = load_pages(config.root)
        report = build_report(pages)
        write_reports(config.root, report)
    except ScoreError as exc:
        raise SystemExit(str(exc)) from None
    print(render_markdown(report))


def _tech_list(words: set[str]) -> list[str]:
    return sorted(word for word in words if _is_tech(word))


def _is_tech(word: str) -> bool:
    if " " in word or word.startswith(("non-", "not-", "no-")):
        return False
    return _known_label(word) or word.endswith((".js", ".ts"))


def _verdict(product_pages: int, prod_tok: set[str], support: float, missing: list[str]) -> str:
    if product_pages == 0:
        return _NO_PRODUCT
    if not prod_tok:
        return _NO_PRODUCT_TEXT
    if support >= 18 and len(_normalized_tokens(missing)) <= 3:
        return _AGREE
    return _DIVERGE


def _questions(prod_tech: list[str], missing: list[str]) -> list[str]:
    questions: list[str] = []
    if prod_tech:
        questions.append(
            f"Walk me through how you use {prod_tech[0]} in production, not in a take-home."
        )
    if missing:
        questions.append(
            "The posting lists "
            f"{missing[0]} but the live site does not. Where does that work actually live?"
        )
    questions.append("What would a new hire ship in week one that a customer would notice?")
    questions.append("Which metric tells you this product has product-market fit?")
    return questions


def _buzzwords(text: str) -> list[str]:
    haystack = _normalize_buzz(text)
    return [label for label, pattern in _BUZZ_PATTERNS if pattern.search(haystack)]


def _normalize_buzz(text: str) -> str:
    lowered = _CONTROL_RE.sub(" ", text.lower()).translate(_DASHES)
    return re.sub(r"\s+", " ", _resolve_joiners(lowered))


def _normalize_page(raw: object, name: str) -> CapturedPage:
    if not isinstance(raw, Mapping):
        raise ScoreError(f"{name}: page must be a JSON object")
    text = _field_str(raw.get("text"), name, "text")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
    return {
        "url": _public_url(_field_str(raw.get("url"), name, "url")),
        "title": _one_line(_field_str(raw.get("title"), name, "title")),
        "text": text,
    }


def _field_str(value: object, name: str, field: str) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    raise ScoreError(f"{name}: {field} must be a string")


def _dedupe_pages(pages: list[CapturedPage]) -> list[CapturedPage]:
    positions: dict[str, int] = {}
    unique: list[CapturedPage] = []
    for index, page in enumerate(pages):
        key = _canonical_url_key(page["url"])
        if not key:
            key = f"\0{index}"
        position = positions.get(key)
        if position is None:
            positions[key] = len(unique)
            unique.append(page)
        elif position != 0 and not tokens(unique[position]["text"]) and tokens(page["text"]):
            # Keep the posting fixed. A retry can supply missing product evidence.
            unique[position] = page
    return unique


def _public_url(value: str) -> str:
    """Drop credentials so a capture cannot echo a password into the report."""
    # Keep the full identity through loading and deduplication. Clip only for display.
    cleaned = _one_line(value, limit=None)
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return cleaned
    if parts.username is None and parts.password is None:
        return cleaned
    if parts.scheme not in {"http", "https"} or parts.hostname is None:
        # Cannot rebuild the host safely, but the credentials must still go.
        bare = parts.netloc.rpartition("@")[2]
        return urlunsplit((parts.scheme, bare, parts.path, parts.query, ""))
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    try:
        port = parts.port
    except ValueError:
        # urlsplit accepts ":abc" or ":99999" and only .port raises. Keep the
        # authority as written, minus the credentials.
        netloc = parts.netloc.rpartition("@")[2]
    else:
        netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))


def _canonical_url_key(url: str) -> str:
    """Identity for dedupe: host case, default ports, and a trailing slash."""
    cleaned = url.strip()
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return cleaned.rstrip("/")
    if parts.scheme not in {"http", "https"} or parts.hostname is None:
        return cleaned.rstrip("/")
    try:
        port = parts.port
    except ValueError:
        # An unparseable port cannot be normalized; treat the URL as opaque.
        return cleaned.rstrip("/")
    host = parts.hostname.lower()
    default_port = (parts.scheme == "http" and port in {None, 80}) or (
        parts.scheme == "https" and port in {None, 443}
    )
    if ":" in host:
        host = f"[{host}]"
    netloc = host if default_port else f"{host}:{port}"
    path = parts.path.rstrip("/")
    key = f"{parts.scheme.lower()}://{netloc}{path}"
    if parts.query:
        key = f"{key}?{parts.query}"
    return key


def _one_line(value: str, limit: int | None = 300) -> str:
    cleaned = _CONTROL_RE.sub(" ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if limit is None or len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def _validate_root(root: Path) -> Path:
    if not isinstance(root, Path):
        raise ScoreError("capture directory must be a path")
    try:
        candidate = root.expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ScoreError("capture directory is not usable") from exc
    raw = os.fspath(candidate)
    if "\x00" in raw:
        raise ScoreError("capture directory is not usable")
    if candidate.is_symlink():
        raise ScoreError("capture directory must not be a symlink")
    if not candidate.exists():
        raise ScoreError(f"capture directory not found: {_one_line(str(candidate))}")
    if not candidate.is_dir():
        raise ScoreError(f"capture directory is not a directory: {_one_line(str(candidate))}")
    return candidate


def _load_page_json(path: Path) -> object:
    data = _read_regular_file(path)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ScoreError(f"{path.name}: not valid UTF-8") from exc
    try:
        return json.loads(text)
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ScoreError(f"{path.name}: invalid JSON") from exc


def _read_regular_file(path: Path) -> bytes:
    """Read a regular file without following a symlink in the final path component.

    O_NONBLOCK keeps a FIFO from blocking open() before the regular-file check runs.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ScoreError(f"{path.name}: refusing to follow a symlink") from exc
        raise ScoreError(f"{path.name}: unreadable") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ScoreError(f"{path.name}: not a regular file")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_PAGE_BYTES:
                raise ScoreError(f"{path.name}: file exceeds {MAX_PAGE_BYTES} bytes")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _atomic_write(path: Path, content: str) -> None:
    """Write ``content`` without following an existing symlink at ``path``."""
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=os.fspath(path.parent),
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError as exc:
        raise ScoreError(f"could not write {path.name}") from exc
    finally:
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


__all__ = [
    "MAX_PAGES",
    "MAX_PAGE_BYTES",
    "MAX_TEXT_CHARS",
    "CapturedPage",
    "CliConfig",
    "Report",
    "ScoreError",
    "build_report",
    "load_pages",
    "main",
    "parse_args",
    "render_markdown",
    "tokens",
    "write_reports",
]


if __name__ == "__main__":
    main()
