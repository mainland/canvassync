"""Tests for the pure functions of the sync module."""

from typing import Any

import pytest

from canvassync.course import html_equiv
from canvassync.sync import (
    flatten_items,
    item_type,
    make_filter,
)


def test_make_filter_without_patterns_returns_none() -> None:
    assert make_filter(None) is None
    assert make_filter([], []) is None
    assert make_filter(None, None) is None


def test_make_filter_matches_keyword_anywhere() -> None:
    pred = make_filter(["Week"])

    assert pred is not None
    assert pred("Week 1")
    assert pred("The Week Ahead")
    assert not pred("Module 1")


def test_make_filter_escapes_keywords() -> None:
    pred = make_filter(["a.b"])

    assert pred is not None
    assert pred("xa.by")
    assert not pred("axb")


def test_make_filter_uses_regexps_unescaped() -> None:
    pred = make_filter(None, [r"^Week \d+$"])

    assert pred is not None
    assert pred("Week 12")
    assert not pred("Week twelve")
    assert not pred("The Week 12")


def test_make_filter_matches_any_pattern() -> None:
    pred = make_filter(["Intro"], [r"\d{2}$"])

    assert pred is not None
    assert pred("Intro")
    assert pred("Module 10")
    assert not pred("Module 1")


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"title": "T", "page": "p.md"}, "Page"),
        ({"title": "T", "page_contents": "text"}, "Page"),
        ({"title": "T", "url": "https://example.org"}, "ExternalUrl"),
        ({"title": "T", "file": "f.pdf"}, "File"),
        ({"title": "T", "assignment": "A"}, "Assignment"),
        ({"title": "T"}, "SubHeader"),
    ],
)
def test_item_type(item: dict[str, Any], expected: str) -> None:
    assert item_type(item) == expected


def test_item_type_prefers_page_to_other_keys() -> None:
    item = {"title": "T", "page": "p.md", "url": "u", "file": "f"}

    assert item_type(item) == "Page"


def test_flatten_items_keeps_flat_items_in_order() -> None:
    items = [{"title": "A"}, {"title": "B"}]

    result = flatten_items(items)

    assert [i["title"] for i in result] == ["A", "B"]
    assert [i["indent"] for i in result] == [0, 0]


def test_flatten_items_indents_nested_items() -> None:
    items: list[dict[str, Any]] = [
        {
            "title": "A",
            "items": [
                {"title": "B", "items": [{"title": "C"}]},
                {"title": "D"},
            ],
        },
        {"title": "E"},
    ]

    result = flatten_items(items)

    assert [i["title"] for i in result] == ["A", "B", "C", "D", "E"]
    assert [i["indent"] for i in result] == [0, 1, 2, 1, 0]
    assert all("items" not in i for i in result)


def test_flatten_items_starts_at_given_indent() -> None:
    result = flatten_items([{"title": "A"}], indent=3)

    assert result[0]["indent"] == 3


def test_html_equiv_ignores_formatting() -> None:
    assert html_equiv("<p>Hello</p>", "<p>\n  Hello\n</p>")


def test_html_equiv_detects_different_text() -> None:
    assert not html_equiv("<p>Hello</p>", "<p>Goodbye</p>")
