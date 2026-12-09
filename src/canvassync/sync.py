"""Synchronize configured course content with Canvas."""

import logging
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

import dateutil.parser
from canvasapi.assignment import Assignment
from canvasapi.course import Course
from canvasapi.module import Module, ModuleItem
from canvasapi.page import Page
from rich import print

from .course import (
    CanvasCourse,
    ConfigDict,
    ModuleAssignmentOverrideConfig,
    edit_canvas_object,
    html_equiv,
    is_preview,
    report_change,
)
from .markdown import (
    TextSource,
    render_markdown,
)
from .quiz import sync_quiz_item
from .util import parse_datetime

logger = logging.getLogger(__name__)

type ModuleItemConfig = dict[str, Any]
"""A module item configuration dictionary."""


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
    items: list[ModuleItemConfig],
    indent: int = 0,
    force_sync: bool = False,
) -> list[ModuleItemConfig]:
    """Flatten nested module items.

    Each item gains an `indent` key that holds its nesting depth, and it loses
    its `items` key. The items are modified in place.

    Args:
        items: The module items, whose entries may nest further items under an
            `items` key.
        indent: The nesting depth of `items`.
        force_sync: Whether to include the subitems of items that set `sync` to
            false.

    Returns:
        The items and all their descendants in document order.
    """
    result: list[ModuleItemConfig] = []

    for item in items:
        flat_item = dict(item)
        flat_item["indent"] = indent

        subitems = []
        if "items" in flat_item:
            if force_sync or flat_item.get("sync", True):
                subitems = flatten_items(
                    flat_item["items"],
                    indent=indent + 1,
                    force_sync=force_sync,
                )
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
"""Canvas module item type."""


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


def get_page_publish_at(item: ModuleItemConfig) -> str | None:
    """Return the configured page publication schedule.

    Args:
        item: Page module item configuration dictionary.

    Returns:
        Scheduled publication date string, or ``None`` when no schedule is
        configured.

    """
    return cast(str | None, item.get("publish_at", item.get("unlock_at")))


class CanvasSync(CanvasCourse):
    """A course on Canvas and the configuration that describes it."""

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
                `sync` to false, and subitems of items that set it to false.
        """
        if self.dry_run:
            self._preview_files.clear()
            self._preview_pages.clear()
            self._preview_quizzes.clear()
            self._next_preview_id = -1

        self.sync_syllabus(self.course)

        course_modules = self.course.get_modules()

        for idx, module in enumerate(
            cast(list[ModuleItemConfig], self.config["modules"])
        ):
            if len(list(course_modules)) > idx:
                course_module = course_modules[idx]
            else:
                attrs = {"name": module["name"], "position": idx}
                if self.dry_run:
                    report_change(f"create module '{module['name']}'")
                    course_module = self.preview_object(Module, attrs)
                else:
                    course_module = self.course.create_module(module=attrs)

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

            html = render_markdown(self, Path(self.config["syllabus"]))

            if course.syllabus_body is None or not html_equiv(
                course.syllabus_body, html
            ):
                logger.debug("Updating course syllabus")
                if self.dry_run:
                    report_change("update course syllabus")
                else:
                    course.update(course={"syllabus_body": html})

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
                `sync` to false, and subitems of items that set it to false.
        """
        if pred is not None and not pred(course_module.name):
            return

        if status_callback is not None:
            status_callback(module["name"], None)

        logger.debug("Synchronizing module '%s'", module["name"])
        module_attrs = {"name": module["name"]}
        if force_sync or module.get("sync", True):
            module_attrs["published"] = module.get("published", False)
        edit_canvas_object(course_module, "module", module_attrs, self.dry_run)

        sync_date_attrs(
            module, course_module, "module", ["unlock_at"], self.dry_run
        )

        self.sync_module_assignment_overrides(module, course_module)

        if not force_sync and not module.get("sync", True):
            logger.debug(
                "Skipping module item sync for module '%s'", module["name"]
            )
            return

        # Get all course module items
        course_module_items = (
            []
            if is_preview(course_module)
            else list(course_module.get_module_items())
        )

        # Flatten module items
        module_items = flatten_items(
            cast(list[ModuleItemConfig], module.get("items", [])),
            force_sync=force_sync,
        )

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
                    self.delete_canvas_object(course_module_item)
                    if self.dry_run:
                        course_module_items.remove(course_module_item)
                    create = True
                elif self.dry_run:
                    course_module_items.remove(course_module_item)
                    course_module_items.insert(idx, course_module_item)

            if create:
                course_module_item = self.create_module_item(
                    course_module, item, idx
                )
                course_module_items.insert(idx, course_module_item)
                # Re-fetching module items reduces churn, but it is expensive,
                # so we suffer the temporary churn.
                # course_module_items = list(course_module.get_module_items())

        # Delete extra course items
        if not self.dry_run:
            course_module_items = list(course_module.get_module_items())

        for course_module_item in course_module_items[len(module_items) :]:
            logger.debug("Deleting extra item: %s", course_module_item)
            self.delete_canvas_object(course_module_item)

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
            html = render_markdown(
                self, get_page_source(item), template_vars=item.get("vars")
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
            quiz = sync_quiz_item(self, item)

            attrs["content_id"] = quiz.id
        else:
            raise ValueError(f"Can't create item type {the_type:}")

        if self.dry_run:
            report_change(f"create {the_type} module item '{title}'")
            course_item = self.preview_object(ModuleItem, attrs)
        else:
            course_item = course_module.create_module_item(module_item=attrs)

        # We must set the published flag after item creation
        edit_canvas_object(
            course_item,
            "module_item",
            {"published": item.get("published", False)},
            self.dry_run,
        )

        if the_type == "Page":
            self.sync_page_publish_at(page, item)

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
            html = render_markdown(
                self, get_page_source(item), template_vars=item.get("vars")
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
            quiz = sync_quiz_item(self, item)

            attrs["content_id"] = quiz.id
        else:
            raise ValueError(f"Can't handle item type {the_type:}")

        logger.debug("Updating %s '%s'", course_item.type, item["title"])

        # We can't unpublish a file
        if the_type != "File":
            attrs["published"] = item.get("published", False)

        edit_canvas_object(course_item, "module_item", attrs, self.dry_run)

        if the_type == "Page":
            self.sync_page_publish_at(page, item)

        return True

    def sync_page_publish_at(self, page: Page, item: ModuleItemConfig) -> Page:
        """Synchronize scheduled publication for a Canvas page item.

        Canvas pages use ``publish_at`` for scheduled publication. Canvas may
        clear that value when the containing module item publish state is
        updated, so configured schedules are always re-sent.

        Args:
            page: Canvas page object.
            item: Page module item configuration dictionary.

        Returns:
            Updated Canvas page object, or the original page when no schedule
            is configured.

        """
        if (publish_at_config := get_page_publish_at(item)) is not None:
            publish_at = parse_datetime(publish_at_config).isoformat()
            page = edit_canvas_object(
                page, "wiki_page", {"publish_at": publish_at}, self.dry_run
            )

        return page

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
            html = render_markdown(
                self, Path(item["description"]), template_vars=item.get("vars")
            )
        elif "description_contents" in item:
            html = render_markdown(
                self,
                cast(str, item["description_contents"]),
                template_vars=item.get("vars"),
            )
        else:
            html = None

        if html is not None and (
            assignment.description is None
            or not html_equiv(assignment.description, html)
        ):
            edit_canvas_object(
                assignment, "assignment", {"description": html}, self.dry_run
            )

        sync_date_attrs(
            item,
            assignment,
            "assignment",
            ["due_at", "lock_at", "unlock_at"],
            self.dry_run,
        )

        for attr in ["points_possible"]:
            if attr in item and getattr(assignment, attr, None) != item[attr]:
                edit_canvas_object(
                    assignment, "assignment", {attr: item[attr]}, self.dry_run
                )

        published = item.get("published", False)
        if getattr(assignment, "published", None) != published:
            edit_canvas_object(
                assignment,
                "assignment",
                {"published": published},
                self.dry_run,
            )

        return assignment


def sync_date_attrs(
    item: ModuleItemConfig,
    obj: Any,
    key: str,
    attrs: list[str],
    dry_run: bool = False,
) -> None:
    """Synchronize date attributes for a Canvas object.

    Args:
        item: Module item configuration dictionary.
        obj: Canvas object with date attributes.
        key: Canvas API payload key to pass to ``obj.edit``.
        attrs: List of date attribute names.
        dry_run: Report changes without writing to Canvas.

    """
    for date_attr in attrs:
        if date_attr in item:
            dt = parse_datetime(item[date_attr])
            current = getattr(obj, date_attr, None)

            if not current or dt != dateutil.parser.isoparse(current):
                edit_canvas_object(
                    obj, key, {date_attr: dt.isoformat()}, dry_run
                )
