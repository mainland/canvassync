from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from canvasapi import __version__ as canvasapi_version

from canvassync.course import CanvasCourse


class FakeResponse:
    def __init__(self, payload: Any = None) -> None:
        self.payload = payload
        self.raise_for_status_called = False

    def json(self) -> Any:
        return self.payload

    def raise_for_status(self) -> None:
        self.raise_for_status_called = True


class FakeSession:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "kwargs": kwargs,
            }
        )

        return self.response


def fake_course(response: FakeResponse) -> tuple[CanvasCourse, Any]:
    sync = object.__new__(CanvasCourse)
    requester = SimpleNamespace(
        access_token="token",
        base_url="https://canvas.example/api/v1/",
        _session=FakeSession(response),
    )
    sync.course = SimpleNamespace(_requester=requester)
    canvas_object = SimpleNamespace()

    return sync, canvas_object


def test_canvas_get_sets_auth_headers_and_query_params() -> None:
    response = FakeResponse(payload=[])
    sync, _canvas_object = fake_course(response)

    result = sync.canvas_get(
        "courses/1/modules/2/assignment_overrides",
        per_page=100,
    )

    assert result is response
    assert response.raise_for_status_called
    assert sync.course._requester._session.calls == [
        {
            "method": "GET",
            "url": (
                "https://canvas.example/api/v1/"
                "courses/1/modules/2/assignment_overrides"
            ),
            "kwargs": {
                "headers": {
                    "Authorization": "Bearer token",
                    "User-Agent": f"python-canvasapi/{canvasapi_version}",
                },
                "params": {"per_page": 100},
            },
        }
    ]


def test_canvas_put_sets_json_content_type() -> None:
    response = FakeResponse()
    sync, _canvas_object = fake_course(response)

    sync.canvas_put(
        "courses/1/modules/2/assignment_overrides",
        json={"overrides": []},
    )

    call = sync.course._requester._session.calls[0]

    assert call["method"] == "PUT"
    assert call["kwargs"]["headers"]["Authorization"] == "Bearer token"
    assert call["kwargs"]["headers"]["Content-Type"] == "application/json"
    assert call["kwargs"]["json"] == {"overrides": []}


def test_get_module_assignment_overrides_uses_canvas_get() -> None:
    response = FakeResponse(payload=[{"id": 1}])
    sync, course_module = fake_course(response)
    course_module.course_id = 10
    course_module.id = 20

    overrides = sync.get_module_assignment_overrides(course_module)

    assert overrides == [{"id": 1}]
    assert sync.course._requester._session.calls[0]["kwargs"]["params"] == {
        "per_page": 100,
    }
