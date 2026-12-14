"""Money as people type and read it: "1 200,50" in, "1 200,50 ₴" out."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
NBSP = chr(0xA0)
CURRENCIES = ("UAH", "EUR", "USD")
SYMBOLS = {"UAH": "₴", "EUR": "€", "USD": "$"}


def parse_money(raw: object) -> Decimal | None:
    text = str(raw or "").replace(" ", "").replace(NBSP, "").replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def fmt_money(value: Decimal | None, currency: str = "UAH") -> str:
    if value is None:
        return ""
    q = Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    whole, _, frac = f"{q:,.2f}".partition(".")
    text = whole.replace(",", NBSP)
    if frac != "00":
        text += "," + frac
    return f"{text}{NBSP}{SYMBOLS.get(currency, currency)}"
