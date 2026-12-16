"""Numbers as people read them in Ukrainian: a decimal comma, "76,5" rather than "76.5"."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def fmt_number(value: object, places: int = 1, *, signed: bool = False) -> str:
    """``76,5`` / ``77``: at most ``places`` decimals with a comma, a whole number without
    them; ``+1,5`` with ``signed`` for a change. Empty for None, as it is for text that is
    not a number."""
    if value is None or value == "":
        return ""
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation:
        return str(value)
    if not number.is_finite():
        return str(value)
    q = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) + 0
    text = f"{q:.{places}f}"
    if places and text.endswith("." + "0" * places):
        text = text[: -places - 1]
    if text in ("-0", "0") or q == 0:
        text = "0"
    elif signed and q > 0:
        text = "+" + text
    return text.replace(".", ",")
