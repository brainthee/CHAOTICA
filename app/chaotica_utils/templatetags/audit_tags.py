"""Display helpers for audit-event diffs (Activity tabs)."""

import re

from django import template

register = template.Library()


@register.filter
def audit_label(field):
    """A diff key as a label: older events store field names (``start_date``,
    ``skillsRequired``), newer ones verbose names (``Start date``)."""
    text = str(field).replace("_", " ")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).lower()
    return text[:1].upper() + text[1:]


@register.filter
def audit_value(value):
    """An old/new value, with nothing (None or empty text) shown as ∅."""
    if value is None or value == "":
        return "∅"
    return value
