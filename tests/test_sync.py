"""Tests for the sync module."""

from __future__ import annotations

from typing import Any

import pytest

from canvassync import sync as sync_module
from canvassync.course import html_equiv
from canvassync.sync import (
    CanvasSync,
    flatten_items,
    item_type,
    make_filter,
    sync_date_attrs,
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


Event = tuple[str, dict[str, Any]]


class FakePage:
    url: str
    events: list[Event]
    publish_at: str | None

    def __init__(
        self,
        url: str,
        events: list[Event],
        publish_at: str | None = None,
    ) -> None:
        self.url = url
        self.events = events
        self.publish_at = publish_at

    def edit(self, **kwargs: Any) -> FakePage:
        self.events.append(("page_edit", kwargs))

        return self


class FakeModuleItem:
    type: str
    title: str
    events: list[Event]

    def __init__(self, events: list[Event]) -> None:
        self.type = "Page"
        self.title = "Lesson"
        self.events = events

    def edit(self, **kwargs: Any) -> FakeModuleItem:
        self.events.append(("module_item_edit", kwargs))

        return self


class FakeModule:
    events: list[Event]
    module_item: FakeModuleItem

    def __init__(self, events: list[Event]) -> None:
        self.events = events
        self.module_item = FakeModuleItem(events)

    def create_module_item(
        self, module_item: dict[str, Any]
    ) -> FakeModuleItem:
        self.events.append(("create_module_item", module_item))

        return self.module_item


class FakeEditable:
    events: list[Event]

    def __init__(self, events: list[Event], due_at: str | None = None) -> None:
        self.events = events
        self.due_at = due_at

    def edit(self, **kwargs: Any) -> FakeEditable:
        self.events.append(("editable_edit", kwargs))

        return self


class FakeAssignment:
    id: int
    description: str | None
    events: list[Event]
    published: bool

    def __init__(
        self,
        events: list[Event],
        published: bool = True,
    ) -> None:
        self.id = 1
        self.description = None
        self.events = events
        self.published = published

    def edit(self, **kwargs: Any) -> FakeAssignment:
        self.events.append(("assignment_edit", kwargs))

        return self


class FakeCanvasSync(CanvasSync):
    page: FakePage
    updated_pages: list[dict[str, str]]

    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.updated_pages = []

    def update_page_by_title(self, title: str, html: str) -> FakePage:
        self.updated_pages.append({"title": title, "html": html})

        return self.page


class FakeAssignmentCanvasSync(CanvasSync):
    assignment: FakeAssignment

    def __init__(self, assignment: FakeAssignment) -> None:
        self.assignment = assignment

    def get_assignment(self, name: str) -> FakeAssignment | None:
        return self.assignment


def fake_render_markdown(
    canvas_course: Any,
    source: Any,
    template_vars: dict[str, Any] | None = None,
) -> str:
    return "<p>Lesson</p>"


def page_item() -> dict[str, Any]:
    return {
        "title": "Lesson",
        "page_contents": "# Lesson",
        "published": True,
        "publish_at": "2026-01-12T09:00:00-05:00",
        "indent": 0,
    }


def page_item_with_unlock_at() -> dict[str, Any]:
    return {
        "title": "Lesson",
        "page_contents": "# Lesson",
        "published": True,
        "unlock_at": "2026-01-12T09:00:00-05:00",
        "indent": 0,
    }


def test_sync_date_attrs_uses_dynamic_payload_key() -> None:
    events: list[Event] = []
    obj = FakeEditable(events)

    sync_date_attrs(
        {"due_at": "2026-01-12T09:00:00-05:00"},
        obj,
        "assignment",
        ["due_at"],
    )

    assert events == [
        (
            "editable_edit",
            {"assignment": {"due_at": "2026-01-12T09:00:00-05:00"}},
        )
    ]


def test_sync_date_attrs_skips_matching_existing_date() -> None:
    events: list[Event] = []
    obj = FakeEditable(events, due_at="2026-01-12T09:00:00-05:00")

    sync_date_attrs(
        {"due_at": "2026-01-12T09:00:00-05:00"},
        obj,
        "assignment",
        ["due_at"],
    )

    assert events == []


def test_create_page_item_sets_publish_at_after_module_item_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_module, "render_markdown", fake_render_markdown)
    events: list[Event] = []
    sync_obj = FakeCanvasSync(FakePage("lesson-url", events))
    course_module = FakeModule(events)

    result = sync_obj.create_module_item(course_module, page_item(), 0)

    assert result is course_module.module_item
    assert sync_obj.updated_pages == [
        {"title": "Lesson", "html": "<p>Lesson</p>"}
    ]
    assert events == [
        (
            "create_module_item",
            {
                "title": "Lesson",
                "type": "Page",
                "position": 1,
                "indent": 0,
                "page_url": "lesson-url",
            },
        ),
        ("module_item_edit", {"module_item": {"published": True}}),
        (
            "page_edit",
            {"wiki_page": {"publish_at": "2026-01-12T09:00:00-05:00"}},
        ),
    ]


def test_create_page_item_uses_unlock_at_as_publish_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_module, "render_markdown", fake_render_markdown)
    events: list[Event] = []
    sync_obj = FakeCanvasSync(FakePage("lesson-url", events))
    course_module = FakeModule(events)

    result = sync_obj.create_module_item(
        course_module, page_item_with_unlock_at(), 0
    )

    assert result is course_module.module_item
    assert events == [
        (
            "create_module_item",
            {
                "title": "Lesson",
                "type": "Page",
                "position": 1,
                "indent": 0,
                "page_url": "lesson-url",
            },
        ),
        ("module_item_edit", {"module_item": {"published": True}}),
        (
            "page_edit",
            {"wiki_page": {"publish_at": "2026-01-12T09:00:00-05:00"}},
        ),
    ]


def test_sync_page_item_sets_publish_at_after_module_item_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_module, "render_markdown", fake_render_markdown)
    events: list[Event] = []
    sync_obj = FakeCanvasSync(FakePage("lesson-url", events))
    course_item = FakeModuleItem(events)

    synchronized = sync_obj.sync_module_item(
        FakeModule(events), page_item(), 0, course_item
    )

    assert synchronized
    assert sync_obj.updated_pages == [
        {"title": "Lesson", "html": "<p>Lesson</p>"}
    ]
    assert events == [
        (
            "module_item_edit",
            {
                "module_item": {
                    "title": "Lesson",
                    "indent": 0,
                    "position": 1,
                    "page_url": "lesson-url",
                    "published": True,
                }
            },
        ),
        (
            "page_edit",
            {"wiki_page": {"publish_at": "2026-01-12T09:00:00-05:00"}},
        ),
    ]


def test_sync_page_item_reasserts_matching_publish_at_after_publish_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_module, "render_markdown", fake_render_markdown)
    events: list[Event] = []
    sync_obj = FakeCanvasSync(
        FakePage(
            "lesson-url",
            events,
            publish_at="2026-01-12T09:00:00-05:00",
        )
    )
    course_item = FakeModuleItem(events)

    synchronized = sync_obj.sync_module_item(
        FakeModule(events), page_item(), 0, course_item
    )

    assert synchronized
    assert events == [
        (
            "module_item_edit",
            {
                "module_item": {
                    "title": "Lesson",
                    "indent": 0,
                    "position": 1,
                    "page_url": "lesson-url",
                    "published": True,
                }
            },
        ),
        (
            "page_edit",
            {"wiki_page": {"publish_at": "2026-01-12T09:00:00-05:00"}},
        ),
    ]


def test_sync_assignment_item_unpublishes_assignment() -> None:
    events: list[Event] = []
    assignment = FakeAssignment(events, published=True)
    sync_obj = FakeAssignmentCanvasSync(assignment)

    result = sync_obj.sync_assignment_item(
        {
            "title": "Lab: The Metacircular Evaluator",
            "published": False,
        }
    )

    assert result is assignment
    assert events == [
        ("assignment_edit", {"assignment": {"published": False}})
    ]
