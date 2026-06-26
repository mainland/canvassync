"""Canvas course wrapper and low-level Canvas API helpers."""

import datetime
import logging
import re
from functools import cached_property
from pathlib import Path
from typing import Any, cast

import yaml
from bs4 import BeautifulSoup
from canvasapi import Canvas
from canvasapi import __version__ as canvasapi_version
from canvasapi.assignment import Assignment
from canvasapi.course import Course
from canvasapi.file import File
from canvasapi.folder import Folder
from canvasapi.module import Module
from canvasapi.page import Page

from .util import parse_datetime

logger = logging.getLogger(__name__)

type ConfigDict = dict[str, Any]
"""A course configuration dictionary."""

type ModuleItemConfig = dict[str, Any]
"""A module item configuration dictionary."""

type ModuleAssignmentOverrideConfig = dict[str, Any]
"""A module assignment override configuration dictionary."""


def normalize_html(html: str) -> str:
    """Normalize HTML for comparison.

    Args:
        html: HTML text.

    Returns:
        Prettified HTML text.

    """
    soup = BeautifulSoup(html, "lxml")

    return soup.prettify()


def html_equiv(a: str, b: str) -> bool:
    """Return true when two HTML strings normalize to the same text.

    Args:
        a: First HTML string.
        b: Second HTML string.

    Returns:
        True when the normalized HTML strings are equal.

    """
    return normalize_html(a) == normalize_html(b)


class CanvasCourse:
    """Thin Canvas course wrapper with local API workarounds.

    Attributes:
        config: Canvas sync configuration.
        root: Root path of the course content.
    """

    config: ConfigDict
    root: Path
    _folders: list[Folder] | None = None

    def __init__(
        self,
        config_path: Path,
        root: Path | None = None,
        api_key: str | None = None,
    ) -> None:
        """Initialize a Canvas course wrapper from a config file.

        Args:
            config_path: Path to the CanvasSync YAML configuration file.
            root: Optional course content root. Defaults to the config file's
              parent directory.
            api_key: Optional API key override.

        """
        with config_path.open("r", encoding="utf8") as f:
            self.config = cast(ConfigDict, yaml.safe_load(f))

        self._api_key = api_key

        if root is None:
            self.root = config_path.parent
        else:
            self.root = root

    @property
    def api_url(self) -> str:
        """Canvas API URL."""
        return cast(str, self.config["api_url"])

    @property
    def api_key(self) -> str:
        """Canvas API key."""
        if self._api_key is not None:
            return self._api_key

        return cast(str, self.config["api_key"])

    @property
    def course_sis(self) -> str | None:
        """Course SIS."""
        return cast(str | None, self.config.get("course_sis"))

    @property
    def course_id(self) -> int | str | None:
        """Canvas course ID."""
        return cast(int | str | None, self.config.get("course_id"))

    @cached_property
    def canvas(self) -> Canvas:
        """Canvas API object.

        Returns:
            The Canvas client for the configured API URL and key.

        """
        return Canvas(self.api_url, self.api_key)

    @cached_property
    def course(self) -> Course:
        """Canvas course.

        Returns:
            The course named by ``course_id`` or ``course_sis``.

        Raises:
            ValueError: If the configuration defines neither ``course_sis``
              nor ``course_id``.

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
        """Find a Canvas assignment by name.

        Args:
            name: Assignment name to search for.

        Returns:
            The matching assignment, or ``None`` when no assignment has that
            name.

        """
        assignments = self.course.get_assignments()

        for assignment in assignments:
            if assignment.name == name:
                return assignment

        return None

    @cached_property
    def course_sections(self) -> list[Any]:
        """Canvas course sections.

        Returns:
            All sections of the course.

        """
        return list(self.course.get_sections())

    def resolve_section_id(self, name: str) -> int:
        """Resolve a Canvas course section name to its ID.

        Args:
            name: Section name to resolve.

        Returns:
            Canvas course section ID.

        Raises:
            ValueError: If no section or multiple sections match ``name``.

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
        """Return a Canvas course section name for an ID.

        Args:
            section_id: Canvas course section ID.

        Returns:
            Section name, or ``None`` when the section is unknown.

        """
        for section in self.course_sections:
            if str(section.id) == str(section_id):
                return cast(str, section.name)

        return None

    def get_folder(self, folderpath: str) -> Folder | None:
        """Find a Canvas course folder by path.

        Args:
            folderpath: Folder path relative to the course files root.

        Returns:
            The matching folder, or ``None`` when no folder has that path.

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
        """Find a Canvas course file by filename and optional folder.

        Args:
            filename: File name to search for.
            parent_folder_path: Optional folder path relative to the course
              files root.

        Returns:
            The matching file, or ``None`` when no file matches.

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
            filepath: Path to file.
            check_contents: Always check file contents.

        Returns:
            Flag indicating if file was uploaded and File object.

        Raises:
            FileNotFoundError: The source file does not exist.
            ValueError: Canvas did not accept the upload.

        """
        if not filepath.exists():
            raise FileNotFoundError(f"File '{filepath:}' does not exist")

        parent_folder_path: str = str(filepath.relative_to(self.root).parent)
        file: File | None = self.get_file(
            filepath.name, parent_folder_path=parent_folder_path
        )

        if file is not None:
            if check_contents:
                logger.debug("Getting file contents")
                old_contents = file.get_contents(binary=True)

                with filepath.open("rb") as f:
                    new_contents = f.read()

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

        logger.debug("Uploading '%s'", str(filepath))
        success, response = self.course.upload(
            filepath, parent_folder_path=parent_folder_path
        )
        if success:
            if (
                self._folders is not None
                and self.get_folder(parent_folder_path) is None
            ):
                self._folders = None

            return True, self.canvas.get_file(response["id"])

        raise ValueError(f"Could not upload {filepath:}")

    def sync_file_visibility(self, file: File, item: ModuleItemConfig) -> None:
        """Synchronize Canvas file visibility from item published state.

        Args:
            file: Canvas file object to update.
            item: Module item configuration containing visibility fields.

        """
        published = item.get("published", False)
        attrs: dict[str, Any] = {"hidden": not published}

        for date_attr in ["unlock_at", "lock_at"]:
            if date_attr in item:
                attrs[date_attr] = parse_datetime(item[date_attr]).isoformat()

        if "locked" in item:
            attrs["locked"] = item["locked"]
        elif published:
            attrs["locked"] = False

        file.update(**attrs)

    def get_page(self, id_or_url: str) -> Page:
        """Get a Canvas page by ID or URL slug.

        Args:
            id_or_url: Canvas page ID or URL slug.

        Returns:
            Canvas page object.

        """
        return self.course.get_page(id_or_url)

    def get_page_by_title(self, title: str) -> Page | None:
        """Find a Canvas page by title.

        Args:
            title: Page title to search for.

        Returns:
            The matching page, or ``None`` when no page matches.

        Raises:
            ValueError: If multiple pages match ``title``.

        """
        pages = list(self.course.get_pages(search_term=title))
        if len(pages) == 0:
            return None
        elif len(pages) == 1:
            return self.get_page(pages[0].page_id)
        else:
            raise ValueError(f"Multiple pages match '{title:}'")

    def update_page_by_title(self, title: str, html: str) -> Page:
        """Create or update a Canvas page by title.

        Args:
            title: Page title.
            html: Canvas page body HTML.

        Returns:
            Created or updated Canvas page object.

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

    @property
    def canvas_requester(self) -> Any:
        """Return the private canvasapi requester for the course.

        canvasapi does not expose every Canvas endpoint CanvasSync needs. Keep
        private requester access centralized so endpoint helpers do not each
        duplicate this workaround.

        Returns:
            The canvasapi requester attached to the course object.

        """
        return self.course._requester

    def canvas_request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        """Make a raw Canvas API request through canvasapi's session.

        Propagates ``requests.HTTPError`` from ``raise_for_status()`` when
        Canvas returns an error status.

        Args:
            method: HTTP method.
            path: Canvas API path relative to the API base URL.
            **kwargs: Extra request keyword arguments.

        Returns:
            Raw response object returned by the underlying requests session.

        """
        requester = self.canvas_requester
        url = f"{requester.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {requester.access_token}",
            "User-Agent": f"python-canvasapi/{canvasapi_version}",
        }
        if kwargs.get("json") is not None:
            headers["Content-Type"] = "application/json"

        extra_headers = kwargs.pop("headers", None)
        if extra_headers is not None:
            headers.update(cast(dict[str, str], extra_headers))

        response = requester._session.request(
            method,
            url,
            headers=headers,
            **kwargs,
        )
        response.raise_for_status()

        return response

    def canvas_get(
        self,
        path: str,
        **params: Any,
    ) -> Any:
        """Make a raw GET request to the Canvas API.

        Propagates ``requests.HTTPError`` from ``canvas_request`` when Canvas
        returns an error status.

        Args:
            path: Canvas API path relative to the API base URL.
            **params: Query parameters for the request.

        Returns:
            Raw response object returned by the underlying requests session.

        """
        return self.canvas_request(
            "GET",
            path,
            params=params,
        )

    def canvas_put(
        self,
        path: str,
        json: Any = None,
    ) -> Any:
        """Make a raw PUT request to the Canvas API.

        Propagates ``requests.HTTPError`` from ``canvas_request`` when Canvas
        returns an error status.

        Args:
            path: Canvas API path relative to the API base URL.
            json: JSON-serializable request body.

        Returns:
            Raw response object returned by the underlying requests session.

        """
        return self.canvas_request(
            "PUT",
            path,
            json=json,
        )

    def module_assignment_overrides_path(self, course_module: Module) -> str:
        """Return the Canvas path for module assignment overrides.

        Args:
            course_module: Canvas module object.

        Returns:
            Canvas API path for the module assignment overrides endpoint.

        """
        return (
            f"courses/{course_module.course_id}/modules/"
            f"{course_module.id}/assignment_overrides"
        )

    def get_module_assignment_overrides(
        self, course_module: Module
    ) -> list[ModuleAssignmentOverrideConfig]:
        """Get assignment overrides for a Canvas module.

        Propagates ``requests.HTTPError`` from ``canvas_request`` when Canvas
        returns an error status.

        Args:
            course_module: Canvas module object.

        Returns:
            Assignment override dictionaries returned by Canvas.

        """
        response = self.canvas_get(
            self.module_assignment_overrides_path(course_module),
            per_page=100,
        )

        return cast(list[ModuleAssignmentOverrideConfig], response.json())

    def update_module_assignment_overrides(
        self,
        course_module: Module,
        overrides: list[ModuleAssignmentOverrideConfig],
    ) -> None:
        """Replace assignment overrides for a Canvas module.

        Propagates ``requests.HTTPError`` from ``canvas_request`` when Canvas
        returns an error status.

        Args:
            course_module: Canvas module object.
            overrides: Assignment override dictionaries to send to Canvas.

        """
        self.canvas_put(
            self.module_assignment_overrides_path(course_module),
            json={"overrides": overrides},
        )
