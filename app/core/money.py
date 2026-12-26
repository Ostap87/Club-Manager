"""Money as people type and read it: "1 200,50" in, "1 200,50 ₴" out."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
NBSP = chr(0xA0)
CURRENCIES = ("UAH", "EUR", "USD")
SYMBOLS = {"UAH": "₴", "EUR": "€", "USD": "$"}


def parse_money(raw: object) -> Decimal | None:
    """A typed amount as a Decimal with two places; None when it is empty or not a number
    that can be an amount."""
    text = "" if raw is None else str(raw)
    text = text.replace(" ", "").replace(NBSP, "").replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
        if not value.is_finite():
            return None
        return value.quantize(CENT, rounding=ROUND_HALF_UP) + 0  # "+ 0": no negative zero
    except InvalidOperation:  # not a number, or too large to round
        return None


def currency_sign(currency: str) -> str:
    """How a sum shows its currency: "₴"; one without a sign by its code."""
    return SYMBOLS.get(currency, currency)


def fmt_money(value: Decimal | None, currency: str = "UAH") -> str:
    if value is None:
        return ""
    q = Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    whole, _, frac = f"{q:,.2f}".partition(".")
    text = whole.replace(",", NBSP)
    if frac != "00":
        text += "," + frac
    return f"{text}{NBSP}{currency_sign(currency)}"
