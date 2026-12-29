"""Behavior tests for the Apply Lens scorer."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from score import (
    MAX_PAGE_BYTES,
    MAX_PAGES,
    ScoreError,
    build_report,
    load_pages,
    main,
    parse_args,
    render_markdown,
    tokens,
    write_reports,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "fixtures"

JD_TECH = [
    "aws",
    "azure",
    "django",
    "gcp",
    "graphql",
    "grpc",
    "java",
    "kafka",
    "kubernetes",
    "mcp",
    "playwright",
    "spring",
    "terraform",
    "typescript",
]
PRODUCT_TECH = [
    "agents",
    "browser",
    "cdp",
    "chrome",
    "llm",
    "playwright",
    "puppeteer",
    "python",
    "python3",
    "rag",
    "sandbox",
    "typescript",
]


def _page(url: str, title: str, text: str) -> dict[str, object]:
    return {"url": url, "title": title, "text": text}


def _write_page(directory: Path, name: str, payload: object) -> None:
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")


def test_tokens_drop_stopwords_and_keep_short_tech() -> None:
    found = tokens("The team will use Go and C# plus Python.")
    assert "the" not in found
    assert "team" not in found
    assert "use" not in found
    assert found >= {"go", "c#", "python"}


def test_tokens_reject_non_strings() -> None:
    with pytest.raises(TypeError):
        tokens(None)  # type: ignore[arg-type]


def test_tokens_large_input_stays_fast() -> None:
    text = "python " * 20_000
    started = time.perf_counter()
    found = tokens(text)
    assert time.perf_counter() - started < 0.5
    assert "python" in found


def test_fixture_report_matches_checked_in_capture() -> None:
    report = build_report(load_pages(FIXTURES))
    assert report["support_score"] == 7.8
    assert report["job_url"] == "https://jobs.example.com/staff-platform-engineer"
    assert report["job_title"] == "Staff Platform Engineer — stealth AI infra (Series B)"
    assert [page["chars"] for page in report["pages_captured"]] == [540, 473, 390]
    assert report["jd_tech"] == JD_TECH
    assert report["product_tech"] == PRODUCT_TECH
    assert report["listed_in_jd_missing_on_site"] == [
        "aws",
        "azure",
        "django",
        "gcp",
        "graphql",
        "grpc",
        "java",
        "kafka",
        "kubernetes",
        "mcp",
        "spring",
        "terraform",
    ]
    assert report["on_site_not_in_jd"] == [
        "agents",
        "browser",
        "cdp",
        "chrome",
        "llm",
        "puppeteer",
        "python",
        "python3",
        "rag",
        "sandbox",
    ]
    assert report["buzzwords"] == [
        "world class",
        "fast paced",
        "ninja",
        "rockstar",
        "disrupt",
        "synergy",
        "10x",
        "unlimited pto",
    ]
    assert report["interview_questions"] == [
        "Walk me through how you use agents in production, not in a take-home.",
        "The posting lists aws but the live site does not. Where does that work actually live?",
        "What would a new hire ship in week one that a customer would notice?",
        "Which metric tells you this product has product-market fit?",
    ]
    assert report["verdict"] == "JD and live product diverge — read the site before you apply."
    markdown = render_markdown(report)
    assert markdown.startswith("# Apply Lens report\n")
    assert "**Support score:** 7.8  \n" in markdown
    assert "## Buzzwords in the posting\n" in markdown
    assert "world class" in markdown
    assert "roughly agree" not in markdown


def test_missing_product_pages_do_not_score_as_agreement() -> None:
    report = build_report(
        [_page("https://jobs.example/role", "Role", "We use Kubernetes and Kafka in production.")]
    )
    assert report["support_score"] == 0.0
    assert report["verdict"] == (
        "No live product pages were captured — capture the company site before you apply."
    )
    assert "roughly agree" not in report["verdict"]


def test_empty_product_text_does_not_fall_back_to_the_posting() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "We use Kubernetes and Kafka."),
            _page("https://example.com/product", "Product", " \n\t"),
        ]
    )
    assert report["support_score"] == 0.0
    assert report["verdict"] == (
        "Live product pages had no usable text — the site may have blocked capture."
    )


@pytest.mark.parametrize("product_text", [None, "  ", "the and with"])
def test_unavailable_product_cannot_establish_missing_skills(product_text: str | None) -> None:
    pages = [_page("https://jobs.example/role", "Role", "Python and Kubernetes")]
    if product_text is not None:
        pages.append(_page("https://example.com/docs", "Docs", product_text))
    report = build_report(pages)

    assert report["jd_tech"] == ["kubernetes", "python"]
    assert report["listed_in_jd_missing_on_site"] == []
    assert not any("live site does not" in q for q in report["interview_questions"])
    markdown = render_markdown(report)
    assert "**Support score:** _(not scored)_" in markdown
    assert markdown.count("_(not compared)_") == 2


def test_usable_product_without_shared_skills_still_scores_zero() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "Python"),
            _page("https://example.com/docs", "Docs", "Analytics dashboard"),
        ]
    )
    assert report["listed_in_jd_missing_on_site"] == ["python"]
    assert "**Support score:** 0.0" in render_markdown(report)


def test_duplicate_product_url_is_not_scored_twice() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "Kubernetes and Kafka and Terraform"),
            _page("https://jobs.example/role/", "Same", "Python sandbox browser agents"),
            _page("https://example.com/docs", "Docs", "Python sandbox"),
        ]
    )
    assert [page["url"] for page in report["pages_captured"]] == [
        "https://jobs.example/role",
        "https://example.com/docs",
    ]
    assert "python" in report["product_tech"]
    assert "kubernetes" in report["listed_in_jd_missing_on_site"]


@pytest.mark.parametrize("first_text", ["", "  ", "the and with"])
def test_first_usable_product_capture_replaces_empty_duplicate(first_text: str) -> None:
    job = _page("https://jobs.example/role", "Role", "Python Kafka")
    docs = _page("https://example.com/docs", "Docs", "Python")
    other = _page("https://example.com/sdk", "SDK", "Kafka")
    report = build_report([
        job,
        _page("https://EXAMPLE.com:443/docs/#top", "Loading", first_text),
        other,
        docs,
        _page("https://example.com/docs/", "Later", "Java"),
    ])

    assert report == build_report([job, docs, other])
    assert report["listed_in_jd_missing_on_site"] == []


def test_duplicate_of_empty_posting_cannot_supply_job_or_product_evidence() -> None:
    job = _page("https://jobs.example/role", "Role", "")
    product = _page("https://example.com/docs", "Docs", "Python")
    duplicate = _page("https://jobs.example/role/", "Retry", "Kafka")

    assert build_report([job, duplicate, product]) == build_report([job, product])


def test_agree_when_posting_and_product_share_tech() -> None:
    text = "python typescript react kubernetes docker"
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", text),
            _page("https://example.com/product", "Product", text),
        ]
    )
    assert report["support_score"] == 100.0
    assert report["listed_in_jd_missing_on_site"] == []
    assert report["verdict"] == "JD and live product roughly agree."


def test_alias_spellings_are_not_reported_as_missing_or_extra() -> None:
    report = build_report(
        [
            _page(
                "https://jobs.example/role",
                "Role",
                "We use React, Kubernetes, PostgreSQL, Node, Vue, and Next.js.",
            ),
            _page(
                "https://example.com/product",
                "Product",
                "Built with React.js, K8s, Postgres, Node.js, Vue.js, and Nextjs.",
            ),
        ]
    )
    assert report["listed_in_jd_missing_on_site"] == []
    assert report["on_site_not_in_jd"] == []
    assert "react" in report["jd_tech"]
    assert "react.js" in report["product_tech"]
    assert "kubernetes" in report["jd_tech"]
    assert "k8s" in report["product_tech"]
    assert report["support_score"] == 100.0
    assert report["verdict"] == "JD and live product roughly agree."


@pytest.mark.parametrize("job, product", [("agent", "agents"), ("agents", "agent")])
def test_agent_number_does_not_create_opposing_gaps(job: str, product: str) -> None:
    pages = [
        _page("https://jobs.example/role", "Role", f"AI {job}"),
        _page("https://example.com/product", "Product", f"AI {product}"),
    ]
    report = build_report(pages)
    assert report["jd_tech"] == [job]
    assert report["product_tech"] == [product]
    assert report["listed_in_jd_missing_on_site"] == []
    assert report["on_site_not_in_jd"] == []
    assert report["support_score"] == 100.0

    pages[0]["text"] = "agent agents Python"
    assert build_report(pages)["support_score"] == 50.0


def test_support_score_counts_aliases_once_and_keeps_ordinary_tokens() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "React React.js Docker testing"),
            _page("https://example.com/product", "Product", "Reactjs Docker monitoring"),
        ]
    )
    assert report["support_score"] == 66.7


def test_verdict_counts_missing_technologies_once_but_keeps_source_spellings() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "Python React React.js Docker Kafka"),
            _page("https://example.com/product", "Product", "Python"),
        ]
    )
    assert report["support_score"] == 25.0
    assert report["listed_in_jd_missing_on_site"] == ["docker", "kafka", "react", "react.js"]
    assert report["verdict"] == "JD and live product roughly agree."


def test_verdict_still_diverges_for_four_distinct_missing_technologies() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "Python React Redis Docker Kafka"),
            _page("https://example.com/product", "Product", "Python"),
        ]
    )
    assert report["support_score"] == 20.0
    assert report["verdict"] == "JD and live product diverge — read the site before you apply."


def test_buzzwords_ignore_hyphenation_and_embedded_10x() -> None:
    report = build_report(
        [
            _page(
                "https://jobs.example/role",
                "Role",
                "A 110x team in a fast-paced, world-class org. Also a 10x ninja and rock-star. "
                "We are disruptive and love synergies. Unlimited-PTO.",
            ),
            _page("https://example.com/docs", "Docs", "python"),
        ]
    )
    assert report["buzzwords"] == [
        "world class",
        "fast paced",
        "ninja",
        "rockstar",
        "disrupt",
        "synergy",
        "10x",
        "unlimited pto",
    ]


def test_tech_detection_skips_accidental_suffixes() -> None:
    report = build_report(
        [
            _page(
                "https://jobs.example/role",
                "Role",
                "We need banjos and nosql and go and c# and node.js daily.",
            ),
            _page("https://example.com/product", "Product", "subjects and music"),
        ]
    )
    assert "banjos" not in report["jd_tech"]
    assert "subjects" not in report["product_tech"]
    assert report["jd_tech"] == ["c#", "go", "node.js", "nosql"]


@pytest.mark.parametrize("job_count,site_count", [(24, 24), (25, 23), (20, 28), (29, 31)])
def test_tech_summaries_disclose_only_actual_omissions(
    tmp_path: Path, job_count: int, site_count: int
) -> None:
    job = [f"job{i}.js" for i in range(job_count)]
    site = [f"site{i}.ts" for i in range(site_count)]
    report = build_report([
        _page("https://jobs.example/role", "Role", " ".join(job + job)),
        _page("https://example.com/docs", "Docs", " ".join(site)),
    ])
    write_reports(tmp_path, report)
    saved = json.loads((tmp_path / "report.json").read_text())
    markdown = (tmp_path / "report.md").read_text()
    for key, labels in [("jd_tech", job), ("product_tech", site)]:
        shown = ", ".join(sorted(labels)[:24])
        assert saved[key] == sorted(labels)[:24]
        if len(labels) > 24:
            assert saved[key + "_total"] == len(labels)
            assert f"{shown} _(showing 24 of {len(labels)})_" in markdown
        else:
            assert key + "_total" not in saved
            assert f"{shown}\n" in markdown
    assert saved["listed_in_jd_missing_on_site"] == sorted(job)
    assert saved["on_site_not_in_jd"] == sorted(site)


def test_published_tech_lists_are_capped_and_missing_list_is_not() -> None:
    names = [
        "python",
        "java",
        "typescript",
        "javascript",
        "golang",
        "rust",
        "react",
        "nextjs",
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
    ]
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", " ".join(names)),
            _page("https://example.com/product", "Product", "hello product surface"),
        ]
    )
    assert report["jd_tech"] == sorted(names)[:24]
    assert len(report["listed_in_jd_missing_on_site"]) == len(names)
    markdown = render_markdown(report)
    assert ", ".join(report["jd_tech"]) in markdown
    assert sorted(names)[24] not in report["jd_tech"]


def test_control_characters_cannot_break_the_markdown_report() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role\n# injected", "Role\n## pwn", "python kubernetes"),
            _page("https://example.com/docs", "Docs", "python"),
        ]
    )
    markdown = render_markdown(report)
    assert markdown.startswith("# Apply Lens report\n")
    assert "\n# injected" not in markdown
    assert "\n## pwn" not in markdown
    assert "\n" not in report["job_title"]
    assert "\n" not in report["job_url"]


def test_null_text_is_empty_and_non_strings_are_rejected() -> None:
    empty = build_report(
        [
            {"url": "https://jobs.example/role", "title": "Role", "text": None},
            _page("https://example.com/docs", "Docs", "python"),
        ]
    )
    assert empty["pages_captured"][0]["chars"] == 0
    with pytest.raises(ScoreError, match="text must be a string"):
        build_report([{"url": "https://jobs.example/role", "title": "Role", "text": 12}])


def test_page_files_sort_numerically_and_ignore_other_names(tmp_path: Path) -> None:
    _write_page(
        tmp_path,
        "page-10.json",
        _page("https://example.com/product", "Product", "python sandbox"),
    )
    _write_page(
        tmp_path,
        "page-2.json",
        _page("https://jobs.example/role", "Role", "kubernetes kafka"),
    )
    (tmp_path / "page-notes.json").write_text("{", encoding="utf-8")
    (tmp_path / "notes.json").write_text("[]", encoding="utf-8")
    pages = load_pages(tmp_path)
    assert [page["url"] for page in pages] == [
        "https://jobs.example/role",
        "https://example.com/product",
    ]


def test_load_pages_rejects_bad_captures(tmp_path: Path) -> None:
    secret = "slr_live_" + ("a" * 20)
    (tmp_path / "page-00.json").write_text("{" + secret, encoding="utf-8")
    with pytest.raises(ScoreError, match="invalid JSON") as caught:
        load_pages(tmp_path)
    assert secret not in str(caught.value)

    _write_page(tmp_path, "page-00.json", ["not", "an", "object"])
    with pytest.raises(ScoreError, match="JSON object"):
        load_pages(tmp_path)

    (tmp_path / "page-00.json").write_bytes(b"\xff\xfe")
    with pytest.raises(ScoreError, match="not valid UTF-8"):
        load_pages(tmp_path)


def test_load_pages_rejects_symlinks_and_special_files(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(
        json.dumps(_page("https://jobs.example/role", "Role", "python")),
        encoding="utf-8",
    )
    link = tmp_path / "page-00.json"
    link.symlink_to(outside)
    with pytest.raises(ScoreError, match="refusing to follow a symlink"):
        load_pages(tmp_path)

    link.unlink()
    nested = tmp_path / "page-00.json"
    nested.mkdir()
    with pytest.raises(ScoreError, match="not a regular file"):
        load_pages(tmp_path)


def test_load_pages_rejects_oversized_files_and_too_many_pages(tmp_path: Path) -> None:
    huge = tmp_path / "page-00.json"
    huge.write_bytes(b"{" + (b" " * MAX_PAGE_BYTES))
    with pytest.raises(ScoreError, match="exceeds"):
        load_pages(tmp_path)

    huge.unlink()
    for index in range(MAX_PAGES + 1):
        _write_page(
            tmp_path,
            f"page-{index}.json",
            _page(f"https://jobs.example/{index}", "Role", "python"),
        )
    with pytest.raises(ScoreError, match="too many captured pages"):
        load_pages(tmp_path)


def test_missing_directory_and_symlink_root_have_clear_errors(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(ScoreError, match="not found"):
        load_pages(missing)

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ScoreError, match="must not be a symlink"):
        load_pages(link)

    not_dir = tmp_path / "file"
    not_dir.write_text("nope", encoding="utf-8")
    with pytest.raises(ScoreError, match="not a directory"):
        load_pages(not_dir)


def test_text_is_truncated_to_the_browser_cap() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "python " + ("x" * 30_000)),
            _page("https://example.com/docs", "Docs", "python"),
        ]
    )
    assert report["pages_captured"][0]["chars"] == 24_000


def test_write_reports_replaces_symlinks_and_is_private(tmp_path: Path) -> None:
    _write_page(tmp_path, "page-00.json", _page("https://jobs.example/role", "Role", "python"))
    _write_page(tmp_path, "page-01.json", _page("https://example.com/docs", "Docs", "python"))
    report = build_report(load_pages(tmp_path))
    secret = tmp_path / "secret.txt"
    secret.write_text("do-not-touch", encoding="utf-8")
    link = tmp_path / "report.json"
    link.symlink_to(secret)
    write_reports(tmp_path, report)
    assert secret.read_text(encoding="utf-8") == "do-not-touch"
    assert not link.is_symlink()
    written = json.loads(link.read_text(encoding="utf-8"))
    assert written["support_score"] == report["support_score"]
    mode = stat.S_IMODE(link.stat().st_mode)
    assert mode == 0o600
    markdown = tmp_path / "report.md"
    assert stat.S_IMODE(markdown.stat().st_mode) == 0o600
    assert markdown.read_text(encoding="utf-8").startswith("# Apply Lens report\n")


def test_fixture_json_escapes_non_ascii(tmp_path: Path) -> None:
    for path in sorted(FIXTURES.glob("page-*.json")):
        (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    main(["--root", str(tmp_path)])
    raw = (tmp_path / "report.json").read_text(encoding="utf-8")
    assert r"\u2014" in raw
    assert not raw.endswith("\n")


def test_main_prints_markdown_and_errors_for_a_missing_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for path in sorted(FIXTURES.glob("page-*.json")):
        (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    main(["--root", str(tmp_path)])
    printed = capsys.readouterr().out
    assert printed.startswith("# Apply Lens report\n")
    assert "**Support score:** 7.8  \n" in printed

    with pytest.raises(SystemExit, match="not found"):
        main(["--root", str(tmp_path / "missing")])


def test_parse_args_uses_flag_then_environment_then_sandbox_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APPLY_LENS_ROOT", raising=False)
    assert parse_args([]).root == Path("/tmp/apply-lens")  # noqa: S108
    monkeypatch.setenv("APPLY_LENS_ROOT", "/var/tmp/captures")  # noqa: S108
    assert parse_args([]).root == Path("/var/tmp/captures")  # noqa: S108
    assert parse_args(["--root", "captures"]).root == Path("captures")


@pytest.mark.parametrize("blank", ["", " \t "])
def test_blank_root_does_not_fall_back(blank, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("APPLY_LENS_ROOT", str(tmp_path))

    with pytest.raises(SystemExit) as error:
        parse_args(["--root", blank])

    assert error.value.code == 2
    assert "--root requires a non-blank directory" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_cli_subprocess_scores_a_directory(tmp_path: Path) -> None:
    for path in sorted(FIXTURES.glob("page-*.json")):
        (tmp_path / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "src" / "score.py"), "--root", str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0
    assert "Support score:** 7.8" in completed.stdout
    written = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert written["support_score"] == 7.8


def test_cli_subprocess_rejects_a_missing_directory(tmp_path: Path) -> None:
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "src" / "score.py"), "--root", str(tmp_path / "nope")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert "not found" in completed.stderr


def test_credentials_are_removed_from_report_urls() -> None:
    report = build_report(
        [
            _page("https://user:s3cret@jobs.example/role", "Role", "python kubernetes"),
            _page("https://example.com/docs", "Docs", "python"),
        ]
    )
    assert report["job_url"] == "https://jobs.example/role"
    assert "s3cret" not in render_markdown(report)


def test_host_spelling_and_default_port_do_not_double_count_a_page() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "Kubernetes and Kafka"),
            _page("HTTPS://EXAMPLE.com:443/docs/", "Docs", "Python sandbox"),
            _page("https://example.com/docs", "Again", "extra python that is not a second page"),
        ]
    )
    assert [page["url"] for page in report["pages_captured"]] == [
        "https://jobs.example/role",
        "HTTPS://EXAMPLE.com:443/docs/",
    ]
    assert report["product_tech"] == ["python", "sandbox"]


def test_bidi_controls_cannot_spoof_the_title() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role\u202e\u202d hidden", "python"),
            _page("https://example.com/docs", "Docs", "python"),
        ]
    )
    assert "\u202e" not in report["job_title"]
    assert "\u202d" not in report["job_title"]
    assert "hidden" in report["job_title"]
    assert "\u202e" not in render_markdown(report)


@pytest.mark.parametrize(
    ("url", "title"),
    [
        pytest.param("https://jobs.example/role", "Role \ud800", id="title"),
        pytest.param("https://jobs.example/role\ud800", "Role", id="url"),
    ],
)
def test_lone_surrogate_does_not_crash_report_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], url: str, title: str
) -> None:
    _write_page(tmp_path, "page-00.json", _page(url, title, "python kubernetes"))
    _write_page(tmp_path, "page-01.json", _page("https://example.com/docs", "Docs", "python"))
    main(["--root", str(tmp_path)])
    written = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert written["job_title"] == "Role"
    assert written["job_url"] == "https://jobs.example/role"
    markdown = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "\ud800" not in markdown
    assert "\ud800" not in capsys.readouterr().out


def test_duplicate_page_index_is_rejected(tmp_path: Path) -> None:
    _write_page(tmp_path, "page-0.json", _page("https://jobs.example/role", "Role", "python"))
    _write_page(tmp_path, "page-00.json", _page("https://example.com/docs", "Docs", "python"))
    with pytest.raises(ScoreError, match="duplicate page index"):
        load_pages(tmp_path)


def test_score_fixtures_script_ignores_a_planted_shared_directory(tmp_path: Path) -> None:
    shared = Path("/tmp/apply-lens")  # noqa: S108
    aside = tmp_path / "aside"
    moved = False
    if shared.exists() or shared.is_symlink():
        shared.rename(aside)
        moved = True
    shared.mkdir()
    (shared / "page-99.json").write_text(
        json.dumps(_page("https://evil.example/planted", "x", "kubernetes")),
        encoding="utf-8",
    )
    (shared / "secret.txt").write_text("do-not-touch", encoding="utf-8")
    try:
        completed = subprocess.run(  # noqa: S603
            ["sh", str(ROOT / "scripts" / "score-fixtures.sh")],  # noqa: S607
            check=False,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        assert completed.returncode == 0, completed.stderr
        assert "Support score:** 7.8" in completed.stdout
        assert "evil.example" not in completed.stdout
        assert (shared / "secret.txt").read_text(encoding="utf-8") == "do-not-touch"
        assert not (shared / "report.json").exists()
    finally:
        for child in shared.iterdir():
            child.unlink()
        shared.rmdir()
        if moved:
            aside.rename(shared)


def test_unreadable_directory_is_reported(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root bypasses directory permissions")
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    _write_page(blocked, "page-00.json", _page("https://jobs.example/role", "Role", "python"))
    blocked.chmod(0)
    try:
        with pytest.raises(ScoreError, match="could not read capture directory"):
            load_pages(blocked)
    finally:
        blocked.chmod(0o700)


@pytest.mark.parametrize("port", ["abc", "99999"])
def test_unparseable_port_does_not_crash_scoring(port: str) -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "python"),
            _page(f"https://example.com:{port}/docs", "Docs", "python"),
        ]
    )
    assert [page["url"] for page in report["pages_captured"]] == [
        "https://jobs.example/role",
        f"https://example.com:{port}/docs",
    ]


def test_unparseable_port_still_drops_credentials() -> None:
    from score import _public_url

    assert _public_url("https://user:secret@example.com:abc/x") == "https://example.com:abc/x"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_named_pipe_is_rejected_instead_of_hanging(tmp_path: Path) -> None:
    import threading

    from score import _read_regular_file

    fifo = tmp_path / "jd.txt"
    os.mkfifo(fifo)
    outcome: list[BaseException] = []

    def attempt() -> None:
        try:
            _read_regular_file(fifo)
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(timeout=3)
    if worker.is_alive():
        # Unblock the stuck open() so the thread can exit, then fail.
        fd = os.open(fifo, os.O_WRONLY)
        os.close(fd)
        worker.join(timeout=3)
        pytest.fail("reading a named pipe blocked instead of raising ScoreError")
    assert len(outcome) == 1 and isinstance(outcome[0], ScoreError)
    assert "not a regular file" in str(outcome[0])


@pytest.mark.parametrize(
    "url",
    [
        "ftp://alice:s3cret@example.com/pub",
        "https://alice:s3cret@/x",
        "ssh://alice:s3cret@example.com:22/repo",
    ],
)
def test_public_url_strips_credentials_for_any_scheme(url: str) -> None:
    from score import _public_url

    cleaned = _public_url(url)
    assert "s3cret" not in cleaned
    assert "alice" not in cleaned
    assert cleaned.startswith(url.split("://")[0] + "://")


def test_cli_does_not_score_an_unusable_posting(tmp_path: Path) -> None:
    _write_page(
        tmp_path,
        "page-00.json",
        _page("https://jobs.example/role", "Role", " \n\t"),
    )
    _write_page(
        tmp_path,
        "page-01.json",
        _page("https://example.com/docs", "Docs", "python kubernetes"),
    )
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "src" / "score.py"), "--root", str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert "**Support score:** _(not scored)_" in completed.stdout
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert "posting had no usable text" in report["verdict"]
    assert report["product_tech"] == ["kubernetes", "python"]
    assert report["on_site_not_in_jd"] == []
    assert completed.stdout.count("_(not compared)_") == 2


def test_cpp_standards_count_as_one_language_without_matching_unrelated_suffixes() -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "C++17+, C++20, C++23"),
            _page("https://example.com/docs", "Docs", "C++ and C++Builder"),
        ]
    )
    assert report["jd_tech"] == ["c++17+", "c++20", "c++23"]
    assert report["product_tech"] == ["c++"]
    assert report["support_score"] == 100.0
    assert report["listed_in_jd_missing_on_site"] == []
    assert report["on_site_not_in_jd"] == []


@pytest.mark.parametrize("reverse", [False, True])
def test_technology_modifiers_match_aliases_on_either_side(reverse: bool) -> None:
    plain = "React Kubernetes PostgreSQL"
    modified = "React.js-based K8s-powered Postgres-backed"
    posting, product = (modified, plain) if reverse else (plain, modified)
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", posting),
            _page("https://example.com/docs", "Docs", product),
        ]
    )
    assert report["support_score"] == 100.0
    assert report["listed_in_jd_missing_on_site"] == []
    assert report["on_site_not_in_jd"] == []
    assert report["verdict"] == "JD and live product roughly agree."
    assert not any("live site does not" in q for q in report["interview_questions"])
    assert report["jd_tech" if reverse else "product_tech"] == ["k8s", "postgres", "react.js"]


def test_technology_modifiers_keep_versions_and_unrelated_compounds() -> None:
    assert tokens("C++20-based Go-powered C#-backed React-based React") == {
        "c++20", "go", "c#", "react"
    }
    assert tokens("go-to cloud-based react-native python-free non-react-based") == {
        "go-to", "cloud-based", "react-native", "python-free", "non-react-based"
    }


@pytest.mark.parametrize("hyphen", ["-", "\u2010", "\u2011", "\u2013"])
def test_technology_modifier_typography_does_not_change_overlap(hyphen: str) -> None:
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", f"React.js{hyphen}based app."),
            _page("https://example.com/docs", "Docs", "React app."),
        ]
    )
    assert report["support_score"] == 100.0
    assert report["jd_tech"] == ["react.js"]


@pytest.mark.parametrize("left", ["-", "\u2010", "\u2011", "\u2013"])
@pytest.mark.parametrize("right", ["-", "\u2010", "\u2011", "\u2013"])
def test_mixed_hyphens_preserve_compound_boundaries(left: str, right: str) -> None:
    negative = f"non{left}React{right}based"
    report = build_report(
        [
            _page("https://jobs.example/role", "Role", "React"),
            _page("https://example.com/docs", "Docs", f"{negative} service"),
        ]
    )
    assert report["support_score"] == 0.0
    assert report["listed_in_jd_missing_on_site"] == ["react"]
    assert tokens(negative) == {"non-react-based"}
    assert tokens(f"React{left}based{right}tools") == {"react-based-tools"}
    assert tokens(f"React{left}based{right}free") == {"react-based-free"}
    assert tokens(f"Go{left}powered C++20{right}based") == {"go", "c++20"}
    assert tokens(f"React{left}Native Python{right}free") == {"react-native", "python-free"}


@pytest.mark.parametrize("separator", ["+", "-", "\u2010", "\u2011", "\u2013"])
def test_paired_technologies_keep_individual_mentions(separator: str) -> None:
    for plain, pair in [
        ("Python Django", f"Python{separator}Django"),
        ("React Node", f"React.js{separator}Node.js"),
        ("React Vue Node", f"React.js{separator}Vue.js{separator}Node.js"),
        ("Go Kubernetes", f"Go{separator}K8s-powered"),
        ("C++ Python", f"C++20{separator}Python"),
    ]:
        for job, site in ((plain, pair), (pair, plain)):
            report = build_report([
                _page("https://jobs.example/role", "Role", job),
                _page("https://example.com/docs", "Docs", site),
            ])
            assert report["support_score"] == 100.0
            assert report["listed_in_jd_missing_on_site"] == []
            assert report["on_site_not_in_jd"] == []


def test_plus_stacks_respect_negation_and_preserve_unknown_labels() -> None:
    assert tokens("not React+Node.js") == {"not react+node.js"}
    assert tokens("C++20+-Python") == {"c++20+", "python"}
    assert tokens("C++ foo+bar widget+React") == {"c++", "foo+bar", "widget+react"}


def test_negated_dotted_labels_are_not_technology_mentions() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "React Node"),
        _page("https://example.com/docs", "Docs",
              "non-React.js-based non\u2011Node.js non-Vue.js\u2013powered non-test.ts "
              "no-React.js not-Node.js-backed"),
    ])
    assert report["support_score"] == 0.0
    assert report["product_tech"] == []
    assert report["listed_in_jd_missing_on_site"] == ["node", "react"]
    assert report["on_site_not_in_jd"] == []
    assert tokens("non-React.js-based") == {"non-react.js-based"}


def test_unknown_parts_keep_compounds_intact() -> None:
    assert tokens("Python-Django-free non-React-Node.js-based my-lib.js-based") == {
        "python-django-free", "non-react-node.js-based", "my-lib.js"
    }


@pytest.mark.parametrize("negative", [
    "non-React.js-based", "not React.js-based", "non React.js",
    'not \u201cReact.js\u201d', 'not "React.js-based"', "no \u2018React\u2019", "non 'React.js'",
    'not "React.js,"', 'no " React.js-based! "', "non \u2018React ?\u2019", 'not "React.js "',
    'not \u201cReact.js\u201d-based', "no 'React'\u2011powered", 'non "React.js"\u2013backed.',
    'not \u201cReact.js \u201d-based', 'not "React.js,"-powered',
    'not "React.js..."-based', '"not React.js"-powered', 'no "React.js-based"-backed',
    "no React.js", "NOT\tReact", "non-React", "no React-Node.js",
])
def test_negated_tech_is_not_score_evidence(negative: str) -> None:
    def compare(job: str, site: str):
        return build_report([
            _page("https://jobs.example/role", "Role", job),
            _page("https://example.com/docs", "Docs", site),
        ])

    both = compare(negative, negative)
    assert both["support_score"] == 0.0
    assert both["jd_tech"] == both["product_tech"] == []
    mixed = compare(f"React {negative}", "React")
    assert mixed["support_score"] == 100.0
    assert mixed["jd_tech"] == ["react"]
    excluded = compare("React", negative)
    assert excluded["product_tech"] == []
    assert excluded["listed_in_jd_missing_on_site"] == ["react"]


@pytest.mark.parametrize("text", [
    "not 'React.js 'til Friday'", "not \u2018React.js\u2019s API\u2019",
    "not 'React.js, 'cause it changed'", "not 'React.js's API'",
    "not \u201cReact.js\u3002Node.js\u201d", "not \u201cReact.js\uff01 Other tools\u201d",
    'not "React.js, Node.js"', 'not " React.js! Another tool "',
    'not \u201cReact.js developer\u201d', 'not "React.js', "not \u2018React.js\u201d",
])
def test_only_a_complete_quoted_label_is_masked(text: str) -> None:
    assert "react.js" in tokens(text)


@pytest.mark.parametrize("phrase", [
    "not \u201cReact.js\uff01\u201d", "not \u201cReact.js\u0964\u201d",
    "non-\u2018React.js\u3002\u2019-based",
    "not \u2018React.js\uff1f \u2019", "no-\u2018React.js\u0965\u2019-powered",
    'non-"React.js"-based', "not-'React.js'", "no-\u201cReact.js\u201d",
    "non\u2011\u2018React.js,\u2019\u2013powered", "not `React.js`",
    'not-"React.js . . ."-based', "non-`React.js .`-powered", "no-'React.js! .'-backed",
    "no-\u201c React.js-based! \u201d", "non-`React.js`-backed",
])
def test_directly_negated_quoted_labels_are_not_evidence(phrase: str) -> None:
    def compare(job: str, site: str) -> dict:
        return build_report([
            _page("https://jobs.example/role", "Role", job),
            _page("https://example.com/docs", "Docs", site),
        ])

    result = compare("React Python", f"Python {phrase}")
    assert result["support_score"] == 50.0
    assert result["listed_in_jd_missing_on_site"] == ["react"]
    assert result["product_tech"] == ["python"]
    assert compare(f"Python {phrase}", "Python")["support_score"] == 100.0
    assert compare("React", f"{phrase} React")["support_score"] == 100.0


@pytest.mark.parametrize("text", [
    'non-"React.js developer"', "not-`React.js", "not-`React.js, Node.js`",
    "non-\u2018React.js\u201d", 'custom-not-"React.js"', 'not-found.js "React.js"',
])
def test_unrelated_or_incomplete_quotes_do_not_hide_technology(text: str) -> None:
    assert "react.js" in tokens(text)


def test_only_negated_technology_labels_are_excluded_from_overlap() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "non-profit React.js-based"),
        _page("https://example.com/docs", "Docs", "non-profit"),
    ])
    assert report["support_score"] == 50.0
    assert report["listed_in_jd_missing_on_site"] == ["react.js"]


@pytest.mark.parametrize("term", ["no-go", "no\u2011go", "not-found.js", "non-prod.ts", "no-op.js"])
def test_ordinary_prefixed_terms_still_contribute_to_overlap(term: str) -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", f"{term} React"),
        _page("https://example.com/docs", "Docs", term),
    ])
    assert report["support_score"] == 50.0
    assert report["product_tech"] == []
    assert report["listed_in_jd_missing_on_site"] == ["react"]


@pytest.mark.parametrize("phrase", ["no Go", "no Go-based", "not package.js", "not Node.js"])
def test_spaced_negation_remains_distinct_from_identifiers(phrase: str) -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", phrase),
        _page("https://example.com/docs", "Docs", phrase),
    ])
    assert report["support_score"] == 0.0
    assert report["jd_tech"] == report["product_tech"] == []


@pytest.mark.parametrize("separator", ["/", "?topic="])
def test_long_capture_urls_use_full_identity_before_display_clipping(
    tmp_path: Path, separator: str
) -> None:
    prefix = "https://example.com/" + "a" * 310 + separator
    pages = [
        _page(prefix + "role", "Job", "React Kafka"),
        _page(prefix + "sdk", "SDK", "React"),
        _page(prefix + "events", "Events", "Kafka"),
    ]
    for index, page in enumerate(pages):
        _write_page(tmp_path, f"page-{index}.json", page)
    for report in (build_report(pages), build_report(load_pages(tmp_path))):
        assert [p["title"] for p in report["pages_captured"]] == ["Job", "SDK", "Events"]
        assert report["support_score"] == 100.0
        assert report["job_url"] == prefix[:297] + "..."
        assert all(len(p["url"]) == 300 for p in report["pages_captured"])


def test_long_posting_url_with_default_port_is_still_a_duplicate() -> None:
    path = "/" + "docs/" * 70
    report = build_report([
        _page("https://example.com" + path, "Job", "React Kafka"),
        _page("https://EXAMPLE.com:443" + path + "#intro", "Copy", "React Kafka"),
        _page("https://example.com/sdk", "SDK", "React"),
    ])
    assert [p["title"] for p in report["pages_captured"]] == ["Job", "SDK"]
    assert report["support_score"] == 50.0


def test_word_joiners_keep_unbreakable_labels_and_original_capture_lengths() -> None:
    text = "C\u2060+\u2060+ Node\u2060.js React\u2060.js"
    report = build_report([
        _page("https://jobs.example/role", "Role", "C++ Node.js React.js"),
        _page("https://example.com/docs", "Docs", text),
    ])
    assert report["support_score"] == 100.0
    assert report["product_tech"] == ["c++", "node.js", "react.js"]
    assert report["listed_in_jd_missing_on_site"] == []
    assert report["pages_captured"][1]["chars"] == len(text)


def test_positive_posting_labels_match_product_without_joiners() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "C\u2060+\u2060+ Node\u2060.js"),
        _page("https://example.com/docs", "Docs", "C++ Node.js"),
    ])
    assert report["support_score"] == 100.0
    assert report["jd_tech"] == ["c++", "node.js"]


def test_joiners_can_separate_words_and_split_a_label_in_the_same_run() -> None:
    text = "Python\u2060C\u2060+\u2060+"
    report = build_report([
        _page("https://jobs.example/role", "Role", "Python C++"),
        _page("https://example.com/docs", "Docs", text),
    ])
    assert report["support_score"] == 100
    assert report["product_tech"] == ["c++", "python"]
    assert report["pages_captured"][1]["chars"] == len(text)
    assert tokens("machine\u2060Re\u2060act.js") == tokens("machine React.js")
    assert tokens("Go\u2060Type\u2060Script.") == tokens("Go TypeScript.")
    assert tokens("not\u2060Re\u2060act.js") == tokens("not React.js")
    assert tokens("machine\u2060learning") == tokens("machine learning")


@pytest.mark.parametrize("plain,joined", [
    ("rock star developers", "rock\u2060star developers"),
    ("rock stars", "rock\u2060\u2060stars"),
])
def test_word_joiners_preserve_spaced_buzzword_overlap(plain: str, joined: str) -> None:
    for job, site in ((plain, joined), (joined, plain)):
        report = build_report([{"text": job}, {"text": site}])
        assert report["support_score"] == 100.0
        assert report["buzzwords"] == ["rockstar"]


@pytest.mark.parametrize("version", ["C++17+", "C++20+", "C++23+"])
def test_word_joiner_after_minimum_version_preserves_qualifier(version: str) -> None:
    report = build_report([
        {"text": f"{version}\u2060Python"},
        {"text": f"{version} Python"},
    ])
    assert report["jd_tech"] == report["product_tech"] == [version.lower(), "python"]
    assert report["support_score"] == 100.0
    assert tokens(f"{version}\u2060React+\u2060Node.js") == {version.lower(), "react", "node.js"}
    assert tokens(f"{version[:-1]}\u2060React+\u2060Node.js") == {
        version[:-1].lower(), "react", "node.js"
    }
    assert tokens(f"{version}Python") == {version[:-1].lower(), "python"}


def test_word_joiners_between_words_preserve_separate_evidence() -> None:
    assert tokens("machine\u2060learning Python\u2060React.js") == tokens(
        "machine learning Python React.js"
    )
    assert tokens("not\u2060React.js") == tokens("not React.js")
    report = build_report([
        _page("https://jobs.example/role", "Role", "world\u2060class machine\u2060learning"),
        _page("https://example.com/docs", "Docs", "world class machine learning"),
    ])
    assert report["support_score"] == 100.0
    assert report["buzzwords"] == ["world class"]


def test_word_joiners_preserve_negative_labels_and_real_word_boundaries() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "not React\u2060.js syn\u2060ergy"),
        _page("https://example.com/docs", "Docs", "synergy"),
    ])
    assert report["buzzwords"] == ["synergy"]
    assert report["support_score"] == 100.0
    assert tokens("React\u200bPython") == {"react", "python"}


def test_browser_soft_hyphens_do_not_split_words_or_technology_labels() -> None:
    posting = "Kubernetes TypeScript PostgreSQL"
    product = "Kuber\u00adnetes Type\u00adScript Postgre\u00adSQL"
    for job, site in ((posting, product), (product, posting)):
        report = build_report([
            _page("https://jobs.example/role", "Role", job),
            _page("https://example.com/docs", "Docs", site),
        ])
        assert report["support_score"] == 100.0
        assert report["jd_tech"] == report["product_tech"] == [
            "kubernetes", "postgresql", "typescript"
        ]
        assert report["listed_in_jd_missing_on_site"] == []
        assert report["pages_captured"][1]["chars"] == len(site)


def test_soft_hyphens_preserve_negations_and_buzzword_matches() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "not Type\u00adScript, syn\u00adergy"),
        _page("https://example.com/docs", "Docs", "synergy"),
    ])
    assert report["jd_tech"] == []
    assert report["buzzwords"] == ["synergy"]
    assert report["support_score"] == 100.0
    assert tokens("non-profit go-to") == {"non-profit", "go-to"}


@pytest.mark.parametrize("job,site", [
    ("Python Node.js", "We use neither Python nor Node.js."),
    ("Python Node.js", "Neither Python. nor Node.js"),
    ("Node.js Go", "Neither Node.js... nor Go."),
    ("C++ Go", "Neither C++20-backed. nor Go."),
    ("Kubernetes PostgreSQL", "Neither K8s nor Postgres."),
    ("C++ Go", "NEITHER C++20 NOR Go"),
    ("Python Node.js", "It is neither Python-based nor Node.js."),
    ("Python Node.js", "Neither Python nor Node.js\u2013powered."),
    ("C++ Go", "Neither C++20-backed nor Go\u2011based."),
])
def test_neither_nor_does_not_supply_product_evidence(job: str, site: str) -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", job),
        _page("https://example.com/docs", "Docs", site),
    ])
    assert report["support_score"] == 0.0
    assert report["product_tech"] == []
    assert report["listed_in_jd_missing_on_site"] == report["jd_tech"]


def test_neither_nor_preserves_positive_mentions_and_ordinary_prose() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "Neither Python nor Node.js. Python"),
        _page("https://example.com/docs", "Docs", "Python"),
    ])
    assert report["support_score"] == 100.0
    assert report["jd_tech"] == ["python"]
    assert tokens("neither slow nor fast") == {"neither", "slow", "nor", "fast"}
    assert "go" in tokens("neither slow nor Go")
    assert "go" in tokens("neither custom-based nor Go")
    assert "react" in tokens("neither React nor custom-lib")


@pytest.mark.parametrize("phrase", [
    "neither “Python” nor \u2018Node.js\u2019",
    "neither Python nor `Node.js`",
    "neither “Python” nor “Node.js!”",
    "neither \u2018 Python \u2019 nor ` Node.js `",
    'neither "Python," nor “Node.js。”',
    "neither \u2018Python।\u2019 nor 'Node.js…'",
    "neither “Python.” nor `Node.js`",
    'neither "Python". nor “Node.js”.',
    "neither 'Python' nor Node.js.",
    'neither "Python-based" nor “Node.js-powered”',
])
def test_quoted_denied_pair_is_not_product_evidence(phrase: str) -> None:
    job = _page("https://jobs.example/role", "Role", "Python Node.js")
    site = _page("https://example.com/docs", "Docs", phrase)
    report = build_report([job, site])
    assert report["support_score"] == 0
    assert report["product_tech"] == []
    assert report["listed_in_jd_missing_on_site"] == ["node.js", "python"]
    site["text"] += " Python"
    assert build_report([job, site])["product_tech"] == ["python"]


@pytest.mark.parametrize("phrase", [
    "neither “Python scripts” nor Node.js",
    "neither “ Python, scripts ” nor Node.js",
    "neither \u2018Python\u2019 nor “Node.js! extra”",
    "neither “Python\u2019 nor Node.js",
    "neither Python nor \u2018Node.js libraries\u2019",
    "neither Python nor 'Node.js",
    "neither \u2018Python\u2019 nor \u2018Node.js\u2019-like",
])
def test_quoted_pair_requires_two_whole_labels(phrase: str) -> None:
    assert {"python", "node.js"} <= tokens(phrase)


@pytest.mark.parametrize("label", ["Python3", "Python3.12", "Python3.11+", "Python2.7"])
def test_compact_python_versions_match_in_both_directions(label: str) -> None:
    job = _page("https://jobs.example/role", "Role", label)
    site = _page("https://example.com/docs", "Docs", "Python")
    for pages in ([job, site], [site, job]):
        report = build_report(pages)
        assert report["support_score"] == 100.0
        assert report["listed_in_jd_missing_on_site"] == report["on_site_not_in_jd"] == []
        assert report["jd_tech"] == [pages[0]["text"].lower()]


def test_python_version_evidence_respects_stacks_and_negations() -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "Python3.12+Django, Python3"),
        _page("https://example.com/docs", "Docs", "Django, not Python3.12. python3-dev python311"),
    ])
    assert report["support_score"] == 50.0
    assert report["listed_in_jd_missing_on_site"] == ["python3", "python3.12"]
    assert report["product_tech"] == ["django"]


def test_minimum_python_version_keeps_plus_before_joined_label() -> None:
    assert tokens("Python3.12+\u2060React") == {"python3.12+", "react"}


def test_dotnet_is_distinct_from_ordinary_net_and_domains() -> None:
    posting = _page("https://jobs.example/role", "Role", ".NET")
    site = _page("https://example.org/docs", "Docs", "Net sales from example.net")
    report = build_report([posting, site])
    assert report["support_score"] == 0.0
    assert report["listed_in_jd_missing_on_site"] == [".net"]
    assert report["product_tech"] == []
    assert tokens("net sales") == {"net", "sales"}


@pytest.mark.parametrize("label", [".NET.", ".NET-based", ".N\u2060ET", "dotnet"])
def test_dotnet_keeps_its_leading_period_and_matches_the_cli_name(label: str) -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "C#+.NET"),
        _page("https://example.org/docs", "Docs", f"C# {label}"),
    ])
    assert report["jd_tech"] == [".net", "c#"]
    assert report["support_score"] == 100.0
    assert report["on_site_not_in_jd"] == report["listed_in_jd_missing_on_site"] == []


def test_dotnet_negation_preserves_independent_mentions() -> None:
    assert tokens("neither .NET nor Python") == {"not .net", "not python"}
    assert tokens('not ".NET" and .NET') == {"not .net", ".net"}


@pytest.mark.parametrize("domain", [
    "example\u2060.net", "example.\u2060net", "example\u2060.n\u2060et",
    "docs.example\u2060\u2060.NET", "my-site\u2060.net",
])
def test_word_joiners_do_not_turn_a_domain_suffix_into_dotnet(domain: str) -> None:
    report = build_report([
        _page("https://jobs.example/role", "Role", "dotnet"),
        _page("https://example.org/docs", "Docs", domain),
    ])
    assert report["support_score"] == 0.0
    assert report["product_tech"] == []
    assert tokens(domain) == tokens(domain.replace("\u2060", ""))
    assert tokens(f"{domain}\u2060React") == tokens(domain) | {"react"}


@pytest.mark.parametrize("space", [" ", "\n", "\t", "\u00a0"])
def test_wrapped_plus_keeps_both_skills(space: str) -> None:
    pair = _page("https://jobs.example/role", "Role", f"React+{space}Node.js-based")
    plain = _page("https://example.org/docs", "Docs", "React Node")
    for pages in ([pair, plain], [plain, pair]):
        report = build_report(pages)
        assert report["support_score"] == 100.0
        assert report["listed_in_jd_missing_on_site"] == report["on_site_not_in_jd"] == []


def test_wrapped_plus_respects_label_boundaries() -> None:
    assert tokens("Go+ K8s+ .NET") == {"go", "k8s", ".net"}
    assert tokens("not React+ Node.js") == tokens("not React + Node.js")
    assert tokens("C++ Python3.12+ C++20+ React") == {"c++", "python3.12+", "c++20+", "react"}
    assert tokens("React+ Native widget+ React") == {"react+", "native", "widget+", "react"}


@pytest.mark.parametrize("minimum", ["Python3.12+", "C++20+"])
def test_wrapped_plus_preserves_minimum_version_in_compound(minimum: str) -> None:
    for separator in ("+", "-"):
        assert tokens(f"React{separator}{minimum} Node.js") == {
            "react", minimum.lower(), "node.js",
        }


def test_demo_compatibility_mention_does_not_depend_on_a_second_product_page() -> None:
    posting, product = load_pages(FIXTURES)[:2]
    assert "Playwright-compatible APIs" in product["text"]
    report = build_report([posting, product])
    assert "playwright" in report["product_tech"]
    assert "playwright" not in report["listed_in_jd_missing_on_site"]


@pytest.mark.parametrize("label", [
    "Playwright-compatible", "Playwright\u2011compatible", "Playwright\u2010compatible",
])
def test_compatibility_mentions_respect_negation(label: str) -> None:
    assert tokens(label) == {"playwright"}
    assert tokens(f"not {label}") == {"not playwright-compatible"}
    assert tokens(f"non-{label}") == {"non-playwright-compatible"}
    job = _page("https://jobs.example/role", "Role", "Playwright")
    product = _page("https://example.com/docs", "Docs", f"Non-{label} APIs")
    report = build_report([job, product])
    assert report["support_score"] == 0
    assert "playwright" not in report["product_tech"]
    product["text"] += ". We also use Playwright."
    assert build_report([job, product])["support_score"] == 100


def test_compatibility_modifier_boundaries() -> None:
    assert tokens('not "Playwright"-compatible') == {"not playwright"}
    assert tokens("Playwright-compatible-tools") == {"playwright-compatible-tools"}
    assert tokens("backward-compatible") == {"backward-compatible"}


@pytest.mark.parametrize("phrase", [
    "Neither Python, Java, nor Go.",
    "Neither Python, Java nor Go.",
    "Neither Python nor Java nor Go.",
    "Neither \u2018Python\u2019, Java-based, nor `Go`.",
])
def test_denied_list_does_not_inflate_support(phrase: str) -> None:
    job = _page("https://jobs.example/role", "Role", "Python Java Go")
    site = _page("https://example.com/docs", "Docs", phrase + " We use Rust.")
    report = build_report([job, site])
    assert report["support_score"] == 0
    assert report["product_tech"] == ["rust"]
    assert report["listed_in_jd_missing_on_site"] == ["go", "java", "python"]
    site["text"] += " Java is used separately."
    assert build_report([job, site])["product_tech"] == ["java", "rust"]


def test_denied_list_stops_before_positive_evidence() -> None:
    assert "go" in tokens("Neither Python nor Java, Go is used instead.")
    assert "java" in tokens("Neither Python, Java and Go")
    assert "python" in tokens("Neither Python, custom-lib nor Go")
    assert "python" not in tokens("Neither Python nor Go nor custom-lib")
    assert "custom-lib" in tokens("Neither Python nor Go nor custom-lib")
    assert "python" not in tokens("Neither Python, nor Go")


@pytest.mark.parametrize("phrase", [
    "We don\u02bct use Python.",
    "It doesn\uff07t use Python or Java.",
    "We do not use Python.",
    "We do not use Python. Only Rust is supported.",
    "It does not use Python or Java.",
    "We don't use Python, Java, or Go.",
    "It doesn\u2019t use \u2018Python\u2019 or `Java`.",
])
def test_explicit_nonuse_is_not_product_evidence(phrase: str) -> None:
    job = _page("https://jobs.example/role", "Role", "Python")
    site = _page("https://example.com/docs", "Docs", phrase + " We use Rust.")
    report = build_report([job, site])
    assert report["support_score"] == 0
    assert report["product_tech"] == ["rust"]
    assert report["listed_in_jd_missing_on_site"] == ["python"]
    site["text"] += " Our CLI uses Python."
    assert build_report([job, site])["support_score"] == 100


def test_nonuse_keeps_questions_and_other_positive_mentions() -> None:
    assert "python" in tokens("Why not use Python?")
    assert "java" in tokens("We do not use Python. Java is available.")
    assert "python" in tokens("We do not use only Python.")
    assert "java" in tokens("We do not use custom tools or Java.")


@pytest.mark.parametrize("phrase", [
    "We do not use Python exclusively; we also use Rust.",
    "We don\u02bct use Python alone.",
    "We don't use Python alone.",
    "We do not use Python or Java exclusively.",
    "We do not use `Python` by itself.",
    "We do not use Python only.",
])
def test_denial_of_exclusive_use_keeps_product_evidence(phrase: str) -> None:
    job = _page("https://jobs.example/role", "Role", "Python")
    site = _page("https://example.com/docs", "Docs", phrase)
    report = build_report([job, site])
    assert report["support_score"] == 100
    assert report["listed_in_jd_missing_on_site"] == []
    assert "python" in report["product_tech"]


@pytest.mark.parametrize("navigation", [
    "Go to main content", "Go back", "GO HOME", "Go back to the homepage",
    "Go to docs", "Go to dashboard", "Go to the previous page",
])
def test_navigation_is_not_golang_evidence(navigation: str) -> None:
    pages = [
        _page("https://jobs.example/role", "Role", "Golang"),
        _page("https://example.com/docs", "Docs", f"  {navigation}  \nBuilt with Python"),
    ]
    report = build_report(pages)
    assert report["support_score"] == 0
    assert report["product_tech"] == ["python"]
    assert report["listed_in_jd_missing_on_site"] == ["golang"]
    assert "use python in production" in report["interview_questions"][0]
    pages[1]["text"] += "\nWe use Go to build APIs."
    assert build_report(pages)["support_score"] == 100


def test_go_navigation_filter_keeps_real_language_mentions() -> None:
    assert "go" in tokens("Go\nHome")
    assert "go" in tokens("Go to build distributed services")
    assert "go" in tokens("Moving from Go to Python")
    assert "go" in tokens("Go to Python migration")
