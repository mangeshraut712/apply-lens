"""Explicit non-use with a colon in the captured text."""

import pytest

from score import build_report


def compare(text: str):
    return build_report(
        [
            {"url": "https://jobs.example/role", "text": "Python Java Go"},
            {"url": "https://example.com/docs", "text": text},
        ]
    )


@pytest.mark.parametrize(
    "opening",
    [
        "We do not use: ",
        "It doesn't use:\n",
        "We don\u2019t use : ",
        "We do not use:",
        "It does not use\uff1a",
    ],
)
def test_colon_introduces_a_denied_stack(opening: str) -> None:
    report = compare(opening + "'Python', Java, or Go. We use Rust.")
    assert report["product_tech"] == ["rust"]
    assert report["support_score"] == 0
    assert report["listed_in_jd_missing_on_site"] == ["go", "java", "python"]


def test_colon_keeps_separate_mentions_and_qualifiers() -> None:
    assert compare("We do not use: Python. Our CLI uses Python.")["product_tech"] == ["python"]
    assert compare("We do not use: Java alone.")["product_tech"] == ["java"]
    assert compare("We use: Go.")["product_tech"] == ["go"]
