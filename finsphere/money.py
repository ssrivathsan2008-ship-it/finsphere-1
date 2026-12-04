"""
FinSphere AI - Integer Paise Money Utilities
All monetary values in the database and business logic are stored as INTEGER paise
(1 INR = 100 paise). Formatting to rupees happens only at the UI / display edge.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Union

MoneyInput = Union[int, float, Decimal, str]


def to_paise(amount_inr: MoneyInput) -> int:
    """Convert an INR amount (rupees) to integer paise using half-up rounding."""
    if isinstance(amount_inr, bool):
        raise ValueError("Boolean is not a valid monetary amount")
    try:
        dec = amount_inr if isinstance(amount_inr, Decimal) else Decimal(str(amount_inr).strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"Invalid monetary amount: {amount_inr!r}") from exc

    if not dec.is_finite():
        raise ValueError(f"Monetary amount must be finite: {amount_inr!r}")

    paise_dec = (dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(paise_dec)


def from_paise(paise: int) -> float:
    """Convert integer paise to float INR for UI numeric widgets or chart axes."""
    if isinstance(paise, bool):
        raise ValueError("Boolean is not a valid paise value")
    return round(int(paise) / 100.0, 2)


def fmt_inr(paise: int, show_sign: bool = False, decimals: int = 2) -> str:
    """Format integer paise as an INR string (e.g. '₹1,234.50', '-₹500.00')."""
    if isinstance(paise, bool):
        raise ValueError("Boolean is not a valid paise value")
    val = int(round(paise))
    abs_rupees = abs(val) / 100.0
    if decimals == 0:
        formatted = f"₹{abs_rupees:,.0f}"
    else:
        formatted = f"₹{abs_rupees:,.{decimals}f}"

    if val < 0:
        return f"-{formatted}"
    if show_sign and val > 0:
        return f"+{formatted}"
    return formatted
