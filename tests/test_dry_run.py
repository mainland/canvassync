from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml
from canvasapi.course import Course

from canvassync import command_line
from canvassync import course as course_module
from canvassync.sync import CanvasSync


class ReadOnlyResponse:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.links: dict[str, Any] = {}

    def json(self) -> Any:
        return deepcopy(self.payload)

    def raise_for_status(self) -> None:
        pass


class ReadOnlyRequester:
    base_url = "https://canvas.example/api/v1/"
    new_quizzes_url = "https://canvas.example/api/quiz/v1/"
    access_token = "test-token"

    def __init__(self, payloads: dict[str, Any]) -> None:
        self.payloads = payloads
        self.paths: list[str] = []
        self._session = self

    def request(
        self, method: str, path: str, **kwargs: Any
    ) -> ReadOnlyResponse:
        assert method == "GET", f"Dry run attempted {method} {path}"
        path = path.removeprefix(self.base_url)
        self.paths.append(path)
        payload = self.payloads[path]
        if path == "courses/42/pages":
            search = dict(kwargs.get("_kwargs", [])).get("search_term", "")
            payload = [page for page in payload if search in page["title"]]
        return ReadOnlyResponse(payload)


def make_sync(
    tmp_path: Path,
    modules: list[dict[str, Any]],
    payloads: dict[str, Any] | None = None,
    **config: Any,
) -> tuple[CanvasSync, ReadOnlyRequester]:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"modules": modules, **config}), encoding="utf8"
    )
    sync = CanvasSync(config_path, dry_run=True)
    requester = ReadOnlyRequester(
        {
            "courses/42/modules": [],
            "courses/42/pages": [],
            "courses/42/folders": [],
            "courses/42/quizzes": [],
            "courses/42/assignments": [],
            "courses/42/sections": [],
            **(payloads or {}),
        }
    )
    sync.course = Course(requester, {"id": 42, "syllabus_body": None})
    return sync, requester


def write_content(tmp_path: Path) -> None:
    (tmp_path / "image.png").write_bytes(b"image")
    (tmp_path / "handout.pdf").write_bytes(b"handout")
    (tmp_path / "lesson.md").write_text("# Lesson\n\n![Diagram](image.png)")
    (tmp_path / "quiz.yaml").write_text(
        yaml.safe_dump(
            {
                "published": True,
                "questions": [
                    {"id": name, "type": "essay", "prompt": name}
                    for name in ("keep", "added")
                ],
                "availability": [
                    {"course_section_id": section} for section in (7, 9)
                ],
            }
        )
    )


def content_items() -> list[dict[str, Any]]:
    return [
        {
            "title": "Lesson",
            "page": "lesson.md",
            "publish_at": "2026-10-20T09:00:00-04:00",
        },
        {"title": "Handout", "file": "handout.pdf", "published": True},
        {"title": "Quiz", "quiz": "quiz.yaml"},
    ]


def test_dry_run_plans_new_content_and_uploads_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_content(tmp_path)
    sync, requester = make_sync(
        tmp_path,
        [{"name": "Week 1", "assign_to": [], "items": content_items()}],
        syllabus="lesson.md",
    )

    sync.sync()

    output = capsys.readouterr().err
    for action in (
        "update course syllabus",
        "create module 'Week 1'",
        "create page 'Lesson'",
        "set assignment overrides for module 'Week 1'",
        "publish_at",
        "create classic quiz 'Quiz'",
        "create question 'keep'",
        "update file 'handout.pdf' (hidden, locked)",
        "create availability override",
    ):
        assert action in output
    assert output.count("upload file '") == 2
    assert all("/-" not in path for path in requester.paths)

    sync.sync()
    assert capsys.readouterr().err == output


def test_dry_run_updates_reorders_replaces_and_deletes_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_content(tmp_path)
    assignment = {
        "id": 77,
        "course_id": 42,
        "name": "Homework",
        "description": None,
        "published": True,
        "points_possible": 1,
    }
    items = [
        {"id": 100, "title": "Extra", "type": "SubHeader", "indent": 0},
        {"id": 101, "title": "Lesson", "type": "Page", "indent": 0},
        {
            "id": 102,
            "title": "Handout",
            "type": "File",
            "indent": 0,
            "content_id": 88,
        },
        {"id": 103, "title": "Quiz", "type": "Quiz", "indent": 0},
        {"id": 104, "title": "Homework", "type": "Assignment", "indent": 0},
    ]
    sync, requester = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "assign_to": [],
                "items": [
                    *content_items(),
                    {
                        "title": "Homework",
                        "assignment": "Homework",
                        "description_contents": "Updated",
                        "points_possible": 5,
                        "due_at": "2026-10-20T09:00:00-04:00",
                    },
                ],
            }
        ],
        {
            "courses/42/modules": [{"id": 1, "name": "Week 1"}],
            "courses/42/modules/1/items": items,
            "courses/42/modules/1/assignment_overrides": [],
            "courses/42/pages": [{"title": "Lesson", "page_id": 11}],
            "courses/42/pages/11": {
                "title": "Lesson",
                "page_id": 11,
                "url": "lesson",
                "body": "Old content",
            },
            "courses/42/folders": [
                {"id": 5, "full_name": "course files/."},
            ],
            "folders/5/files": [
                {
                    "id": 88,
                    "folder_id": 5,
                    "filename": "handout.pdf",
                    "modified_at": "2000-01-01T00:00:00Z",
                }
            ],
            "courses/42/assignments": [assignment],
            "courses/42/quizzes": [
                {
                    "id": 12,
                    "title": "Quiz",
                    "published": False,
                    "unpublishable": True,
                    "assignment_id": 55,
                }
            ],
            "courses/42/quizzes/12/questions": [
                {"id": 1, "question_name": "keep"},
                {"id": 2, "question_name": "obsolete"},
            ],
            "courses/42/assignments/55": {"id": 55, "course_id": 42},
            "courses/42/assignments/55/overrides": [
                {"id": 1, "title": "Keep", "course_section_id": 7},
                {"id": 2, "title": "Obsolete", "course_section_id": 8},
            ],
        },
    )
    original = deepcopy(requester.payloads)

    sync.sync()

    output = capsys.readouterr().err
    for action in (
        "update wiki page 'Lesson' (body)",
        "delete ModuleItem 'Extra'",
        "delete ModuleItem 'Handout'",
        "create File module item 'Handout'",
        "update assignment 'Homework' (description)",
        "update assignment 'Homework' (due_at)",
        "update assignment 'Homework' (points_possible)",
        "update assignment 'Homework' (published)",
        "update question 'keep'",
        "delete QuizQuestion 'obsolete'",
        "update assignment override 'Keep'",
        "delete AssignmentOverride 'Obsolete'",
        "create availability override",
    ):
        assert action in output
    assert "delete ModuleItem 'Lesson'" not in output
    assert "delete ModuleItem 'Quiz'" not in output
    assert requester.payloads == original


@pytest.mark.parametrize("quiet", [False, True])
def test_cli_dry_run_prevents_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quiet: bool
) -> None:
    sync, requester = make_sync(tmp_path, [{"name": "New module"}])

    class FakeCanvas:
        def __init__(self, api_url: str, api_key: str) -> None:
            pass

        def get_course(self, *args: Any, **kwargs: Any) -> Course:
            return sync.course

    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "api_url": "https://canvas.example",
                "api_key": "test-token",
                "course_id": 42,
                "modules": [{"name": "New module"}],
            }
        )
    )
    monkeypatch.setattr(course_module, "Canvas", FakeCanvas)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "canvas-sync",
            "--dry-run",
            *(["--quiet"] if quiet else []),
            "--config",
            str(config),
            "sync",
        ],
    )

    assert command_line.sync() == 0
    assert requester.paths == ["courses/42/modules"]


@pytest.mark.parametrize(
    ("published", "unpublishable"), [(True, True), (False, False)]
)
def test_dry_run_preserves_quiz_question_guards(
    tmp_path: Path, published: bool, unpublishable: bool
) -> None:
    write_content(tmp_path)
    quiz_path = tmp_path / "quiz.yaml"
    quiz = yaml.safe_load(quiz_path.read_text())
    quiz["published"] = published
    quiz.pop("availability")
    quiz_path.write_text(yaml.safe_dump(quiz))
    sync, requester = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "items": [{"title": "Quiz", "quiz": "quiz.yaml"}],
            }
        ],
        {
            "courses/42/quizzes": [
                {
                    "id": 12,
                    "title": "Quiz",
                    "published": published,
                    "unpublishable": unpublishable,
                }
            ]
        },
    )

    sync.sync()

    assert not any(path.endswith("/questions") for path in requester.paths)


def test_dry_run_keeps_title_only_quizzes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sync, _ = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "items": [
                    {"title": "Quiz", "quiz": "Existing quiz"},
                    {"title": "Quiz 2", "quiz": "New quiz"},
                ],
            }
        ],
        {"courses/42/quizzes": [{"id": 12, "title": "Existing quiz"}]},
    )

    sync.sync()

    output = capsys.readouterr().err
    assert "create classic quiz 'New quiz'" in output
    assert "create classic quiz 'Existing quiz'" not in output


def test_course_dry_run_plans_upload_and_page_without_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "handout.pdf").write_bytes(b"handout")
    sync, requester = make_sync(tmp_path, [])

    uploaded, file = sync.upload_file(tmp_path / "handout.pdf")
    again, same_file = sync.upload_file(tmp_path / "handout.pdf")
    page = sync.update_page_by_title("Lesson", "<p>Body</p>")
    same_page = sync.update_page_by_title("Lesson", "<p>Body</p>")
    sync.sync_file_visibility(file, {"published": True})

    output = capsys.readouterr().err
    assert uploaded
    assert again
    assert same_file is file
    assert same_page is page
    assert output.count("Would upload file") == 1
    assert output.count("Would create page 'Lesson'") == 1
    assert "Would update file 'handout.pdf' (hidden, locked)" in output
    assert all("/-" not in path for path in requester.paths)


def test_raw_canvas_write_is_rejected_during_dry_run(tmp_path: Path) -> None:
    sync, requester = make_sync(tmp_path, [])

    with pytest.raises(ValueError, match="Cannot send PUT during a dry run"):
        sync.canvas_put("courses/42/modules/1/assignment_overrides", json={})

    assert requester.paths == []


def test_dry_run_respects_module_limits_and_sync_false(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sync, requester = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "items": [{"title": "Excluded", "page": "missing.md"}],
            },
            {
                "name": "Week 2",
                "sync": False,
                "items": [{"title": "Skipped", "page": "missing.md"}],
            },
        ],
        {
            "courses/42/modules": [
                {"id": 1, "name": "Week 1"},
                {"id": 2, "name": "Week 2"},
            ]
        },
    )

    sync.sync(limits=["Week 2"])

    assert capsys.readouterr().err == "Would update module 'Week 2' (name)\n"
    assert requester.paths == ["courses/42/modules"]


@pytest.mark.parametrize("force_sync", [False, True])
def test_dry_run_respects_force_sync_for_modules_and_nested_items(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], force_sync: bool
) -> None:
    sync, _ = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "sync": False,
                "items": [
                    {
                        "title": "Parent",
                        "sync": False,
                        "items": [{"title": "Child"}],
                    }
                ],
            }
        ],
        {
            "courses/42/modules": [{"id": 1, "name": "Week 1"}],
            "courses/42/modules/1/items": [],
        },
    )

    sync.sync(force_sync=force_sync)

    output = capsys.readouterr().err
    assert ("create SubHeader module item 'Child'" in output) == force_sync
    assert ("published" in output) == force_sync


def test_dry_run_validates_missing_quiz_source(tmp_path: Path) -> None:
    sync, _ = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "items": [
                    {"title": "Quiz", "quiz": "missing.yaml"},
                ],
            }
        ],
    )

    with pytest.raises(FileNotFoundError, match=r"missing\.yaml"):
        sync.sync()


def test_dry_run_rejects_duplicate_quiz_question_ids(tmp_path: Path) -> None:
    write_content(tmp_path)
    quiz_path = tmp_path / "quiz.yaml"
    quiz = yaml.safe_load(quiz_path.read_text())
    quiz["questions"][1]["id"] = "keep"
    quiz_path.write_text(yaml.safe_dump(quiz))
    sync, _ = make_sync(
        tmp_path,
        [
            {
                "name": "Week 1",
                "items": [
                    {"title": "Quiz", "quiz": "quiz.yaml"},
                ],
            }
        ],
    )

    with pytest.raises(ValueError, match="duplicate question ids"):
        sync.sync()
