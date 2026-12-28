import pytest

from shopfront.money import show, to_decimal, to_minor


@pytest.mark.parametrize(
    ("amount", "currency", "minor"),
    [("12.50", "UAH", 1250), ("12.5", "UAH", 1250), ("0", "UAH", 0), ("500", "JPY", 500),
     ("1.234", "BHD", 1234), ("0.07", "USD", 7), ("1240.0000", "UAH", 124000)],
)  # fmt: skip
def test_to_minor(amount: str, currency: str, minor: int) -> None:
    assert to_minor(amount, currency) == minor
    assert to_minor(to_decimal(minor, currency), currency) == minor


@pytest.mark.parametrize("amount", ["", "12,50", "-1", "0.001", "NaN", "Infinity", "1e-3"])
def test_amounts_that_are_refused(amount: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        to_minor(amount, "UAH")


def test_show() -> None:
    assert show(124000, "UAH", "uk") == "1\u00a0240\u00a0₴"
    assert show(124050, "UAH", "uk") == "1\u00a0240,50\u00a0₴"
    assert show(124050, "UAH", "en") == "₴1,240.50"
    assert show(500, "JPY", "en") == "500\u00a0JPY"
