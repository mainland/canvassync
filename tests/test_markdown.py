from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

from bs4 import BeautifulSoup

from canvassync.course import CanvasCourse
from canvassync.markdown import (
    add_source_css,
    postprocess_html,
    rewrite_image_sources,
    rewrite_math_span_delimiters,
    serialize_html_fragment,
)


def test_rewrite_math_span_delimiters_updates_display_math() -> None:
    html = (
        '<p><span class="math inline">\\(x + 1\\)</span> '
        '<span class="math display">\\[y = mx + b\\]</span></p>'
    )
    soup = BeautifulSoup(html, "lxml")

    rewrite_math_span_delimiters(soup)

    rewritten = str(soup)
    assert r"\(x + 1\)" in rewritten
    assert "$$y = mx + b$$" in rewritten
    assert r"\[" not in rewritten


def test_add_source_css_prepends_adjacent_css(tmp_path: Path) -> None:
    canvas_course = cast(CanvasCourse, SimpleNamespace(root=tmp_path))
    markdown_path = Path("lesson.md")
    (tmp_path / "lesson.css").write_text("p { color: red; }\n", "utf8")

    html = add_source_css(canvas_course, "<p>Hello</p>", markdown_path)

    assert html == "<style>\np { color: red; }\n\n</style>\n<p>Hello</p>"


def test_rewrite_image_sources_uploads_relative_images(
    tmp_path: Path,
) -> None:
    uploads: list[Path] = []
    fake = SimpleNamespace(root=tmp_path, course=SimpleNamespace(id=10))

    def upload_file(filepath: Path) -> tuple[bool, SimpleNamespace]:
        uploads.append(filepath)

        return True, SimpleNamespace(id=20)

    fake.upload_file = upload_file
    canvas_course = cast(CanvasCourse, fake)
    soup = BeautifulSoup('<p><img src="img/plot.png"/></p>', "lxml")

    rewrite_image_sources(canvas_course, soup, Path("pages/lesson.md"))

    assert uploads == [tmp_path / "pages" / "img/plot.png"]
    img = soup.find("img")
    assert img is not None
    assert img["src"] == "/courses/10/files/20/preview"


def test_serialize_html_fragment_keeps_inline_content_compact() -> None:
    soup = BeautifulSoup(
        "<h2>Problem: <code>(pow f n)</code></h2>"
        "<p>Use <strong>pure</strong> functions and "
        '<span class="math inline">\\(f^n\\)</span>.</p>',
        "lxml",
    )

    assert serialize_html_fragment(soup) == (
        "<h2>Problem: <code>(pow f n)</code></h2>"
        "<p>Use <strong>pure</strong> functions and "
        '<span class="math inline">\\(f^n\\)</span>.</p>'
    )


def test_postprocess_html_rewrites_math_spans(tmp_path: Path) -> None:
    canvas_course = cast(
        CanvasCourse, SimpleNamespace(root=tmp_path, config={})
    )
    html = '<span class="math display">\\[x^2\\]</span>'

    result = postprocess_html(canvas_course, html, "inline")

    assert "$$x^2$$" in result
    assert r"\[" not in result
