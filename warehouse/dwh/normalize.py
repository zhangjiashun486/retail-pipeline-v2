"""沿用零售流水线 V2 的清洗规则与四位定点金额口径。"""
import re
from datetime import datetime

from .extract import FIELDS

DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4}) ([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?")
INTEGER = re.compile(r"[+-]?[0-9]{1,9}")
PRICE = re.compile(r"([0-9]{1,9})(?:\.([0-9]{1,4}))?")
CUSTOMER = re.compile(r"([0-9]{1,12})(?:\.0+)?")
SCALE = 10_000


def normalize(fields):
    """Return the first rejection reason or a normalized sale/return record."""
    if len(fields) != len(FIELDS):
        return "wrong_column_count", None
    invoice, stock, description, qty, raw_date, raw_price, customer, country = (value.strip() for value in fields)
    if not customer:
        return "missing_customer", None
    customer_match = CUSTOMER.fullmatch(customer)
    if not customer_match or int(customer_match[1]) == 0:
        return "invalid_customer", None
    if not invoice or not stock or not country:
        return "missing_business_field", None
    if not INTEGER.fullmatch(qty):
        return "invalid_quantity", None
    quantity = int(qty)
    is_return = invoice.upper().startswith("C")
    if quantity == 0 or is_return != (quantity < 0):
        return "invalid_quantity", None
    price_match = PRICE.fullmatch(raw_price)
    if not price_match:
        return "invalid_price", None
    price = int(price_match[1]) * SCALE + int((price_match[2] or "").ljust(4, "0"))
    amount = quantity * price
    if abs(amount) > (1 << 63) - 1:
        return "amount_overflow", None
    date_match = DATE.fullmatch(raw_date)
    if not date_match:
        return "invalid_date", None
    month, day, year, hour, minute, second = (int(part or 0) for part in date_match.groups())
    try:
        sold_at = datetime(year, month, day, hour, minute, second).isoformat(sep=" ")
    except ValueError:
        return "invalid_date", None
    return None, (
        invoice, stock, description or None, sold_at, str(int(customer_match[1])), country,
        "return" if is_return else "sale", quantity, price, amount,
    )


def gbp(units):
    whole, decimal = divmod(abs(units), SCALE)
    sign = "-" if units < 0 else ""
    return f"{sign}{whole}.{decimal:04d}"
