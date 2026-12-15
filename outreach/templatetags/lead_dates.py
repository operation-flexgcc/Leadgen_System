"""Display structured history without modifying the archived values or user notes."""
import re
from datetime import date, datetime

from django import template
from django.utils import formats, timezone

register = template.Library()


@register.filter
def activity_value(value, field):
    if not value or not isinstance(value, str):
        return value
    try:
        if field in {"next_action_date", "expected_close_date", "first_contact_date"}:
            return formats.date_format(date.fromisoformat(value))
        if field in {"discovery_at", "closed_at", "escalated_at"}:
            stamp = datetime.fromisoformat(value)
            if timezone.is_aware(stamp):
                stamp = timezone.localtime(stamp)
            return formats.date_format(stamp, "DATETIME_FORMAT")
    except ValueError:
        pass
    return value


@register.filter
def handoff_dates(text):
    # Legacy handoffs embed a generated date-only evidence line in their context.
    return re.sub(
        r"(?m)^(Outreach #\d+: [^\n]+ on )(\d{4}-\d{2}-\d{2})(?= \(date only\)\.)",
        lambda m: m[1] + activity_value(m[2], "first_contact_date"),
        text,
    )
