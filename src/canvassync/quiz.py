"""Synchronize classic Canvas quizzes from module item configuration."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml
from bs4 import BeautifulSoup
from canvasapi.quiz import Quiz

from .course import edit_canvas_object, is_preview, report_change
from .markdown import render_markdown_contents, render_template
from .util import format_canvas_datetime

if TYPE_CHECKING:
    from .sync import CanvasSync

logger = logging.getLogger(__name__)

type ConfigDict = dict[str, Any]
"""Generic YAML-backed configuration dictionary."""

type ModuleItemConfig = dict[str, Any]
"""Configuration for one module item from the course configuration."""

type QuizConfig = dict[str, Any]
"""Configuration loaded from a classic quiz YAML specification."""

type QuizQuestionConfig = dict[str, Any]
"""Configuration for one quiz question from a quiz specification."""

type QuizAvailabilityConfig = dict[str, Any]
"""Configuration for one quiz availability override."""

YAML_SUFFIXES = {".yaml", ".yml"}
"""File suffixes recognized as YAML documents."""

QUIZ_SETTING_KEYS = [
    "title",
    "description",
    "quiz_type",
    "assignment_group_id",
    "time_limit",
    "shuffle_answers",
    "hide_results",
    "show_correct_answers",
    "show_correct_answers_last_attempt",
    "show_correct_answers_at",
    "hide_correct_answers_at",
    "allowed_attempts",
    "scoring_policy",
    "one_question_at_a_time",
    "cant_go_back",
    "access_code",
    "ip_filter",
    "due_at",
    "lock_at",
    "unlock_at",
    "published",
    "one_time_results",
    "only_visible_to_overrides",
]

QUIZ_DATETIME_KEYS = {
    "show_correct_answers_at",
    "hide_correct_answers_at",
    "due_at",
    "lock_at",
    "unlock_at",
}

QUIZ_QUESTION_TYPES = {
    "multiple_choice": "multiple_choice_question",
    "multiple_choice_question": "multiple_choice_question",
    "true_false": "true_false_question",
    "true_false_question": "true_false_question",
    "short_answer": "short_answer_question",
    "short_answer_question": "short_answer_question",
    "essay": "essay_question",
    "essay_question": "essay_question",
    "text_only": "text_only_question",
    "text_only_question": "text_only_question",
}


def get_quiz(sync_obj: CanvasSync, title: str) -> Quiz | None:
    """Find a classic Canvas quiz by title.

    Args:
        sync_obj: Synchronization object with Canvas course access.
        title: Quiz title to search for.

    Returns:
        The matching quiz, or ``None`` when no quiz has that title.

    """
    if sync_obj.dry_run and title in sync_obj._preview_quizzes:
        return sync_obj._preview_quizzes[title]

    quizzes = sync_obj.course.get_quizzes()

    for quiz in quizzes:
        if quiz.title == title:
            return quiz

    return None


def resolve_section_sis_id(sync_obj: CanvasSync, sis_id: str) -> int:
    """Resolve a Canvas course section SIS ID to its Canvas ID.

    Args:
        sync_obj: Synchronization object with cached course sections.
        sis_id: Section SIS ID to resolve.

    Returns:
        The Canvas course section ID.

    Raises:
        ValueError: If no section or multiple sections match ``sis_id``.

    """
    matches = [
        section
        for section in sync_obj.course_sections
        if getattr(section, "sis_section_id", None) == sis_id
    ]

    if len(matches) == 1:
        return cast(int, matches[0].id)

    if len(matches) == 0:
        raise ValueError(f"Cannot find Canvas section SIS ID '{sis_id}'")

    raise ValueError(f"Multiple Canvas sections have SIS ID '{sis_id}'")


def quiz_source_path(
    sync_obj: CanvasSync, item: ModuleItemConfig
) -> Path | None:
    """Return the quiz spec path for an item, if it names one.

    Args:
        sync_obj: Synchronization object with the course root path.
        item: Module item configuration containing a ``quiz`` value.

    Returns:
        The quiz specification path relative to the course root, or ``None``
        when the quiz value is a title rather than a YAML path.

    Raises:
        FileNotFoundError: If the item names a YAML spec that does not exist.

    """
    path = Path(cast(str, item["quiz"]))

    if path.suffix not in YAML_SUFFIXES:
        return None

    full_path = sync_obj.root / path
    if not full_path.exists():
        raise FileNotFoundError(f"Quiz spec '{full_path:}' does not exist")

    return path


def load_quiz_config(
    sync_obj: CanvasSync, item: ModuleItemConfig, source_path: Path
) -> QuizConfig:
    """Load a classic quiz specification from YAML.

    Args:
        sync_obj: Synchronization object with the course root path.
        item: Module item configuration used for default values.
        source_path: Quiz specification path relative to the course root.

    Returns:
        The loaded quiz configuration.

    Raises:
        ValueError: If the YAML document is not a mapping.

    """
    with (sync_obj.root / source_path).open("r", encoding="utf8") as f:
        loaded = yaml.safe_load(f)

    if not isinstance(loaded, dict):
        raise ValueError(  # noqa: TRY004 - invalid YAML content is a value error
            f"Quiz spec '{source_path:}' must be a YAML map"
        )

    quiz_config = cast(QuizConfig, loaded)
    quiz_config.setdefault("title", item["title"])

    return quiz_config


def render_quiz_markdown(
    sync_obj: CanvasSync,
    value: Any,
    source_path: Path,
    template_vars: ConfigDict | None = None,
) -> str:
    """Render a Markdown string from a quiz YAML field.

    Args:
        sync_obj: Synchronization object used for rendering context.
        value: Source field value to render.
        source_path: Path used to resolve relative Markdown references.
        template_vars: Optional template variables for Markdown rendering.

    Returns:
        Rendered HTML suitable for Canvas quiz fields.

    """
    return render_markdown_contents(
        sync_obj,
        "" if value is None else str(value),
        source_path,
        template_vars=template_vars,
    )


def render_quiz_comment(
    sync_obj: CanvasSync,
    value: Any,
    template_vars: ConfigDict | None = None,
) -> str:
    """Render a plain-text quiz comment field.

    Canvas classic quiz generic correct and incorrect comments treat submitted
    values as text, so Markdown-rendered HTML would be shown literally in
    Canvas. This still applies Jinja templating so comments can use the same
    variables as prompts and descriptions.

    Args:
        sync_obj: Synchronization object used for template rendering.
        value: Source comment value to render.
        template_vars: Optional template variables.

    Returns:
        Rendered plain text for a Canvas quiz comment field.

    """
    return render_template(
        sync_obj,
        "" if value is None else str(value),
        template_vars=template_vars,
    )


def render_quiz_answer_text(
    sync_obj: CanvasSync,
    value: Any,
    source_path: Path,
    template_vars: ConfigDict | None = None,
) -> str:
    """Render Markdown as plain text for a displayed quiz answer.

    Canvas classic quiz answer choices escape HTML. Render Markdown first, then
    extract its text so inline code keeps its content and spacing without
    exposing Markdown delimiters or HTML tags.

    Args:
        sync_obj: Synchronization object used for rendering context.
        value: Source answer text to render.
        source_path: Path used to resolve relative Markdown references.
        template_vars: Optional template variables for Markdown rendering.

    Returns:
        Rendered plain text suitable for a Canvas answer field.

    """
    rendered_html = render_quiz_markdown(
        sync_obj,
        value,
        source_path,
        template_vars=template_vars,
    )
    soup = BeautifulSoup(rendered_html, "lxml")
    root = soup.body if soup.body is not None else soup

    return root.get_text().strip()


def quiz_attrs(
    sync_obj: CanvasSync,
    item: ModuleItemConfig,
    quiz_config: QuizConfig,
    source_path: Path,
) -> ConfigDict:
    """Convert a quiz spec into Canvas quiz attributes.

    Args:
        sync_obj: Synchronization object used for rendering Markdown fields.
        item: Module item configuration.
        quiz_config: Loaded quiz configuration.
        source_path: Quiz specification path relative to the course root.

    Returns:
        Canvas quiz attribute payload.

    """
    attrs: ConfigDict = {}

    for key in QUIZ_SETTING_KEYS:
        if key not in quiz_config:
            continue

        value = quiz_config[key]
        if key == "description":
            value = render_quiz_markdown(
                sync_obj,
                value,
                source_path,
                template_vars=item.get("vars"),
            )
        elif key in QUIZ_DATETIME_KEYS:
            value = format_canvas_datetime(value)

        attrs[key] = value

    attrs.setdefault("title", item["title"])
    attrs.setdefault("published", item.get("published", False))

    return attrs


def quiz_question_name(
    sync_obj: CanvasSync, question: QuizQuestionConfig, position: int
) -> str:
    """Return a stable Canvas question name for a source question.

    Args:
        sync_obj: Synchronization object for API compatibility.
        question: Quiz question configuration.
        position: One-based question position.

    Returns:
        The configured question ID or name, falling back to its position.

    """
    name = question.get("id", question.get("name"))
    if name is None:
        name = f"question-{position}"

    return str(name)


def quiz_feedback_attrs(
    sync_obj: CanvasSync,
    feedback: Any,
    source_path: Path,
    template_vars: ConfigDict | None = None,
) -> ConfigDict:
    """Convert source feedback into Canvas question comment fields.

    Args:
        sync_obj: Synchronization object used for Markdown rendering.
        feedback: Feedback value from the question configuration.
        source_path: Path used to resolve relative Markdown references.
        template_vars: Optional template variables for Markdown rendering.

    Returns:
        Canvas comment attributes for the question.

    Raises:
        ValueError: If feedback is neither a string nor a mapping.

    """
    if feedback is None:
        return {}

    if isinstance(feedback, str):
        feedback = {"neutral": feedback}

    if not isinstance(feedback, dict):
        raise ValueError(  # noqa: TRY004 - invalid YAML content is a value error
            "quiz question feedback must be a string or map"
        )

    attrs: ConfigDict = {}
    feedback_keys = {
        "correct": "correct_comments",
        "incorrect": "incorrect_comments",
        "neutral": "neutral_comments",
    }
    for source_key, canvas_key in feedback_keys.items():
        if source_key in feedback:
            if source_key in {"correct", "incorrect"}:
                attrs[canvas_key] = render_quiz_comment(
                    sync_obj,
                    feedback[source_key],
                    template_vars=template_vars,
                )
            else:
                attrs[canvas_key] = render_quiz_markdown(
                    sync_obj,
                    feedback[source_key],
                    source_path,
                    template_vars=template_vars,
                )

    return attrs


def quiz_answer_payload(
    sync_obj: CanvasSync,
    answer: Any,
    question_type: str,
    source_path: Path,
    template_vars: ConfigDict | None = None,
) -> ConfigDict:
    """Convert one source answer into a Canvas answer payload.

    Args:
        sync_obj: Synchronization object used for Markdown rendering.
        answer: Answer configuration or literal answer text.
        question_type: Canvas question type for the containing question.
        source_path: Path used to resolve relative Markdown references.
        template_vars: Optional template variables for Markdown rendering.

    Returns:
        Canvas answer payload.

    Raises:
        ValueError: If the answer does not define answer text.

    """
    default_correct = question_type == "short_answer_question"

    if isinstance(answer, dict):
        text = answer.get("text", answer.get("answer_text"))
        correct = answer.get("correct", default_correct)
        weight = answer.get("weight")
        comments = answer.get(
            "feedback",
            answer.get("comments", answer.get("answer_comments")),
        )
    else:
        text = answer
        correct = default_correct
        weight = None
        comments = None

    if text is None:
        raise ValueError("quiz answers must define text")

    if weight is None:
        weight = 100 if correct else 0

    answer_text = str(text)
    if question_type == "multiple_choice_question":
        answer_text = render_quiz_answer_text(
            sync_obj,
            text,
            source_path,
            template_vars=template_vars,
        )

    payload: ConfigDict = {
        "answer_text": answer_text,
        "answer_weight": int(weight),
    }

    if comments is not None:
        payload["answer_comments"] = render_quiz_markdown(
            sync_obj,
            comments,
            source_path,
            template_vars=template_vars,
        )

    return payload


def quiz_question_answers(
    sync_obj: CanvasSync,
    question: QuizQuestionConfig,
    question_type: str,
    source_path: Path,
    template_vars: ConfigDict | None = None,
) -> list[ConfigDict] | None:
    """Return Canvas answer payloads for a source question.

    Args:
        sync_obj: Synchronization object used for Markdown rendering.
        question: Quiz question configuration.
        question_type: Canvas question type for the question.
        source_path: Path used to resolve relative Markdown references.
        template_vars: Optional template variables for Markdown rendering.

    Returns:
        Canvas answer payloads, or ``None`` for question types without answers.

    Raises:
        ValueError: If the source answers value is not a list.

    """
    answers = question.get("answers")

    if (
        answers is None
        and question_type == "true_false_question"
        and "answer" in question
    ):
        true_is_correct = bool(question["answer"])
        answers = [
            {"text": "True", "correct": true_is_correct},
            {"text": "False", "correct": not true_is_correct},
        ]

    if answers is None:
        return None

    if not isinstance(answers, list):
        raise ValueError(  # noqa: TRY004 - invalid YAML content is a value error
            "quiz question answers must be a list"
        )

    return [
        quiz_answer_payload(
            sync_obj,
            answer,
            question_type,
            source_path,
            template_vars=template_vars,
        )
        for answer in answers
    ]


def quiz_question_payload(
    sync_obj: CanvasSync,
    question: QuizQuestionConfig,
    position: int,
    quiz_config: QuizConfig,
    source_path: Path,
    template_vars: ConfigDict | None = None,
) -> ConfigDict:
    """Convert one source question into a Canvas question payload.

    Args:
        sync_obj: Synchronization object used for Markdown rendering.
        question: Quiz question configuration.
        position: One-based question position.
        quiz_config: Loaded quiz configuration.
        source_path: Path used to resolve relative Markdown references.
        template_vars: Optional template variables for Markdown rendering.

    Returns:
        Canvas question payload.

    Raises:
        ValueError: If the source question type is unsupported.

    """
    question_name = quiz_question_name(sync_obj, question, position)
    source_type = str(question.get("type", "multiple_choice"))

    if source_type not in QUIZ_QUESTION_TYPES:
        raise ValueError(f"Unsupported quiz question type '{source_type:}'")

    question_type = QUIZ_QUESTION_TYPES[source_type]
    question_text = question.get("prompt", question.get("text", ""))
    points = question.get("points", question.get("points_possible", 0))

    payload: ConfigDict = {
        "question_name": question_name,
        "question_text": render_quiz_markdown(
            sync_obj,
            question_text,
            source_path,
            template_vars=template_vars,
        ),
        "question_type": question_type,
        "position": position,
        "points_possible": points,
    }
    payload.update(
        quiz_feedback_attrs(
            sync_obj,
            question.get("feedback"),
            source_path,
            template_vars=template_vars,
        )
    )

    answers = quiz_question_answers(
        sync_obj,
        question,
        question_type,
        source_path,
        template_vars=template_vars,
    )
    if answers is not None:
        payload["answers"] = answers

    return payload


def warn_quiz_points_mismatch(
    sync_obj: CanvasSync, quiz_config: QuizConfig
) -> None:
    """Warn when declared quiz points differ from question points.

    Args:
        sync_obj: Synchronization object for API compatibility.
        quiz_config: Loaded quiz configuration.

    """
    if "points_possible" not in quiz_config:
        return

    try:
        expected = float(quiz_config["points_possible"])
        questions = cast(
            list[QuizQuestionConfig],
            quiz_config.get("questions") or [],
        )
        actual = sum(
            (
                float(
                    cast(
                        Any,
                        question.get(
                            "points",
                            question.get("points_possible", 0),
                        ),
                    )
                )
                for question in questions
            ),
            0.0,
        )
    except (TypeError, ValueError):
        return

    if expected != actual:
        logger.warning(
            "Quiz '%s' declares points_possible=%s but questions total %s",
            quiz_config.get("title", ""),
            quiz_config["points_possible"],
            actual,
        )


def can_sync_quiz_questions(
    sync_obj: CanvasSync, quiz: Quiz, created: bool
) -> bool:
    """Return whether it is safe to rewrite quiz questions.

    Args:
        sync_obj: Synchronization object for API compatibility.
        quiz: Canvas quiz to inspect.
        created: Whether the quiz was created during this sync.

    Returns:
        ``True`` if question synchronization should proceed.

    """
    if created:
        return True

    if getattr(quiz, "published", False):
        logger.warning(
            "Skipping question sync for published quiz '%s'",
            quiz.title,
        )
        return False

    if not getattr(quiz, "unpublishable", True):
        logger.warning(
            "Skipping question sync for quiz '%s' with submissions",
            quiz.title,
        )
        return False

    return True


def sync_quiz_questions(
    sync_obj: CanvasSync,
    quiz: Quiz,
    item: ModuleItemConfig,
    quiz_config: QuizConfig,
    source_path: Path,
) -> None:
    """Synchronize questions for an unpublished classic quiz.

    Args:
        sync_obj: Synchronization object used for Markdown rendering.
        quiz: Canvas quiz whose questions should be synchronized.
        item: Module item configuration.
        quiz_config: Loaded quiz configuration.
        source_path: Quiz specification path relative to the course root.

    Raises:
        ValueError: If two source questions produce the same question name.

    """
    questions = cast(
        list[QuizQuestionConfig],
        quiz_config.get("questions") or [],
    )
    desired = [
        quiz_question_payload(
            sync_obj,
            question,
            idx + 1,
            quiz_config,
            source_path,
            template_vars=item.get("vars"),
        )
        for idx, question in enumerate(questions)
    ]

    names = [str(question["question_name"]) for question in desired]
    if len(set(names)) != len(names):
        raise ValueError(
            f"Quiz '{quiz_config['title']:}' has duplicate question ids"
        )

    current_questions = [] if is_preview(quiz) else list(quiz.get_questions())
    current_by_name = {
        str(question.question_name): question for question in current_questions
    }

    for question in desired:
        current = current_by_name.get(str(question["question_name"]))
        if current is None:
            if sync_obj.dry_run:
                report_change(
                    f"create question '{question['question_name']}' "
                    f"for quiz '{quiz.title}'"
                )
            else:
                quiz.create_question(question=question)
        else:
            edit_canvas_object(current, "question", question, sync_obj.dry_run)

    desired_names = set(names)
    for question in current_questions:
        if str(question.question_name) not in desired_names:
            sync_obj.delete_canvas_object(question)


def assignment_override_value(
    sync_obj: CanvasSync, override: Any, key: str
) -> Any:
    """Read an override field from either a dict or Canvas object.

    Args:
        sync_obj: Synchronization object for API compatibility.
        override: Canvas override object or override dictionary.
        key: Field name to read.

    Returns:
        The field value, or ``None`` when it is absent.

    """
    if isinstance(override, dict):
        return override.get(key)

    return getattr(override, key, None)


def assignment_override_key(
    sync_obj: CanvasSync, override: Any
) -> tuple[str, str | tuple[str, ...]] | None:
    """Return a stable matching key for an assignment override.

    Args:
        sync_obj: Synchronization object used to read override fields.
        override: Canvas override object or override dictionary.

    Returns:
        A tuple identifying the override target, or ``None`` when the override
        does not target a section, group, or student set.

    """
    course_section_id = assignment_override_value(
        sync_obj, override, "course_section_id"
    )
    if course_section_id is not None:
        return ("section", str(course_section_id))

    group_id = assignment_override_value(sync_obj, override, "group_id")
    if group_id is not None:
        return ("group", str(group_id))

    student_ids = assignment_override_value(sync_obj, override, "student_ids")
    if student_ids is not None:
        return (
            "students",
            tuple(sorted(str(student_id) for student_id in student_ids)),
        )

    return None


def normalize_quiz_availability_override(
    sync_obj: CanvasSync, override: QuizAvailabilityConfig
) -> ConfigDict:
    """Convert quiz availability config into an assignment override.

    Args:
        sync_obj: Synchronization object used to resolve sections.
        override: Quiz availability override configuration.

    Returns:
        Canvas assignment override payload.

    Raises:
        ValueError: If the override does not define exactly one target.

    """
    normalized: ConfigDict = {}

    if "section" in override:
        normalized["course_section_id"] = sync_obj.resolve_section_id(
            override["section"]
        )
    elif "section_sis_id" in override:
        normalized["course_section_id"] = resolve_section_sis_id(
            sync_obj, override["section_sis_id"]
        )
    elif "sis_section_id" in override:
        normalized["course_section_id"] = resolve_section_sis_id(
            sync_obj, override["sis_section_id"]
        )
    elif "course_section_id" in override:
        normalized["course_section_id"] = override["course_section_id"]

    if "student_ids" in override:
        normalized["student_ids"] = override["student_ids"]

    if "group_id" in override:
        normalized["group_id"] = override["group_id"]

    for date_attr in ["unlock_at", "due_at", "lock_at"]:
        if date_attr in override:
            normalized[date_attr] = format_canvas_datetime(override[date_attr])

    if "title" in override:
        normalized["title"] = override["title"]
    else:
        normalized["title"] = sync_obj.module_assignment_override_title(
            normalized
        )

    targets = [
        key
        for key in ["course_section_id", "student_ids", "group_id"]
        if key in normalized
    ]
    if len(targets) != 1:
        raise ValueError(
            "quiz availability entries must define exactly one of "
            "section, section_sis_id, course_section_id, student_ids, "
            "or group_id"
        )

    return normalized


def sync_quiz_assignment_overrides(
    sync_obj: CanvasSync, quiz: Quiz, quiz_config: QuizConfig
) -> None:
    """Synchronize quiz availability as assignment overrides.

    Args:
        sync_obj: Synchronization object with Canvas course access.
        quiz: Canvas quiz whose assignment overrides should be synchronized.
        quiz_config: Loaded quiz configuration.

    """
    if "availability" not in quiz_config:
        return

    assignment_id = getattr(quiz, "assignment_id", None)
    if assignment_id is None:
        logger.warning(
            "Skipping availability for quiz '%s' without assignment_id",
            quiz.title,
        )
        return

    assignment = (
        None
        if is_preview(quiz)
        else sync_obj.course.get_assignment(assignment_id)
    )
    availability = quiz_config.get("availability") or []
    desired = [
        normalize_quiz_availability_override(sync_obj, override)
        for override in cast(
            list[QuizAvailabilityConfig],
            availability,
        )
    ]
    current = [] if assignment is None else list(assignment.get_overrides())
    current_by_key = {
        key: override
        for override in current
        if (key := assignment_override_key(sync_obj, override)) is not None
    }
    desired_keys = {
        key
        for override in desired
        if (key := assignment_override_key(sync_obj, override)) is not None
    }

    for override in desired:
        key = assignment_override_key(sync_obj, override)
        current_override = current_by_key.get(key) if key is not None else None
        if current_override is None:
            if sync_obj.dry_run:
                report_change(
                    f"create availability override '{override['title']}' "
                    f"for quiz '{quiz.title}'"
                )
            else:
                assert assignment is not None
                assignment.create_override(assignment_override=override)
        else:
            edit_canvas_object(
                current_override,
                "assignment_override",
                override,
                sync_obj.dry_run,
            )

    for override in current:
        key = assignment_override_key(sync_obj, override)
        if key is not None and key not in desired_keys:
            sync_obj.delete_canvas_object(override)


def sync_quiz_spec_item(
    sync_obj: CanvasSync, item: ModuleItemConfig, source_path: Path
) -> Quiz:
    """Create or update a classic quiz from a YAML spec.

    An invalid specification raises `ValueError` from the helpers that load it.

    Args:
        sync_obj: Synchronization object with Canvas course access.
        item: Module item configuration.
        source_path: Quiz specification path relative to the course root.

    Returns:
        The synchronized Canvas quiz.

    """
    quiz_config = load_quiz_config(sync_obj, item, source_path)
    attrs = quiz_attrs(sync_obj, item, quiz_config, source_path)
    final_published = bool(attrs.pop("published"))
    title = cast(str, attrs["title"])

    quiz = get_quiz(sync_obj, title)
    created = quiz is None

    if quiz is None:
        logger.debug("Creating classic quiz '%s'", title)
        create_attrs = {**attrs, "published": False}
        if sync_obj.dry_run:
            report_change(f"create classic quiz '{title}'")
            quiz = sync_obj.preview_object(
                Quiz, {**create_attrs, "unpublishable": True}
            )
            if attrs.get("quiz_type", "assignment") in (
                "assignment",
                "graded_survey",
            ):
                quiz.assignment_id = quiz.id
        else:
            quiz = sync_obj.course.create_quiz(create_attrs)
    else:
        update_attrs = dict(attrs)
        if final_published is False and getattr(quiz, "published", False):
            if getattr(quiz, "unpublishable", True):
                update_attrs["published"] = False
            else:
                logger.warning(
                    "Cannot unpublish quiz '%s' with submissions",
                    quiz.title,
                )

        quiz = edit_canvas_object(quiz, "quiz", update_attrs, sync_obj.dry_run)

    warn_quiz_points_mismatch(sync_obj, quiz_config)
    if can_sync_quiz_questions(sync_obj, quiz, created):
        sync_quiz_questions(sync_obj, quiz, item, quiz_config, source_path)
        if not sync_obj.dry_run:
            quiz = sync_obj.course.get_quiz(quiz.id)

    sync_quiz_assignment_overrides(sync_obj, quiz, quiz_config)

    if (
        final_published is False
        and getattr(quiz, "published", False)
        and not getattr(quiz, "unpublishable", True)
    ):
        logger.warning(
            "Leaving quiz '%s' published because it has submissions",
            quiz.title,
        )
    elif bool(getattr(quiz, "published", False)) != final_published:
        quiz = edit_canvas_object(
            quiz, "quiz", {"published": final_published}, sync_obj.dry_run
        )

    if sync_obj.dry_run:
        sync_obj._preview_quizzes[title] = quiz

    return quiz


def sync_quiz_title_item(sync_obj: CanvasSync, item: ModuleItemConfig) -> Quiz:
    """Find or create a classic Canvas quiz by title.

    Args:
        sync_obj: Synchronization object with Canvas course access.
        item: Module item configuration whose ``quiz`` value is the title.

    Returns:
        The existing or newly created Canvas quiz.

    """
    title = cast(str, item["quiz"])
    quiz = get_quiz(sync_obj, title)

    if quiz is not None:
        return quiz

    logger.debug("Creating classic quiz '%s'", title)
    if sync_obj.dry_run:
        report_change(f"create classic quiz '{title}'")
        quiz = sync_obj.preview_object(Quiz, {"title": title})
        sync_obj._preview_quizzes[title] = quiz
        return quiz
    return sync_obj.course.create_quiz({"title": title})


def sync_quiz_item(sync_obj: CanvasSync, item: ModuleItemConfig) -> Quiz:
    """Synchronize a classic Canvas quiz module item.

    A missing or invalid quiz specification raises `FileNotFoundError` or
    `ValueError` from the helpers that find and load it.

    Args:
        sync_obj: Synchronization object with Canvas course access.
        item: Module item configuration.

    Returns:
        The synchronized Canvas quiz.

    """
    source_path = quiz_source_path(sync_obj, item)
    if source_path is None:
        return sync_quiz_title_item(sync_obj, item)

    return sync_quiz_spec_item(sync_obj, item, source_path)
