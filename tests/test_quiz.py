from __future__ import annotations

import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from canvassync.quiz import QuizSyncMixin, format_canvas_datetime


class FakeQuizSync(QuizSyncMixin):
    root: Path
    course_sections: list[Any]

    def __init__(self, root: Path) -> None:
        self.root = root
        self.course_sections = [
            SimpleNamespace(id=10, sis_section_id="CS-001"),
        ]

    def render_markdown_contents(
        self,
        contents: str,
        source: Path | str,
        template_vars: dict[str, Any] | None = None,
    ) -> str:
        if template_vars is None:
            template_vars = {}

        return contents.format(**template_vars)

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
    sync = FakeQuizSync(tmp_path)

    config = sync.load_quiz_config({"title": "Exit Ticket"}, source)

    assert config == {
        "title": "Exit Ticket",
        "quiz_type": "assignment",
    }


def test_quiz_source_path_rejects_missing_spec(tmp_path: Path) -> None:
    sync = FakeQuizSync(tmp_path)

    with pytest.raises(FileNotFoundError):
        sync.quiz_source_path({"quiz": "missing.yaml"})


def test_quiz_attrs_renders_description_and_defaults_published(
    tmp_path: Path,
) -> None:
    sync = FakeQuizSync(tmp_path)

    attrs = sync.quiz_attrs(
        {"title": "Fallback", "vars": {"topic": "scope"}},
        {
            "title": "Quiz",
            "description": "About {topic}",
            "due_at": datetime.datetime(2026, 6, 23, 14, 45),
        },
        Path("quiz.yaml"),
    )

    assert attrs["title"] == "Quiz"
    assert attrs["description"] == "About scope"
    assert attrs["due_at"].startswith("2026-06-23T14:45:00")
    assert attrs["published"] is False


def test_quiz_question_payload_normalizes_answers_and_feedback(
    tmp_path: Path,
) -> None:
    sync = FakeQuizSync(tmp_path)

    payload = sync.quiz_question_payload(
        {
            "id": "core",
            "type": "multiple_choice",
            "points": 2,
            "prompt": "Choose {thing}",
            "answers": [
                {"text": "A", "correct": True, "feedback": "Good"},
                {"text": "B"},
            ],
            "feedback": {"incorrect": "Try again"},
        },
        1,
        {"title": "Quiz"},
        Path("quiz.yaml"),
        template_vars={"thing": "one"},
    )

    assert payload == {
        "question_name": "core",
        "question_text": "Choose one",
        "question_type": "multiple_choice_question",
        "position": 1,
        "points_possible": 2,
        "incorrect_comments": "Try again",
        "answers": [
            {
                "answer_text": "A",
                "answer_weight": 100,
                "answer_comments": "Good",
            },
            {"answer_text": "B", "answer_weight": 0},
        ],
    }


def test_quiz_question_answers_expands_true_false(
    tmp_path: Path,
) -> None:
    sync = FakeQuizSync(tmp_path)

    answers = sync.quiz_question_answers(
        {"answer": False},
        "true_false_question",
        Path("quiz.yaml"),
    )

    assert answers == [
        {"answer_text": "True", "answer_weight": 0},
        {"answer_text": "False", "answer_weight": 100},
    ]


def test_normalize_quiz_availability_override_resolves_section(
    tmp_path: Path,
) -> None:
    sync = FakeQuizSync(tmp_path)

    override = sync.normalize_quiz_availability_override(
        {
            "section_sis_id": "CS-001",
            "due_at": datetime.datetime(2026, 6, 23, 14, 45),
        }
    )

    assert override["course_section_id"] == 10
    assert override["title"] == "Section 10"
    assert override["due_at"].startswith("2026-06-23T14:45:00")


def test_assignment_override_key_sorts_student_ids(tmp_path: Path) -> None:
    sync = FakeQuizSync(tmp_path)

    assert sync.assignment_override_key({"student_ids": [3, 1, 2]}) == (
        "students",
        ("1", "2", "3"),
    )
