"""Markdown rendering and Canvas HTML cleanup helpers."""

import importlib.resources
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast

import css_inline
import pypandoc
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader

from .course import CanvasCourse

type TextSource = Path | str
"""A Markdown text source.

Either a path to a file or raw Markdown text.
"""


def render_template(
    canvas_course: CanvasCourse,
    source: TextSource,
    template_vars: dict[str, Any] | None = None,
) -> str:
    """Render a Jinja template using CanvasSync configuration.

    Args:
        canvas_course: Connected Canvas course wrapper.
        source: Path to a template file or raw template text.
        template_vars: Extra template variables.

    Returns:
        Rendered template text.
    """
    if isinstance(source, Path):
        with open(canvas_course.root / source, encoding="utf8") as f:
            text = f.read()
    else:
        text = source

    loader = FileSystemLoader(canvas_course.root)
    env = Environment(
        loader=loader,
        comment_start_string="{##",
        comment_end_string="##}",
    )
    env.filters["canvas_link"] = lambda value: canvas_link(
        canvas_course, value
    )
    env.globals.update(
        cast(dict[str, Any], canvas_course.config.get("vars", {}))
    )
    if template_vars is not None:
        env.globals.update(template_vars)

    template = env.from_string(text)

    return template.render(site=canvas_course.config.get("data", None))


def canvas_link(canvas_course: CanvasCourse, value: str) -> str:
    """Return a Canvas page URL by page title.

    Args:
        canvas_course: Connected Canvas course wrapper.
        value: Canvas page title.

    Returns:
        Canvas page HTML URL, or an empty string when the page is missing.
    """
    page = canvas_course.get_page_by_title(value)
    if page is None:
        return ""

    return cast(str, page.html_url)


def render_markdown(
    canvas_course: CanvasCourse,
    source: TextSource,
    template_vars: dict[str, Any] | None = None,
) -> str:
    """Render Markdown loaded from a source to Canvas-ready HTML.

    When ``source`` is a path, the Markdown text is read from that file. When
    ``source`` is a string, the string itself is treated as Markdown text.

    Args:
        canvas_course: Connected Canvas course wrapper.
        source: Path to Markdown text or raw Markdown text.
        template_vars: Extra template variables.

    Returns:
        Canvas-ready HTML.
    """
    jinja_text = render_template(canvas_course, source, template_vars)

    return render_markdown_text(canvas_course, jinja_text, source)


def render_markdown_contents(
    canvas_course: CanvasCourse,
    contents: str,
    source: TextSource,
    template_vars: dict[str, Any] | None = None,
) -> str:
    """Render Markdown text with a separate source context.

    Use this when the Markdown text comes from a larger source file, such as a
    YAML field. ``contents`` is the Markdown to render, while ``source``
    supplies the path context for relative assets and postprocessing.

    Args:
        canvas_course: Connected Canvas course wrapper.
        contents: Raw Markdown contents.
        source: Path or text source used for relative assets.
        template_vars: Extra template variables.

    Returns:
        Canvas-ready HTML.
    """
    jinja_text = render_template(canvas_course, contents, template_vars)

    return render_markdown_text(canvas_course, jinja_text, source)


def render_markdown_text(
    canvas_course: CanvasCourse,
    text: str,
    source: TextSource,
) -> str:
    """Render already-templated Markdown text.

    Args:
        canvas_course: Connected Canvas course wrapper.
        text: Markdown text.
        source: Path or text source used for relative assets.

    Returns:
        Canvas-ready HTML.
    """
    extra_args = ["--mathjax"]

    for key, value in canvas_course.config.get("pandoc_metadata", {}).items():
        extra_args += ["--metadata", f"{key}={value}"]

    filter_dir = importlib.resources.files("canvassync").joinpath("filters")

    with ExitStack() as stack:
        for item in sorted(filter_dir.iterdir(), key=lambda f: f.name):
            if item.name.endswith(".lua"):
                path = stack.enter_context(importlib.resources.as_file(item))
                extra_args += ["--lua-filter", str(path)]

        html = pypandoc.convert_text(
            text,
            to="html5+raw_html+smart",
            format="md",
            extra_args=extra_args,
        )

    return postprocess_html(canvas_course, html, source)


def add_source_css(
    canvas_course: CanvasCourse,
    html: str,
    source: TextSource,
) -> str:
    """Add source-specific CSS before CSS inlining.

    Args:
        canvas_course: Connected Canvas course wrapper.
        html: Rendered HTML.
        source: Path or text source used for relative assets.

    Returns:
        HTML with adjacent source CSS prepended in a ``style`` element when a
        matching CSS file exists.
    """
    if not isinstance(source, Path):
        return html

    css_path = canvas_course.root / source.with_suffix(".css")
    if not css_path.exists():
        return html

    css = css_path.read_text(encoding="utf8")
    return f"<style>\n{css}\n</style>\n{html}"


def rewrite_math_span_delimiters(soup: BeautifulSoup) -> None:
    r"""Rewrite Pandoc MathJax delimiters inside math spans for Canvas.

    Pandoc's ``--mathjax`` output wraps display math in ``span.math`` elements
    containing ``\[...\]``. Canvas accepts the spans but expects dollar
    delimiters for display math in the text. Inline ``\(...\)`` delimiters
    already work and are left unchanged.

    Args:
        soup: Parsed HTML document to update in place.
    """
    for span in soup.find_all("span"):
        raw_classes = span.get("class")
        classes: list[str] = (
            list(raw_classes)
            if isinstance(raw_classes, list)
            else str(raw_classes or "").split()
        )

        if "math" not in classes or "display" not in classes:
            continue

        math_text = span.get_text().strip()
        if math_text.startswith(r"\[") and math_text.endswith(r"\]"):
            math_text = math_text[2:-2]

        span.clear()
        span.append(f"$${math_text}$$")


def rewrite_image_sources(
    canvas_course: CanvasCourse,
    soup: BeautifulSoup,
    source: TextSource,
) -> None:
    """Upload local images and rewrite their sources for Canvas.

    Args:
        canvas_course: Connected Canvas course wrapper.
        soup: Parsed HTML document to update in place.
        source: Path or text source used for relative assets.
    """
    if not isinstance(source, Path):
        return

    for img in soup.find_all("img"):
        img_src = cast(str, img["src"])
        _, file = canvas_course.upload_file(
            canvas_course.root / source.parent / img_src
        )
        file_url = (
            f"/courses/{canvas_course.course.id:}/files/{file.id:}/preview"
        )

        img["src"] = file_url


def serialize_html_fragment(soup: BeautifulSoup) -> str:
    """Serialize parsed HTML without pretty-printing inline content.

    Args:
        soup: Parsed HTML document or fragment.

    Returns:
        Compact HTML fragment without parser-added document wrappers.
    """
    root = soup.body if soup.body is not None else soup

    return "".join(str(child) for child in root.children)


def postprocess_html(
    canvas_course: CanvasCourse,
    html: str,
    source: TextSource,
) -> str:
    """Postprocess rendered HTML for Canvas.

    Args:
        canvas_course: Connected Canvas course wrapper.
        html: Rendered HTML.
        source: Path or text source used for relative assets.

    Returns:
        Canvas-ready HTML after CSS inlining and image URL rewriting.
    """
    html = add_source_css(canvas_course, html, source)
    html = css_inline.inline(html)

    soup = BeautifulSoup(html, "lxml")
    rewrite_math_span_delimiters(soup)
    rewrite_image_sources(canvas_course, soup, source)

    return serialize_html_fragment(soup)
