from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml
from canvasapi.course import Course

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
