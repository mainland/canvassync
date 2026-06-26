"""Date and time helpers."""

import datetime
from typing import Any

import dateutil.parser
import tzlocal


def parse_datetime(date: str) -> datetime.datetime:
    """Parse a string date/time using local time zone.

    Args:
        date: A date to parse.

    Returns:
        Parsed datetime object.
    """
    default_date = datetime.datetime.combine(
        datetime.datetime.now(),
        datetime.time(0, tzinfo=tzlocal.get_localzone()),
    )

    return dateutil.parser.parse(date, default=default_date)


def format_canvas_datetime(value: Any) -> str | None:
    """Format a YAML datetime value for the Canvas API.

    Args:
        value: Date/time value from YAML.

    Returns:
        ISO-formatted datetime string, or ``None`` when value is ``None``.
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
