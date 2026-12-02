from decimal import Decimal, InvalidOperation
from django import template


register = template.Library()

@register.filter
def money(value):
    try:
        return f"${Decimal(value):,.2f}"
    except (TypeError, ValueError, InvalidOperation):
        return value
