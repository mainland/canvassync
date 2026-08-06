from __future__ import annotations

import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from canvassync import quiz as quiz_sync
from canvassync.util import format_canvas_datetime

if TYPE_CHECKING:
    from canvassync.sync import CanvasSync


class FakeQuizSync:
    root: Path
    course_sections: list[Any]

    def __init__(self, root: Path) -> None:
        self.root = root
        self.config: dict[str, Any] = {}
        self.course = SimpleNamespace(id=1)
        self.course_sections = [
            SimpleNamespace(id=10, sis_section_id="CS-001"),
        ]

    def get_page_by_title(self, title: str) -> None:
        return None

    def upload_file(
        self, filepath: Path, check_contents: bool = False
    ) -> tuple[bool, Any]:
        return False, SimpleNamespace(id=1)

    def resolve_section_id(self, section_name: str) -> int:
        if section_name == "Lecture":
            return 20

        raise ValueError(f"Unknown section '{section_name}'")

    def module_assignment_override_title(
        self, override: dict[str, Any]
    ) -> str:
        if "course_section_id" in override:
            return f"Section {override['course_section_id']}"

        return "Override"


def fake_render_markdown_contents(
    sync_obj: Any,
    contents: str,
    source: Path | str,
    template_vars: dict[str, Any] | None = None,
) -> str:
    if template_vars is None:
        template_vars = {}

    rendered = contents
    for key, value in template_vars.items():
        rendered = rendered.replace(f"{{{{ {key} }}}}", str(value))

    return rendered


def fake_render_template(
    sync_obj: Any,
    source: Path | str,
    template_vars: dict[str, Any] | None = None,
) -> str:
    if template_vars is None:
        template_vars = {}

    rendered = str(source)
    for key, value in template_vars.items():
        rendered = rendered.replace(f"{{{{ {key} }}}}", str(value))

    return rendered


def fake_render_markdown_html(
    sync_obj: Any,
    contents: str,
    source: Path | str,
    template_vars: dict[str, Any] | None = None,
) -> str:
    rendered = fake_render_markdown_contents(
        sync_obj,
        contents,
        source,
        template_vars,
    )

    return f"<p>{rendered}</p>"


def fake_sync(root: Path) -> CanvasSync:
    """Make a stand-in for the course that the quiz helpers read.

    Args:
        root: The course root directory.

    Returns:
        A fake that provides what the quiz helpers use, typed as the course.
    """
    return cast("CanvasSync", FakeQuizSync(root))


def test_format_canvas_datetime_returns_iso_datetime() -> None:
    value = datetime.datetime(
        2026,
        6,
        23,
        14,
        45,
        tzinfo=datetime.UTC,
    )

    assert format_canvas_datetime(value) == "2026-06-23T14:45:00+00:00"


def test_load_quiz_config_defaults_title(tmp_path: Path) -> None:
    source = tmp_path / "quiz.yaml"
    source.write_text("quiz_type: assignment\n", encoding="utf8")
    sync = fake_sync(tmp_path)

    config = quiz_sync.load_quiz_config(
        sync,
        {"title": "Exit Ticket"},
        source,
    )

    assert config == {
        "title": "Exit Ticket",
        "quiz_type": "assignment",
    }


def test_quiz_source_path_rejects_missing_spec(tmp_path: Path) -> None:
    sync = fake_sync(tmp_path)

    with pytest.raises(FileNotFoundError):
        quiz_sync.quiz_source_path(sync, {"quiz": "missing.yaml"})


def test_quiz_attrs_renders_description_and_defaults_published(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        quiz_sync,
        "render_markdown_contents",
        fake_render_markdown_contents,
    )
    sync = fake_sync(tmp_path)

    attrs = quiz_sync.quiz_attrs(
        sync,
        {"title": "Fallback", "vars": {"topic": "scope"}},
        {
            "title": "Quiz",
            "description": "About {{ topic }}",
            "due_at": datetime.datetime(2026, 6, 23, 14, 45),
        },
        Path("quiz.yaml"),
    )

    assert attrs["title"] == "Quiz"
    assert attrs["description"] == "About scope"
    assert attrs["due_at"].startswith("2026-06-23T14:45:00")
    assert attrs["published"] is False


def test_quiz_question_payload_normalizes_answers_and_feedback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        quiz_sync,
        "render_markdown_contents",
        fake_render_markdown_html,
    )
    monkeypatch.setattr(
        quiz_sync,
        "render_template",
        fake_render_template,
    )
    sync = fake_sync(tmp_path)

    payload = quiz_sync.quiz_question_payload(
        sync,
        {
            "id": "core",
            "type": "multiple_choice",
            "points": 2,
            "prompt": "Choose {{ thing }}",
            "answers": [
                {"text": "A", "correct": True, "feedback": "Good {{ thing }}"},
                {"text": "B"},
            ],
            "feedback": {"incorrect": "Try {{ thing }} again"},
        },
        1,
        {"title": "Quiz"},
        Path("quiz.yaml"),
        template_vars={"thing": "one"},
    )

    assert payload == {
        "question_name": "core",
        "question_text": "<p>Choose one</p>",
        "question_type": "multiple_choice_question",
        "position": 1,
        "points_possible": 2,
        "incorrect_comments": "Try one again",
        "answers": [
            {
                "answer_text": "A",
                "answer_weight": 100,
                "answer_comments": "<p>Good one</p>",
            },
            {"answer_text": "B", "answer_weight": 0},
        ],
    }


def test_quiz_question_answers_expands_true_false(
    tmp_path: Path,
) -> None:
    sync = fake_sync(tmp_path)

    answers = quiz_sync.quiz_question_answers(
        sync,
        {"answer": False},
        "true_false_question",
        Path("quiz.yaml"),
    )

    assert answers == [
        {"answer_text": "True", "answer_weight": 0},
        {"answer_text": "False", "answer_weight": 100},
    ]


def test_quiz_answer_payload_renders_multiple_choice_markdown_as_text(
    tmp_path: Path,
) -> None:
    sync = fake_sync(tmp_path)

    payload = quiz_sync.quiz_answer_payload(
        sync,
        {"text": "`Add X (Mul (Lit 2) Y)`", "correct": True},
        "multiple_choice_question",
        Path("quiz.yaml"),
    )

    assert payload == {
        "answer_text": "Add X (Mul (Lit 2) Y)",
        "answer_weight": 100,
    }


def test_normalize_quiz_availability_override_resolves_section(
    tmp_path: Path,
) -> None:
    sync = fake_sync(tmp_path)

    override = quiz_sync.normalize_quiz_availability_override(
        sync,
        {
            "section_sis_id": "CS-001",
            "due_at": datetime.datetime(2026, 6, 23, 14, 45),
        },
    )

    assert override["course_section_id"] == 10
    assert override["title"] == "Section 10"
    assert override["due_at"].startswith("2026-06-23T14:45:00")


def test_assignment_override_key_sorts_student_ids(tmp_path: Path) -> None:
    sync = fake_sync(tmp_path)

    assert quiz_sync.assignment_override_key(
        sync,
        {"student_ids": [3, 1, 2]},
    ) == (
        "students",
        ("1", "2", "3"),
    )
