"""Synchronize classic Canvas quizzes with their YAML specifications."""

import datetime
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import dateutil.parser
import tzlocal
import yaml
from canvasapi.course import Course
from canvasapi.quiz import Quiz

logger = logging.getLogger(__name__)

type ConfigDict = dict[str, Any]
"""A configuration dictionary."""

type ModuleItemConfig = dict[str, Any]
"""The configuration of one module item."""

type QuizConfig = dict[str, Any]
"""The specification of one quiz."""

type QuizQuestionConfig = dict[str, Any]
"""The specification of one quiz question."""

type QuizAvailabilityConfig = dict[str, Any]
"""The specification of one availability entry of a quiz."""

QUIZ_SPEC_SUFFIXES = {".yaml", ".yml"}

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


def format_canvas_datetime(value: Any) -> str | None:
    """Format a YAML datetime value for the Canvas API.

    Args:
        value: A date, a datetime, a string that parses as one, or None.

    Returns:
        An ISO 8601 string in the local time zone unless the value names one,
        or None if the value is None.
    """
    if value is None:
        return None

    if isinstance(value, datetime.datetime):
        dt = value
    elif isinstance(value, datetime.date):
        dt = datetime.datetime.combine(
            value,
            datetime.time(0, tzinfo=tzlocal.get_localzone()),
        )
    else:
        default_date = datetime.datetime.combine(
            datetime.datetime.now(),
            datetime.time(0, tzinfo=tzlocal.get_localzone()),
        )
        dt = dateutil.parser.parse(str(value), default=default_date)

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tzlocal.get_localzone())

    return dt.isoformat()


class QuizSyncMixin:
    """Classic quiz synchronization for `CanvasSync`.

    The mixin relies on the course, the root directory, and the section and
    Markdown helpers that `CanvasSync` provides. They are declared here for the
    type checker only.

    Attributes:
        root: The directory that relative paths in the configuration refer to.
    """

    root: Path

    if TYPE_CHECKING:
        course: Course

        @property
        def course_sections(self) -> list[Any]:
            """The sections of the Canvas course."""

        resolve_section_id: Callable[[str], int]
        module_assignment_override_title: Callable[[dict[str, Any]], str]
        render_markdown_contents: Callable[..., str]

    def get_quiz(self, title: str) -> Quiz | None:
        """Find a classic Canvas quiz by title.

        Args:
            title: The title of the quiz.

        Returns:
            The first quiz with that title, or None if there is none.
        """
        quizzes = self.course.get_quizzes()

        for quiz in quizzes:
            if quiz.title == title:
                return quiz

        return None

    def resolve_section_sis_id(self, sis_id: str) -> int:
        """Resolve a Canvas course section SIS ID to its Canvas ID.

        Args:
            sis_id: The SIS identifier of the section.

        Returns:
            The Canvas identifier of the section.

        Raises:
            ValueError: If no section, or more than one, has that identifier.
        """
        matches = [
            section
            for section in self.course_sections
            if getattr(section, "sis_section_id", None) == sis_id
        ]

        if len(matches) == 1:
            return cast(int, matches[0].id)

        if len(matches) == 0:
            raise ValueError(f"Cannot find Canvas section SIS ID '{sis_id}'")

        raise ValueError(f"Multiple Canvas sections have SIS ID '{sis_id}'")

    def quiz_source_path(self, item: ModuleItemConfig) -> Path | None:
        """Find the quiz specification that an item names.

        Args:
            item: The module item's configuration.

        Returns:
            The path of the YAML specification, or None if the item names a
            quiz by title.

        Raises:
            FileNotFoundError: If the specification does not exist.
        """
        path = Path(cast(str, item["quiz"]))

        if path.suffix not in QUIZ_SPEC_SUFFIXES:
            return None

        full_path = self.root / path
        if not full_path.exists():
            raise FileNotFoundError(f"Quiz spec '{full_path:}' does not exist")

        return path

    def load_quiz_config(
        self, item: ModuleItemConfig, source_path: Path
    ) -> QuizConfig:
        """Load a classic quiz specification from YAML.

        Args:
            item: The module item's configuration.
            source_path: The path of the specification, relative to the root.

        Returns:
            The specification, with the item's title as the default title.

        Raises:
            ValueError: If the file does not contain a YAML map.
        """
        with (self.root / source_path).open("r", encoding="utf8") as f:
            loaded = yaml.safe_load(f)

        if not isinstance(loaded, dict):
            raise ValueError(  # noqa: TRY004 - invalid YAML content is a value error
                f"Quiz spec '{source_path:}' must be a YAML map"
            )

        quiz_config = cast(QuizConfig, loaded)
        quiz_config.setdefault("title", item["title"])

        return quiz_config

    def render_quiz_markdown(
        self,
        value: Any,
        source_path: Path,
        template_vars: ConfigDict | None = None,
    ) -> str:
        """Render a Markdown string from a quiz YAML field.

        Args:
            value: The field's value.
            source_path: The path of the specification, which relative assets
                refer to.
            template_vars: The variables available to the template.

        Returns:
            The rendered HTML.
        """
        return self.render_markdown_contents(
            "" if value is None else str(value),
            source_path,
            template_vars=template_vars,
        )

    def quiz_attrs(
        self,
        item: ModuleItemConfig,
        quiz_config: QuizConfig,
        source_path: Path,
    ) -> ConfigDict:
        """Convert a quiz specification into Canvas quiz attributes.

        Args:
            item: The module item's configuration.
            quiz_config: The quiz specification.
            source_path: The path of the specification.

        Returns:
            The attributes to send to Canvas.
        """
        attrs: ConfigDict = {}

        for key in QUIZ_SETTING_KEYS:
            if key not in quiz_config:
                continue

            value = quiz_config[key]
            if key == "description":
                value = self.render_quiz_markdown(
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
        self, question: QuizQuestionConfig, position: int
    ) -> str:
        """Choose a stable Canvas name for a question.

        Args:
            question: The question's specification.
            position: The one-based position of the question.

        Returns:
            The question's identifier or name, or a name made from its
            position.
        """
        name = question.get("id", question.get("name"))
        if name is None:
            name = f"question-{position}"

        return str(name)

    def quiz_feedback_attrs(
        self,
        feedback: Any,
        source_path: Path,
        template_vars: ConfigDict | None = None,
    ) -> ConfigDict:
        """Convert feedback into Canvas question comment fields.

        Args:
            feedback: A string or a map from kind of feedback to text.
            source_path: The path of the specification.
            template_vars: The variables available to the template.

        Returns:
            The comment fields to send to Canvas.

        Raises:
            ValueError: If the feedback is neither a string nor a map.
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
                attrs[canvas_key] = self.render_quiz_markdown(
                    feedback[source_key],
                    source_path,
                    template_vars=template_vars,
                )

        return attrs

    def quiz_answer_payload(
        self,
        answer: Any,
        question_type: str,
        source_path: Path,
        template_vars: ConfigDict | None = None,
    ) -> ConfigDict:
        """Convert one answer into a Canvas answer payload.

        Args:
            answer: A string or a map that describes the answer.
            question_type: The Canvas question type.
            source_path: The path of the specification.
            template_vars: The variables available to the template.

        Returns:
            The answer fields to send to Canvas.

        Raises:
            ValueError: If the answer has no text.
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

        payload: ConfigDict = {
            "answer_text": str(text),
            "answer_weight": int(weight),
        }

        if comments is not None:
            payload["answer_comments"] = self.render_quiz_markdown(
                comments,
                source_path,
                template_vars=template_vars,
            )

        return payload

    def quiz_question_answers(
        self,
        question: QuizQuestionConfig,
        question_type: str,
        source_path: Path,
        template_vars: ConfigDict | None = None,
    ) -> list[ConfigDict] | None:
        """Convert the answers of a question into Canvas payloads.

        Args:
            question: The question's specification.
            question_type: The Canvas question type.
            source_path: The path of the specification.
            template_vars: The variables available to the template.

        Returns:
            The answer payloads, or None if the question has no answers.

        Raises:
            ValueError: If the answers are not a list.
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
            self.quiz_answer_payload(
                answer,
                question_type,
                source_path,
                template_vars=template_vars,
            )
            for answer in answers
        ]

    def quiz_question_payload(
        self,
        question: QuizQuestionConfig,
        position: int,
        quiz_config: QuizConfig,
        source_path: Path,
        template_vars: ConfigDict | None = None,
    ) -> ConfigDict:
        """Convert one question into a Canvas question payload.

        Args:
            question: The question's specification.
            position: The one-based position of the question.
            quiz_config: The quiz specification.
            source_path: The path of the specification.
            template_vars: The variables available to the template.

        Returns:
            The question fields to send to Canvas.

        Raises:
            ValueError: If the question type is not supported.
        """
        question_name = self.quiz_question_name(question, position)
        source_type = str(question.get("type", "multiple_choice"))

        if source_type not in QUIZ_QUESTION_TYPES:
            raise ValueError(
                f"Unsupported quiz question type '{source_type:}'"
            )

        question_type = QUIZ_QUESTION_TYPES[source_type]
        question_text = question.get("prompt", question.get("text", ""))
        points = question.get("points", question.get("points_possible", 0))

        payload: ConfigDict = {
            "question_name": question_name,
            "question_text": self.render_quiz_markdown(
                question_text,
                source_path,
                template_vars=template_vars,
            ),
            "question_type": question_type,
            "position": position,
            "points_possible": points,
        }
        payload.update(
            self.quiz_feedback_attrs(
                question.get("feedback"),
                source_path,
                template_vars=template_vars,
            )
        )

        answers = self.quiz_question_answers(
            question,
            question_type,
            source_path,
            template_vars=template_vars,
        )
        if answers is not None:
            payload["answers"] = answers

        return payload

    def warn_quiz_points_mismatch(self, quiz_config: QuizConfig) -> None:
        """Warn when the declared quiz points differ from the question points.

        Args:
            quiz_config: The quiz specification.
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

    def can_sync_quiz_questions(self, quiz: Quiz, created: bool) -> bool:
        """Decide whether it is safe to rewrite the quiz's questions.

        Args:
            quiz: The quiz on Canvas.
            created: Whether the synchronization just created the quiz.

        Returns:
            True if the quiz is new, or is unpublished and has no submissions.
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
        self,
        quiz: Quiz,
        item: ModuleItemConfig,
        quiz_config: QuizConfig,
        source_path: Path,
    ) -> None:
        """Synchronize the questions of an unpublished classic quiz.

        Args:
            quiz: The quiz on Canvas.
            item: The module item's configuration.
            quiz_config: The quiz specification.
            source_path: The path of the specification.

        Raises:
            ValueError: If two questions have the same identifier.
        """
        questions = cast(
            list[QuizQuestionConfig],
            quiz_config.get("questions") or [],
        )
        desired = [
            self.quiz_question_payload(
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

        current_questions = list(quiz.get_questions())
        current_by_name = {
            str(question.question_name): question
            for question in current_questions
        }

        for question in desired:
            current = current_by_name.get(str(question["question_name"]))
            if current is None:
                quiz.create_question(question=question)
            else:
                current.edit(question=question)

        desired_names = set(names)
        for question in current_questions:
            if str(question.question_name) not in desired_names:
                question.delete()

    def assignment_override_value(self, override: Any, key: str) -> Any:
        """Read an override field from a dictionary or a Canvas object.

        Args:
            override: The override.
            key: The name of the field.

        Returns:
            The field's value, or None if the override has none.
        """
        if isinstance(override, dict):
            return override.get(key)

        return getattr(override, key, None)

    def assignment_override_key(
        self, override: Any
    ) -> tuple[str, str | tuple[str, ...]] | None:
        """Compute a key that matches an assignment override.

        Args:
            override: The override, from the specification or from Canvas.

        Returns:
            A key naming the override's target, or None if it has none.
        """
        course_section_id = self.assignment_override_value(
            override, "course_section_id"
        )
        if course_section_id is not None:
            return ("section", str(course_section_id))

        group_id = self.assignment_override_value(override, "group_id")
        if group_id is not None:
            return ("group", str(group_id))

        student_ids = self.assignment_override_value(override, "student_ids")
        if student_ids is not None:
            return (
                "students",
                tuple(sorted(str(student_id) for student_id in student_ids)),
            )

        return None

    def normalize_quiz_availability_override(
        self, override: QuizAvailabilityConfig
    ) -> ConfigDict:
        """Convert a quiz availability entry into an assignment override.

        Args:
            override: The availability entry.

        Returns:
            The override in the form that the Canvas API takes.

        Raises:
            ValueError: If the entry does not name exactly one target.
        """
        normalized: ConfigDict = {}

        if "section" in override:
            normalized["course_section_id"] = self.resolve_section_id(
                override["section"]
            )
        elif "section_sis_id" in override:
            normalized["course_section_id"] = self.resolve_section_sis_id(
                override["section_sis_id"]
            )
        elif "sis_section_id" in override:
            normalized["course_section_id"] = self.resolve_section_sis_id(
                override["sis_section_id"]
            )
        elif "course_section_id" in override:
            normalized["course_section_id"] = override["course_section_id"]

        if "student_ids" in override:
            normalized["student_ids"] = override["student_ids"]

        if "group_id" in override:
            normalized["group_id"] = override["group_id"]

        for date_attr in ["unlock_at", "due_at", "lock_at"]:
            if date_attr in override:
                normalized[date_attr] = format_canvas_datetime(
                    override[date_attr]
                )

        if "title" in override:
            normalized["title"] = override["title"]
        else:
            normalized["title"] = self.module_assignment_override_title(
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
        self, quiz: Quiz, quiz_config: QuizConfig
    ) -> None:
        """Synchronize quiz availability as assignment overrides.

        Args:
            quiz: The quiz on Canvas.
            quiz_config: The quiz specification.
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

        assignment = self.course.get_assignment(assignment_id)
        availability = quiz_config.get("availability") or []
        desired = [
            self.normalize_quiz_availability_override(override)
            for override in cast(
                list[QuizAvailabilityConfig],
                availability,
            )
        ]
        current = list(assignment.get_overrides())
        current_by_key = {
            key: override
            for override in current
            if (key := self.assignment_override_key(override)) is not None
        }
        desired_keys = {
            key
            for override in desired
            if (key := self.assignment_override_key(override)) is not None
        }

        for override in desired:
            key = self.assignment_override_key(override)
            current_override = (
                current_by_key.get(key) if key is not None else None
            )
            if current_override is None:
                assignment.create_override(assignment_override=override)
            else:
                current_override.edit(assignment_override=override)

        for override in current:
            key = self.assignment_override_key(override)
            if key is not None and key not in desired_keys:
                override.delete()

    def sync_quiz_spec_item(
        self, item: ModuleItemConfig, source_path: Path
    ) -> Quiz:
        """Create or update a classic quiz from a YAML specification.

        Args:
            item: The module item's configuration.
            source_path: The path of the specification.

        Returns:
            The quiz on Canvas.
        """
        quiz_config = self.load_quiz_config(item, source_path)
        attrs = self.quiz_attrs(item, quiz_config, source_path)
        final_published = bool(attrs.pop("published"))
        title = cast(str, attrs["title"])

        quiz = self.get_quiz(title)
        created = quiz is None

        if quiz is None:
            logger.debug("Creating classic quiz '%s'", title)
            quiz = self.course.create_quiz({**attrs, "published": False})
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

            quiz = quiz.edit(quiz=update_attrs)

        self.warn_quiz_points_mismatch(quiz_config)
        if self.can_sync_quiz_questions(quiz, created):
            self.sync_quiz_questions(quiz, item, quiz_config, source_path)
            quiz = self.course.get_quiz(quiz.id)

        self.sync_quiz_assignment_overrides(quiz, quiz_config)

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
            quiz = quiz.edit(quiz={"published": final_published})

        return quiz

    def sync_quiz_title_item(self, item: ModuleItemConfig) -> Quiz:
        """Find or create a classic Canvas quiz by title.

        Args:
            item: The module item's configuration.

        Returns:
            The quiz on Canvas.
        """
        title = cast(str, item["quiz"])
        quiz = self.get_quiz(title)

        if quiz is not None:
            return quiz

        logger.debug("Creating classic quiz '%s'", title)
        return self.course.create_quiz({"title": title})

    def sync_quiz_item(self, item: ModuleItemConfig) -> Quiz:
        """Synchronize a classic Canvas quiz module item.

        Args:
            item: The module item's configuration.

        Returns:
            The quiz on Canvas.
        """
        source_path = self.quiz_source_path(item)
        if source_path is None:
            return self.sync_quiz_title_item(item)

        return self.sync_quiz_spec_item(item, source_path)
