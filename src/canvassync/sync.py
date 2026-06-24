"""Synchronize a Canvas course with its description in a configuration file."""

import datetime
import importlib.resources
import logging
import re
import sys
from collections.abc import Callable
from contextlib import ExitStack
from functools import cached_property
from pathlib import Path
from typing import Any, Literal, cast

import css_inline
import dateutil.parser
import pypandoc
import tzlocal
import yaml
from bs4 import BeautifulSoup
from canvasapi import Canvas
from canvasapi import __version__ as canvasapi_version
from canvasapi.assignment import Assignment
from canvasapi.course import Course
from canvasapi.file import File
from canvasapi.folder import Folder
from canvasapi.module import Module, ModuleItem
from canvasapi.page import Page
from jinja2 import Environment, FileSystemLoader
from rich import print

from .quiz import QuizSyncMixin

logger = logging.getLogger(__name__)

type TextSource = Path | str
"""A text source. Either a path to a file or a raw string."""

type ConfigDict = dict[str, Any]
"""A course configuration dictionary."""

type ModuleItemConfig = dict[str, Any]
"""The configuration of one module item."""

type ModuleAssignmentOverrideConfig = dict[str, Any]
"""The configuration of one module assignment override."""


def normalize_html(html: str) -> str:
    """Normalize HTML so that equivalent documents compare equal.

    Args:
        html: The HTML text to normalize.

    Returns:
        The HTML, parsed and pretty-printed.
    """
    soup = BeautifulSoup(html, "lxml")

    return soup.prettify()


def html_equiv(a: str, b: str) -> bool:
    """Test whether two HTML texts are equivalent after normalization.

    Args:
        a: The first HTML text.
        b: The second HTML text.

    Returns:
        True if both texts have the same normalized form.
    """
    return normalize_html(a) == normalize_html(b)


def parse_datetime(date: str) -> datetime.datetime:
    """Parse a date and time in the local time zone.

    Fields that the text omits come from midnight today in the local time zone.

    Args:
        date: The text to parse.

    Returns:
        The parsed date and time.
    """
    default_date = datetime.datetime.combine(
        datetime.datetime.now(),
        datetime.time(0, tzinfo=tzlocal.get_localzone()),
    )

    return dateutil.parser.parse(date, default=default_date)


def make_filter(
    keywords: list[str] | None, regexps: list[str] | None = None
) -> Callable[[str], bool] | None:
    """Create a string filter predicate.

    The predicate returns true for any string in which any of the keywords or
    regular expressions occurs.

    Args:
        keywords: Keywords to match literally.
        regexps: Regular expressions to match. Defaults to none.

    Returns:
        The predicate, or None if neither keywords nor regular expressions were
        given.
    """
    if keywords is None:
        keywords = []

    if regexps is None:
        regexps = []

    if len(keywords) == 0 and len(regexps) == 0:
        return None

    regexp = "|".join([re.escape(k) for k in keywords] + regexps)
    pat = re.compile(regexp)

    return lambda s: bool(pat.search(s))


def flatten_items(
    items: list[ModuleItemConfig], indent: int = 0
) -> list[ModuleItemConfig]:
    """Flatten nested module items.

    Each item gains an `indent` key that holds its nesting depth, and it loses
    its `items` key. The items are modified in place.

    Args:
        items: The module items, whose entries may nest further items under an
            `items` key.
        indent: The nesting depth of `items`.

    Returns:
        The items and all their descendants in document order.
    """
    result: list[ModuleItemConfig] = []

    for item in items:
        flat_item = dict(item)
        flat_item["indent"] = indent

        subitems = []
        if "items" in flat_item:
            subitems = flatten_items(flat_item["items"], indent=indent + 1)
            del flat_item["items"]

        result.append(flat_item)
        result += subitems

    return result


ItemType = Literal[
    "Page",
    "ExternalUrl",
    "ExternalTool",
    "SubHeader",
    "File",
    "Assignment",
    "Quiz",
]


def item_type(item: ModuleItemConfig) -> ItemType:
    """Determine the Canvas module item type of an item.

    Args:
        item: The configuration of a module item.

    Returns:
        The Canvas type that the keys of `item` select. An item without any of
        the keys that select a type is a sub-header.
    """
    if "page" in item:
        return "Page"

    if "page_contents" in item:
        return "Page"

    if "url" in item:
        return "ExternalUrl"

    if "external_tool" in item:
        return "ExternalTool"

    if "file" in item:
        return "File"

    if "assignment" in item:
        return "Assignment"

    if "quiz" in item:
        return "Quiz"

    return "SubHeader"


def get_page_source(item: ModuleItemConfig) -> TextSource:
    """Get the source of a page item.

    Args:
        item: The configuration of a module item of type `Page`.

    Returns:
        The path to the page's Markdown file if the item has a `page` key, and
        otherwise the Markdown text in its `page_contents` key.
    """
    assert item_type(item) == "Page"

    if "page" in item:
        return Path(item["page"])
    else:
        return cast(str, item["page_contents"])


class CanvasSync(QuizSyncMixin):
    """A course on Canvas and the configuration that describes it.

    Attributes:
        config: The course configuration.
        root: The directory that relative paths in the configuration refer to.
    """

    config: ConfigDict
    root: Path

    _folders: list[Folder] | None = None
    """Cached folders"""

    def __init__(
        self,
        config_path: Path,
        root: Path | None = None,
        api_key: str | None = None,
    ) -> None:
        """Read a course configuration.

        Args:
            config_path: The path to the YAML configuration file.
            root: The directory that relative paths in the configuration refer
                to. Defaults to the directory of the configuration file.
            api_key: The Canvas API key. Defaults to the key in the
                configuration file.
        """
        with config_path.open("r", encoding="utf8") as f:
            self.config = yaml.safe_load(f)

        self._api_key = api_key

        if root is None:
            self.root = config_path.parent
        else:
            self.root = root

    @property
    def api_url(self) -> str:
        """The Canvas API URL."""
        return cast(str, self.config["api_url"])

    @property
    def api_key(self) -> str:
        """The Canvas API key."""
        if self._api_key is not None:
            return self._api_key

        return cast(str, self.config["api_key"])

    @property
    def course_sis(self) -> str | None:
        """The SIS identifier of the course, if it has one."""
        return cast(str | None, self.config.get("course_sis"))

    @property
    def course_id(self) -> int | str | None:
        """The Canvas identifier of the course, if there is one."""
        return cast(int | str | None, self.config.get("course_id"))

    @cached_property
    def canvas(self) -> Canvas:
        """The Canvas API object.

        Returns:
            The API object for the configured URL and key.
        """
        return Canvas(self.api_url, self.api_key)

    @cached_property
    def course(self) -> Course:
        """The Canvas course, with its syllabus.

        Returns:
            The course that the configuration names.

        Raises:
            ValueError: If the configuration has neither a course SIS
                identifier nor a course identifier.
        """
        kwargs = {"include[]": "syllabus_body"}

        if self.course_id is not None:
            return self.canvas.get_course(self.course_id, **kwargs)

        if self.course_sis is None:
            raise ValueError(
                "config must define either course_sis or course_id"
            )

        return self.canvas.get_course(
            self.course_sis, use_sis_id=True, **kwargs
        )

    def get_assignment(self, name: str) -> Assignment | None:
        """Find an assignment by name.

        Args:
            name: The name of the assignment.

        Returns:
            The first assignment with that name, or None if there is none.
        """
        assignments = self.course.get_assignments()

        for assignment in assignments:
            if assignment.name == name:
                return assignment

        return None

    @cached_property
    def course_sections(self) -> list[Any]:
        """The sections of the Canvas course.

        Returns:
            The course sections, fetched once.
        """
        return list(self.course.get_sections())

    def resolve_section_id(self, name: str) -> int:
        """Resolve a Canvas course section name to its ID.

        Args:
            name: The name of the section.

        Returns:
            The identifier of the section with that name.

        Raises:
            ValueError: If no section, or more than one, has that name.
        """
        matches = [
            section for section in self.course_sections if section.name == name
        ]

        if len(matches) == 1:
            return cast(int, matches[0].id)

        if len(matches) == 0:
            raise ValueError(f"Cannot find Canvas section '{name}'")

        raise ValueError(f"Multiple Canvas sections are named '{name}'")

    def section_name(self, section_id: int | str) -> str | None:
        """Find the name of a Canvas course section.

        Args:
            section_id: The identifier of the section.

        Returns:
            The name of the section, or None if there is no such section.
        """
        for section in self.course_sections:
            if str(section.id) == str(section_id):
                return cast(str, section.name)

        return None

    def get_folder(self, folderpath: str) -> Folder | None:
        """Find a folder by name.

        Args:
            folderpath: The name of the folder.

        Returns:
            The first folder with that name, or None if there is none.
        """
        if self._folders is None:
            self._folders = list(self.course.get_folders())

        for folder in self._folders:
            if re.sub(r"^course files/", "", folder.full_name) == folderpath:
                return folder

        return None

    def get_file(
        self, filename: str, parent_folder_path: str | None = None
    ) -> File | None:
        """Find a file by name.

        Args:
            filename: The name of the file.
            parent_folder_path: The name of the folder that must hold the file.
                Defaults to any folder.

        Returns:
            The first matching file, or None if there is none or the folder
            does not exist.
        """
        folder: Folder | None = None

        if parent_folder_path is not None:
            folder = self.get_folder(parent_folder_path)
            if folder is None:
                return None

        if folder is None:
            files = self.course.get_files()
        else:
            files = folder.get_files()

        for file in files:
            if file.filename == filename:
                # If folder was specified, make sure file is in folder
                if folder is not None:
                    if file.folder_id == folder.id:
                        return file
                else:
                    return file

        return None

    def upload_file(
        self, filepath: Path, check_contents: bool = False
    ) -> tuple[bool, File]:
        """Upload a file.

        If the file already exists on Canvas and does not need to be updated,
        return the existing File object.

        Args:
            filepath: The path to the file.
            check_contents: Compare the contents of the file with the file on
                Canvas, instead of comparing modification times.

        Returns:
            A flag that is true if the file was uploaded, and the File object.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the upload fails.
        """
        # Bail if the file doesn't exist
        if not filepath.exists():
            raise FileNotFoundError(f"File '{filepath:}' does not exist")

        # Determine file's parent folder
        parent_folder_path: str = str(filepath.relative_to(self.root).parent)

        # See if a file by this name exists
        file: File | None = self.get_file(
            filepath.name, parent_folder_path=parent_folder_path
        )

        # If so, check if file has been modified
        if file is not None:
            if check_contents:
                logger.debug("Getting file contents")
                old_contents = file.get_contents(binary=True)

                with filepath.open("rb") as f:
                    new_contents = f.read()

                # Contents differ. Delete the old file and force an upload.
                if new_contents != old_contents:
                    logger.debug("File contents differ")
                    file = None
                else:
                    logger.debug("File contents identical")
            else:
                modified = datetime.datetime.fromtimestamp(
                    filepath.stat().st_mtime, tz=datetime.UTC
                )

                if modified > file.modified_at_date:
                    logger.debug("File modified")
                    file = None

        if file is not None:
            return False, file

        if file is None:
            logger.debug("Uploading '%s'", str(filepath))
            success, response = self.course.upload(
                filepath, parent_folder_path=parent_folder_path
            )
            if success:
                # If we created a new folder, invalidate folder cache
                if (
                    self._folders is not None
                    and self.get_folder(parent_folder_path) is None
                ):
                    self._folders = None

                return True, self.canvas.get_file(response["id"])

            raise ValueError(f"Could not upload {filepath:}")

    def sync_file_visibility(self, file: File, item: ModuleItemConfig) -> None:
        """Synchronize the visibility of a Canvas file.

        Args:
            file: The file on Canvas.
            item: The module item's configuration, whose published state and
                availability dates the file takes.
        """
        published = item.get("published", False)
        attrs: dict[str, Any] = {"hidden": not published}

        for date_attr in ["unlock_at", "lock_at"]:
            if date_attr in item:
                attrs[date_attr] = parse_datetime(item[date_attr]).isoformat()

        if "locked" in item:
            attrs["locked"] = item["locked"]
        elif published:
            # unlock_at/lock_at carry scheduled availability. The locked flag
            # is Canvas's separate manual lock.
            attrs["locked"] = False

        file.update(**attrs)

    def get_page(self, id_or_url: str) -> Page:
        """Get a page.

        Args:
            id_or_url: The identifier or URL slug of the page.

        Returns:
            The page.
        """
        return self.course.get_page(id_or_url)

    def get_page_by_title(self, title: str) -> Page | None:
        """Find a page by title.

        Args:
            title: The search term for the title of the page.

        Returns:
            The page, or None if no page matches.

        Raises:
            ValueError: If more than one page matches.
        """
        pages = list(self.course.get_pages(search_term=title))
        if len(pages) == 0:
            return None
        elif len(pages) == 1:
            return self.get_page(pages[0].page_id)
        else:
            raise ValueError(f"Multiple pages match '{title:}'")

    def update_page_by_title(self, title: str, html: str) -> Page:
        """Create a page, or update it if its body differs.

        Args:
            title: The title of the page.
            html: The new body of the page.

        Returns:
            The page.
        """
        page = self.get_page_by_title(title)
        if page is None:
            logger.debug("Creating page '%s'", title)
            return self.course.create_page(
                wiki_page={"title": title, "body": html}
            )

        if page.body is None or not html_equiv(html, page.body):
            logger.debug("Updating page '%s'", title)
            page.edit(wiki_page={"body": html})

        return page

    def render_template(
        self, source: TextSource, template_vars: ConfigDict | None = None
    ) -> str:
        """Render a template using Jinja.

        Args:
            source: The template text, or the path to a template file relative
                to the root.
            template_vars: Variables to add to those in the configuration.

        Returns:
            The rendered text.
        """
        if isinstance(source, Path):
            with open(self.root / source, encoding="utf8") as f:
                text = f.read()
        else:
            text = source

        loader = FileSystemLoader(self.root)
        # Avoid treating Pandoc Markdown identifiers like {#section} as Jinja
        # comments, while preserving block tags such as {% include %}.
        env = Environment(
            loader=loader,
            comment_start_string="{##",
            comment_end_string="##}",
        )

        # Add filters
        env.filters["canvas_link"] = self.canvas_link

        # Add template variables
        env.globals.update(self.config.get("vars", {}))
        if template_vars is not None:
            env.globals.update(template_vars)

        # Create and render template
        template = env.from_string(text)

        return template.render(site=self.config.get("data", None))

    def canvas_link(self, value: str) -> str:
        """Find the URL of a page, for use as a template filter.

        Args:
            value: The title of the page.

        Returns:
            The URL of the page, or an empty string if there is no such page.
        """
        page = self.get_page_by_title(value)
        if page is None:
            return ""

        return cast(str, page.html_url)

    def render_markdown(
        self, source: TextSource, template_vars: ConfigDict | None = None
    ) -> str:
        """Render Markdown to HTML using Jinja and pandoc.

        The images that the Markdown refers to are uploaded to Canvas, and the
        HTML refers to the uploaded files.

        Args:
            source: The Markdown text, or the path to a Markdown file. Images
                require a path.
            template_vars: Variables for the Jinja template.

        Returns:
            The HTML.
        """
        # First render Jinja templates in the Markdown source to get the final
        # Markdown text to convert to HTML with pandoc.
        jinja_text = self.render_template(source, template_vars)

        return self.render_markdown_text(jinja_text, source)

    def render_markdown_contents(
        self,
        contents: str,
        source: TextSource,
        template_vars: ConfigDict | None = None,
    ) -> str:
        """Render Markdown contents using source for relative assets.

        Args:
            contents: The Markdown, which may contain Jinja templates.
            source: The file or string that relative assets refer to.
            template_vars: The variables available to the template.

        Returns:
            The HTML.
        """
        jinja_text = self.render_template(contents, template_vars)

        return self.render_markdown_text(jinja_text, source)

    def render_markdown_text(self, text: str, source: TextSource) -> str:
        """Render Markdown text that has already been templated.

        Args:
            text: The Markdown.
            source: The file or string that relative assets refer to.

        Returns:
            The HTML.
        """
        # Extra Pandoc arguments to use when rendering Markdown.
        extra_args: list[str] = []

        # Use MathJax to render math.
        extra_args = ["--mathjax"]

        # Pass metadata from config
        for key, value in self.config.get("pandoc_metadata", {}).items():
            extra_args += ["--metadata", f"{key}={value}"]

        # Collect bundled Lua filters
        filter_dir = importlib.resources.files("canvassync").joinpath(
            "filters"
        )

        with ExitStack() as stack:
            for item in sorted(filter_dir.iterdir(), key=lambda f: f.name):
                if item.name.endswith(".lua"):
                    path = stack.enter_context(
                        importlib.resources.as_file(item)
                    )
                    extra_args += ["--lua-filter", str(path)]

            # Render using pandoc
            html = pypandoc.convert_text(
                text,
                to="html5+raw_html+smart",
                format="md",
                extra_args=extra_args,
            )

        return self.postprocess_html(html, source)

    def postprocess_html(self, html: str, source: TextSource) -> str:
        """Postprocess rendered HTML for Canvas.

        Args:
            html: The rendered HTML.
            source: The path or text that `html` was rendered from. Images and
                a co-located CSS file are found relative to a path.

        Returns:
            The HTML with its CSS inlined and its images uploaded to Canvas.
        """
        # Attach co-located CSS file if it exists.
        if isinstance(source, Path):
            css_path = self.root / source.with_suffix(".css")
            if css_path.exists():
                css = css_path.read_text(encoding="utf8")
                html = f"<style>\n{css}\n</style>\n{html}"

        # Inline co-located CSS file onto elements since Canvas strips <style>
        # blocks.
        html = css_inline.inline(html)

        # Upload all images
        soup = BeautifulSoup(html, "lxml")

        for img in soup.find_all("img"):
            # Upload image file
            assert isinstance(source, Path)

            img_src = cast(str, img["src"])
            _, file = self.upload_file(self.root / source.parent / img_src)

            # Replace image source with uploaded image
            file_url = f"/courses/{self.course.id:}/files/{file.id:}/preview"

            img["src"] = file_url

        return soup.prettify()

    def sync(
        self,
        limits: list[str] | None = None,
        status_callback: Callable[[str, str | None], None] | None = None,
        force_sync: bool = False,
    ) -> None:
        """Synchronize the course.

        Args:
            limits: Keywords that select the modules to synchronize. Defaults
                to all modules.
            status_callback: Called with the name of the module and the title
                of the item being synchronized, or `None` for the module
                itself.
            force_sync: Whether to synchronize module items of modules that set
                `sync` to false.
        """
        self.sync_syllabus(self.course)

        course_modules = self.course.get_modules()

        for idx, module in enumerate(self.config["modules"]):
            if len(list(course_modules)) > idx:
                course_module = course_modules[idx]
            else:
                course_module = self.course.create_module(
                    module={"name": module["name"], "position": idx}
                )

            self.sync_module(
                module,
                course_module,
                pred=make_filter(limits),
                status_callback=status_callback,
                force_sync=force_sync,
            )

    def sync_syllabus(self, course: Course) -> None:
        """Synchronize the course syllabus.

        Args:
            course: The course to update.
        """
        if "syllabus" in self.config:
            logger.debug("Rendering syllabus")

            html = self.render_markdown(Path(self.config["syllabus"]))

            if course.syllabus_body is None or not html_equiv(
                course.syllabus_body, html
            ):
                logger.debug("Updating course syllabus")
                course.update(course={"syllabus_body": html})

    def get_module_assignment_overrides(
        self, course_module: Module
    ) -> list[ModuleAssignmentOverrideConfig]:
        """Get the assignment overrides of a Canvas module.

        Args:
            course_module: The module on Canvas.

        Returns:
            The overrides that Canvas reports.
        """
        response = course_module._requester.request(
            "GET",
            "courses/"
            f"{course_module.course_id}/modules/"
            f"{course_module.id}/assignment_overrides",
            per_page=100,
        )

        return cast(list[ModuleAssignmentOverrideConfig], response.json())

    def update_module_assignment_overrides(
        self,
        course_module: Module,
        overrides: list[ModuleAssignmentOverrideConfig],
    ) -> None:
        """Replace the assignment overrides of a Canvas module.

        Args:
            course_module: The module on Canvas.
            overrides: The overrides that the module should have.
        """
        requester = course_module._requester
        url = (
            f"{requester.base_url}courses/{course_module.course_id}/"
            f"modules/{course_module.id}/assignment_overrides"
        )
        headers = {
            "Authorization": f"Bearer {requester.access_token}",
            "Content-Type": "application/json",
            "User-Agent": f"python-canvasapi/{canvasapi_version}",
        }

        response = requester._session.put(
            url,
            headers=headers,
            json={"overrides": overrides},
        )
        response.raise_for_status()

    def normalize_module_assignment_override(
        self, override: ModuleAssignmentOverrideConfig
    ) -> ModuleAssignmentOverrideConfig:
        """Convert a configuration override into Canvas API fields.

        Args:
            override: The override as the configuration gives it.

        Returns:
            The override in the form that the Canvas API takes.

        Raises:
            ValueError: If the override does not name exactly one target.
        """
        normalized: ModuleAssignmentOverrideConfig = {}

        if "id" in override:
            normalized["id"] = override["id"]

        if "title" in override:
            normalized["title"] = override["title"]

        if "section" in override:
            normalized["course_section_id"] = self.resolve_section_id(
                override["section"]
            )
        elif "course_section_id" in override:
            normalized["course_section_id"] = override["course_section_id"]

        if "student_ids" in override:
            normalized["student_ids"] = override["student_ids"]

        if "group_id" in override:
            normalized["group_id"] = override["group_id"]

        targets = [
            key
            for key in ["course_section_id", "student_ids", "group_id"]
            if key in normalized
        ]
        if len(targets) != 1:
            raise ValueError(
                "module assign_to entries must define exactly one of "
                "section, course_section_id, student_ids, or group_id"
            )

        if "title" not in normalized:
            normalized["title"] = self.module_assignment_override_title(
                normalized
            )

        return normalized

    def module_assignment_override_title(
        self, override: ModuleAssignmentOverrideConfig
    ) -> str:
        """Choose a default title for a module assignment override.

        Args:
            override: The override in Canvas API form.

        Returns:
            A title that names the override's target.
        """
        if "course_section_id" in override:
            section_name = self.section_name(override["course_section_id"])
            if section_name is not None:
                return section_name

            return f"Section {override['course_section_id']}"

        if "group_id" in override:
            return f"Group {override['group_id']}"

        return "Assigned students"

    def module_assignment_override_key(
        self, override: ModuleAssignmentOverrideConfig
    ) -> tuple[str, str | tuple[str, ...]] | None:
        """Compute a key that matches an override across representations.

        Args:
            override: The override, in configuration or Canvas form.

        Returns:
            A key naming the override's target, or None if it has none.
        """
        if "course_section_id" in override:
            return ("section", str(override["course_section_id"]))

        if "course_section" in override:
            section = cast(ConfigDict | None, override["course_section"])
            if section is not None:
                return ("section", str(section["id"]))

        if "group_id" in override:
            return ("group", str(override["group_id"]))

        if "group" in override:
            group = cast(ConfigDict | None, override["group"])
            if group is not None:
                return ("group", str(group["id"]))

        if "student_ids" in override:
            student_ids = cast(list[int | str], override["student_ids"])
            return (
                "students",
                tuple(sorted(str(student_id) for student_id in student_ids)),
            )

        if "students" in override:
            students = cast(list[ConfigDict] | None, override["students"])
            if students is not None:
                return (
                    "students",
                    tuple(sorted(str(student["id"]) for student in students)),
                )

        return None

    def merge_module_assignment_override_ids(
        self,
        desired: list[ModuleAssignmentOverrideConfig],
        current: list[ModuleAssignmentOverrideConfig],
    ) -> list[ModuleAssignmentOverrideConfig]:
        """Keep existing override identifiers where the targets match.

        Args:
            desired: The overrides that the configuration asks for.
            current: The overrides that Canvas has.

        Returns:
            The desired overrides, with an identifier added wherever Canvas has
            an override for the same target.
        """
        current_by_key: dict[
            tuple[str, str | tuple[str, ...]], ModuleAssignmentOverrideConfig
        ] = {}
        for override in current:
            key = self.module_assignment_override_key(override)
            if key is not None:
                current_by_key[key] = override

        merged = []
        for override in desired:
            merged_override = dict(override)
            key = self.module_assignment_override_key(merged_override)
            current_override = (
                current_by_key.get(key) if key is not None else None
            )

            if (
                current_override is not None
                and "id" in current_override
                and "id" not in merged_override
            ):
                merged_override["id"] = current_override["id"]

            merged.append(merged_override)

        return merged

    def sync_module_assignment_overrides(
        self,
        module: ModuleItemConfig,
        course_module: Module,
    ) -> None:
        """Synchronize the assignment overrides of a Canvas module.

        Args:
            module: The module's configuration.
            course_module: The module on Canvas.
        """
        if "assign_to" not in module:
            return

        desired = [
            self.normalize_module_assignment_override(override)
            for override in cast(
                list[ModuleAssignmentOverrideConfig],
                module["assign_to"],
            )
        ]
        current = self.get_module_assignment_overrides(course_module)
        merged = self.merge_module_assignment_override_ids(desired, current)

        self.update_module_assignment_overrides(course_module, merged)

    def find_module_item(
        self, item: ModuleItemConfig, idx: int, module_items: list[ModuleItem]
    ) -> ModuleItem | None:
        """Find the module item that corresponds to an item.

        Args:
            item: The configuration of the item.
            idx: The index of the item in its module.
            module_items: The items of the module on Canvas.

        Returns:
            The module item, or None if there is no match.
        """
        if len(module_items) > idx and module_items[idx].type == item_type(
            item
        ):
            # Items with the same title always match
            if module_items[idx].title == item["title"]:
                return module_items[idx]

            # Two sub-headers always match (we'll rename the subheader)
            if item_type(item) in ["SubHeader"]:
                return module_items[idx]

        # Don't match sub-headers by title if they're not in the same position
        # because the same sub-header may occur more than once, e.g., "Reading"
        if item_type(item) in ["SubHeader"]:
            return None

        for course_item in module_items:
            if (
                course_item.type == item_type(item)
                and course_item.title == item["title"]
            ):
                return course_item

        return None

    def sync_module(
        self,
        module: ModuleItemConfig,
        course_module: Module,
        pred: Callable[[str], bool] | None = None,
        status_callback: Callable[[str, str | None], None] | None = None,
        force_sync: bool = False,
    ) -> None:
        """Synchronize a module and its items.

        Items on Canvas beyond those in the configuration are deleted.

        Args:
            module: The configuration of the module.
            course_module: The module on Canvas.
            pred: A predicate on module names. The module is skipped if the
                predicate rejects its name. Defaults to synchronizing every
                module.
            status_callback: Called with the name of the module and the title
                of the item being synchronized, or `None` for the module
                itself.
            force_sync: Whether to synchronize module items of modules that set
                `sync` to false.
        """
        if pred is not None and not pred(course_module.name):
            return

        if status_callback is not None:
            status_callback(module["name"], None)

        logger.debug("Synchronizing module '%s'", module["name"])
        module_attrs: dict[str, Any] = {"name": module["name"]}
        if force_sync or module.get("sync", True):
            module_attrs["published"] = module.get("published", False)
        course_module.edit(module=module_attrs)

        # Set date attributes
        for date_attr in ["unlock_at"]:
            if date_attr in module:
                dt = parse_datetime(module[date_attr])

                if not hasattr(module, date_attr) or (
                    hasattr(module, date_attr)
                    and dt
                    != dateutil.parser.isoparse(getattr(module, date_attr))
                ):
                    course_module.edit(module={date_attr: dt.isoformat()})

        self.sync_module_assignment_overrides(module, course_module)

        if not force_sync and not module.get("sync", True):
            logger.debug(
                "Skipping module item sync for module '%s'", module["name"]
            )
            return

        # Get all course module items
        course_module_items = list(course_module.get_module_items())

        # Flatten module items
        module_items = flatten_items(module.get("items", []))

        # Sync module items
        for idx, item in enumerate(module_items):
            if status_callback is not None:
                status_callback(module["name"], item["title"])

            logger.debug("Looking for %s", item["title"])
            course_module_item = self.find_module_item(
                item, idx, course_module_items
            )

            # If the item doesn't exist we need to create it. If it does exist
            # but we can't synchronize it (e.g., because the file has changed),
            # we need to delete and re-create it.
            create = False

            if course_module_item is None:
                logger.debug("Not found, creating")
                create = True
            else:
                if not self.sync_module_item(
                    course_module, item, idx, course_module_item
                ):
                    logger.debug(
                        "Cannot synchronize, deleting and re-creating"
                    )
                    course_module_item.delete()
                    create = True

            if create:
                course_module_item = self.create_module_item(
                    course_module, item, idx
                )
                course_module_items.insert(idx, course_module_item)
                # Re-fetching module items reduces churn, but it is expensive,
                # so we suffer the temporary churn.
                # course_module_items = list(course_module.get_module_items())

        # Delete extra course items
        course_module_items = list(course_module.get_module_items())

        for course_module_item in course_module_items[len(module_items) :]:
            logger.debug("Deleting extra item: %s", course_module_item)
            course_module_item.delete()

    def create_module_item(
        self, course_module: Module, item: ModuleItemConfig, idx: int
    ) -> ModuleItem:
        """Create a module item.

        Args:
            course_module: The module that receives the item.
            item: The configuration of the item.
            idx: The index of the item in the module.

        Returns:
            The new module item.

        Raises:
            ValueError: If the type of the item cannot be created.
        """
        the_type = item_type(item)

        logger.debug(
            "Creating module item (%s) '%s' at index %d",
            the_type,
            item["title"],
            idx,
        )

        title = item["title"]

        attrs = {
            "title": title,
            "type": the_type,
            "position": idx + 1,
            "indent": item["indent"],
        }

        if the_type == "Page":
            html = self.render_markdown(
                get_page_source(item), template_vars=item.get("vars")
            )

            page = self.update_page_by_title(title, html)

            attrs["page_url"] = page.url
        elif the_type == "ExternalUrl":
            attrs["external_url"] = item["url"]
            attrs["new_tab"] = item.get("new_tab", False)
        elif the_type == "ExternalTool":
            if "external_tool_id" not in item:
                raise ValueError("ExternalTool items require external_tool_id")

            attrs["content_id"] = item["external_tool_id"]
            attrs["external_url"] = item["external_tool"]
            attrs["new_tab"] = item.get("new_tab", False)
        elif the_type == "SubHeader":
            pass
        elif the_type == "File":
            filepath: Path = self.root / Path(item["file"])
            _, file = self.upload_file(filepath)
            self.sync_file_visibility(file, item)

            attrs["content_id"] = file.id
        elif the_type == "Assignment":
            assignment = self.sync_assignment_item(item)

            attrs["content_id"] = assignment.id
        elif the_type == "Quiz":
            quiz = self.sync_quiz_item(item)

            attrs["content_id"] = quiz.id
        else:
            raise ValueError(f"Can't create item type {the_type:}")

        course_item = course_module.create_module_item(module_item=attrs)

        # We must set the published flag after item creation
        course_item.edit(
            module_item={"published": item.get("published", False)}
        )

        return course_item

    def sync_module_item(
        self,
        course_module: Module,
        item: ModuleItemConfig,
        idx: int,
        course_item: ModuleItem,
    ) -> bool:
        """Synchronize a module item with its configuration.

        Args:
            course_module: The module that holds the item.
            item: The configuration of the item.
            idx: The index of the item in the module.
            course_item: The module item on Canvas.

        Returns:
            True if the item was synchronized, or False if it must be deleted
            and re-created.

        Raises:
            ValueError: If the type of the item differs from that of the module
                item, or is not one that can be synchronized.
        """
        the_type = item_type(item)

        logger.debug(
            "Synchronizing '%s' (%s) with '%s' (%s)",
            item["title"],
            the_type,
            course_item.title,
            course_item.type,
        )

        if the_type != course_item.type:
            raise ValueError(
                f"Cannot synchronize {the_type:} with {course_item.type:}"
            )

        # Determine item title, indent, and position
        title = item["assignment"] if "assignment" in item else item["title"]

        attrs = {
            "title": title,
            "indent": item["indent"],
            "position": idx + 1,
        }

        if the_type == "Page":
            html = self.render_markdown(
                get_page_source(item), template_vars=item.get("vars")
            )
            page = self.update_page_by_title(item["title"], html)

            attrs["page_url"] = page.url
        elif the_type == "ExternalUrl":
            if course_item.external_url != item["url"]:
                attrs["external_url"] = item["url"]

            if course_item.new_tab != item.get("new_tab", False):
                attrs["new_tab"] = item.get("new_tab", False)
        elif the_type == "ExternalTool":
            external_tool_id = item.get("external_tool_id")
            if external_tool_id is not None and str(
                course_item.content_id
            ) != str(external_tool_id):
                return False

            if course_item.external_url != item["external_tool"]:
                attrs["external_url"] = item["external_tool"]

            if course_item.new_tab != item.get("new_tab", False):
                attrs["new_tab"] = item.get("new_tab", False)
        elif the_type == "SubHeader":
            pass
        elif the_type == "File":
            filepath: Path = self.root / Path(item["file"])

            if not filepath.exists():
                print(
                    "[red]Not updating because file "
                    f"'{filepath:}' does not exist[/red]"
                )
            else:
                _, file = self.upload_file(filepath)

                self.sync_file_visibility(file, item)

                if course_item.content_id != file.id:
                    return False
        elif the_type == "Assignment":
            assignment = self.sync_assignment_item(item)

            attrs["content_id"] = assignment.id
        elif the_type == "Quiz":
            quiz = self.sync_quiz_item(item)

            attrs["content_id"] = quiz.id
        else:
            raise ValueError(f"Can't handle item type {the_type:}")

        logger.debug("Updating %s '%s'", course_item.type, item["title"])

        # We can't unpublish a file
        if the_type != "File":
            attrs["published"] = item.get("published", False)

        course_item.edit(module_item=attrs)

        return True

    def sync_assignment_item(self, item: ModuleItemConfig) -> Assignment:
        """Synchronize an assignment with a module item's configuration.

        Updates the description, dates, and points of the assignment that has
        the item's title. Exits if no such assignment exists.

        Args:
            item: The configuration of an assignment module item.

        Returns:
            The assignment on Canvas.
        """
        assignment = self.get_assignment(item["title"])

        if assignment is None:
            print(
                f"[red]Cannot find assignment {item['title']:}[/red]",
                file=sys.stderr,
            )
            sys.exit(1)

        if "description" in item:
            html = self.render_markdown(
                Path(item["description"]), template_vars=item.get("vars")
            )
        elif "description_contents" in item:
            html = self.render_markdown(
                cast(str, item["description_contents"]),
                template_vars=item.get("vars"),
            )
        else:
            html = None

        if html is not None and (
            assignment.description is None
            or not html_equiv(assignment.description, html)
        ):
            assignment.edit(assignment={"description": html})

        for date_attr in ["due_at", "lock_at", "unlock_at"]:
            if date_attr in item:
                dt = parse_datetime(item[date_attr])

                if not getattr(assignment, date_attr, None) or (
                    dt
                    != dateutil.parser.isoparse(getattr(assignment, date_attr))
                ):
                    assignment.edit(assignment={date_attr: dt.isoformat()})

        for attr in ["points_possible"]:
            if attr in item and getattr(assignment, attr, None) != item[attr]:
                assignment.edit(assignment={attr: item[attr]})

        return assignment
