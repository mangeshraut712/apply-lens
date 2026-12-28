"""Compare Python patch labels without losing the original version."""

import pytest

from score import build_report, tokens


def compare(job: str, site: str):
    return build_report(
        [
            {"url": "https://jobs.example/", "text": job},
            {"url": "https://product.example/", "text": site},
        ]
    )


@pytest.mark.parametrize(
    "label", ["Python2.7.18", "Python3.10.0", "Python3.12.1", "Python3.14.10+"]
)
def test_python_patch_versions(label: str) -> None:
    for left, right in [(label, "Python"), ("Python", label)]:
        report = compare(left, right)
        assert report["support_score"] == 100
        assert report["jd_tech"] == [left.lower()]
        assert report["product_tech"] == [right.lower()]
        assert report["listed_in_jd_missing_on_site"] == report["on_site_not_in_jd"] == []


def test_patch_stacks_and_negations() -> None:
    report = compare("Python3.12.1+Django", "Django, not Python3.12.1.")
    assert report["support_score"] == 50
    assert report["listed_in_jd_missing_on_site"] == ["python3.12.1"]
    assert tokens("Python3.12.1+\u2060React") == {"python3.12.1+", "react"}
    assert compare("Python", "We do not use Python3.12.1 or Go.")["product_tech"] == []


@pytest.mark.parametrize(
    "term",
    [
        "python3-dev",
        "python311",
        "python3.12.1-dev",
        "Python3.12.1.2",
        "Python3.12.1rc1",
        "Python3.12.1.org",
        "CPython3.12.1",
        "Python2.8.1",
    ],
)
def test_patch_lookalikes(term: str) -> None:
    assert compare("Python", term)["support_score"] == 0
