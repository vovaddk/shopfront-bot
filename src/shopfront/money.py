"""Money as whole minor units (kopiykas, cents). Floats never touch a price."""

from decimal import Decimal, InvalidOperation

# How many digits Telegram expects after the point, where it is not two.
# From https://core.telegram.org/bots/payments/currencies.json
_EXPONENTS = dict.fromkeys(("CLP", "ISK", "JPY", "KRW", "PYG", "UGX", "VND"), 0) | dict.fromkeys(
    ("BHD", "IQD", "JOD"), 3
)

_SIGNS = {"UAH": "₴", "USD": "$", "EUR": "€", "GBP": "£", "PLN": "zł"}


def exponent(currency: str) -> int:
    return _EXPONENTS.get(currency, 2)


def to_minor(amount: str, currency: str) -> int:
    """Convert the shop's decimal string. An amount that does not fit exactly is an error."""
    try:
        minor = Decimal(amount).scaleb(exponent(currency))
    except InvalidOperation:
        raise ValueError(f"not an amount: {amount!r}") from None
    if not minor.is_finite() or minor != minor.to_integral_value() or minor < 0:
        raise ValueError(f"{amount!r} is not a whole number of minor units of {currency}")
    return int(minor)


def to_decimal(minor: int, currency: str) -> str:
    digits = exponent(currency)
    return f"{Decimal(minor).scaleb(-digits):.{digits}f}"


def show(minor: int, currency: str, language: str) -> str:
    """For people: 1 240 ₴ in Ukrainian, ₴1,240 in English; kopiykas only when there are any."""
    digits = exponent(currency)
    whole, rest = divmod(minor, 10**digits)
    sign = _SIGNS.get(currency, currency)
    tail = f"{rest:0{digits}d}" if rest else ""
    if language == "uk":
        text = f"{whole:,}".replace(",", "\u00a0") + (f",{tail}" if tail else "")
        return f"{text}\u00a0{sign}"
    text = f"{whole:,}" + (f".{tail}" if tail else "")
    return f"{sign}{text}" if len(sign) == 1 else f"{text}\u00a0{sign}"
