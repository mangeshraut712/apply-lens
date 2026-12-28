"""Check navigation decorations without hiding genuine Go evidence."""

import pytest

from score import build_report


@pytest.mark.parametrize(
    "control",
    [
        "← Go back",
        "Go home →",
        "\u2039Go to main content",
        "Go to docs\u203a",
        "←\u00a0Go to the previous page →",
        "Go back! →",
        "→ Go\u00a0to dashboard",
    ],
)
def test_navigation_arrows_do_not_imply_go(control: str) -> None:
    pages = [
        {"url": "https://jobs.example/", "text": "Golang"},
        {"url": "https://product.example/", "text": f"{control}\r\nBuilt with Python"},
    ]
    report = build_report(pages)
    assert report["product_tech"] == ["python"]
    assert report["support_score"] == 0
    assert report["listed_in_jd_missing_on_site"] == ["golang"]
    pages[1]["text"] += "\nGo\nHome"
    assert build_report(pages)["support_score"] == 100


@pytest.mark.parametrize(
    "positive", ["Go → Python", "Go back to Python", "We use Go to build APIs"]
)
def test_navigation_arrows_keep_real_language_mentions(positive: str) -> None:
    report = build_report(
        [
            {"url": "https://jobs.example/", "text": "Go"},
            {"url": "https://product.example/", "text": positive},
        ]
    )
    assert report["support_score"] == 100
