from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


def _decimal(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


@register.filter
def signed_diopter(value):
    """Render a spectacle power with sign, two decimals, and explicit units."""
    number = _decimal(value)
    if number is None:
        return "—"
    sign = "+" if number >= 0 else ""
    return f"{sign}{number:.2f} D"


@register.filter
def signed_prism(value):
    number = _decimal(value)
    if number is None:
        return "—"
    sign = "+" if number >= 0 else ""
    return f"{sign}{number:.2f} Δ"


@register.filter
def axis_value(value):
    if value is None or value == "":
        return "—"
    return f"{value}°"


@register.filter
def pd_value(value):
    number = _decimal(value)
    return f"{number:.2f} mm" if number is not None else "—"
