"""Exact money: amounts are stored and compared as INTEGER minor units, never as floats.

A minor unit is the smallest unit of a currency (cent, yen, fils): USD 12.34 = 1234, JPY 500 = 500, KWD 1.234 = 1234. The number
of decimals ("exponent") depends on the currency. The same table lives in the database (`currency_exponents`, migration 018) and a
test fails if the two ever differ. Conversion in either direction is exact (`Decimal`); an amount with more decimals than the
currency allows is refused, never rounded. No payment processing exists anywhere in StudioOS."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from .exceptions import ValidationFailed

# currency -> number of decimals (ISO 4217 exponent). JPY has none, KWD has three.
EXPONENTS: dict[str, int] = {"USD": 2, "EUR": 2, "GBP": 2, "CAD": 2, "AUD": 2, "CHF": 2, "SEK": 2, "JPY": 0, "KWD": 3}
MAX_MAJOR = Decimal("10000000")                      # largest single amount in major units (10,000,000)
MAX_MINOR = int(MAX_MAJOR) * 1000                     # largest minor value for any supported exponent


def exponent(currency: str) -> int:
    try:
        return EXPONENTS[currency]
    except (KeyError, TypeError):
        raise ValidationFailed(f"unsupported currency '{currency}' (supported: {sorted(EXPONENTS)})") from None


def to_minor(amount: Any, currency: str, *, allow_zero: bool = False) -> int:
    """Validate and convert an amount in MAJOR units to integer minor units. Refuses bool, non-numbers, NaN/inf, negatives (and zero
    unless allowed), amounts above MAX_MAJOR and amounts with more decimals than the currency has."""
    exp = exponent(currency)
    if isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal, str)):
        raise ValidationFailed("amount must be a number")
    try:
        d = Decimal(str(amount).strip())
    except InvalidOperation:
        raise ValidationFailed("amount is not a valid number") from None
    if not d.is_finite():
        raise ValidationFailed("amount must be finite")
    if d.scaleb(exp) != d.scaleb(exp).to_integral_value():       # trailing zeros are fine (400.0 JPY, 1.50 USD); a real fraction is not
        raise ValidationFailed(f"{currency} amounts may have at most {exp} decimal place(s)")
    if d < 0 or (d == 0 and not allow_zero) or d > MAX_MAJOR:
        raise ValidationFailed(f"amount must be {'>= 0' if allow_zero else '> 0'} and <= {MAX_MAJOR:,.0f}")
    return int(d.scaleb(exp).to_integral_value())


def from_minor(minor: int, currency: str) -> Decimal:
    """Exact Decimal value in major units."""
    return Decimal(int(minor)).scaleb(-exponent(currency))


def to_float(minor: int, currency: str) -> float:
    """For display/serialization only; never compute with the result."""
    return float(from_minor(minor, currency))
