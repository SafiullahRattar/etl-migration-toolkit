"""The PowerCenter functions the baseline interpreter can evaluate.

Semantics that differ between engines are pinned here on purpose: ROUND rounds half away from
zero on exact decimals, || and CONCAT skip NULL operands, and date arithmetic clamps to the end
of the month. Anything whose behaviour is not emulated raises instead of guessing.
"""

import calendar
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

from etlmig.expression import ExpressionError

Value = int | Decimal | str | datetime | None

_DATE_FORMAT_TOKENS = {
    "YYYY": "%Y",
    "MM": "%m",
    "DD": "%d",
    "HH24": "%H",
    "MI": "%M",
    "SS": "%S",
}
_DATE_FORMAT_TOKEN = re.compile("|".join(_DATE_FORMAT_TOKENS) + "|[A-Za-z]+", re.IGNORECASE)


def number(value: Value) -> int | Decimal:
    if isinstance(value, int | Decimal):
        return value
    raise ExpressionError(f"expected a number, got {value!r}")


def text(value: Value) -> str:
    if isinstance(value, str):
        return value
    raise ExpressionError(f"expected a string, got {value!r}")


def date(value: Value) -> datetime:
    if isinstance(value, datetime):
        return value
    raise ExpressionError(f"expected a date, got {value!r}")


def whole(value: Value) -> int:
    """An integer argument such as a position, a length or a number of months."""
    amount = number(value)
    if amount != int(amount):
        raise ExpressionError(f"expected a whole number, got {value!r}")
    return int(amount)


def concat(left: Value, right: Value) -> Value:
    """|| and CONCAT: a NULL operand is skipped, two NULL operands give NULL."""
    if left is None:
        return None if right is None else text(right)
    if right is None:
        return text(left)
    return text(left) + text(right)


def _initcap(value: Value) -> str:
    letters = []
    start_of_word = True
    for character in text(value):
        letters.append(character.upper() if start_of_word else character.lower())
        start_of_word = not character.isalnum()
    return "".join(letters)


def _substr(value: Value, start: Value, length: Value = None) -> str:
    string = text(value)
    position = whole(start)
    begin = max(len(string) + position, 0) if position < 0 else max(position - 1, 0)
    if length is None:
        return string[begin:]
    return string[begin : begin + max(whole(length), 0)]


def _quantize(value: Value, places: Value, rounding: str) -> Decimal:
    digits = whole(places)
    if digits < 0:
        raise ExpressionError("rounding to the left of the decimal point is not supported")
    return Decimal(number(value)).quantize(Decimal(1).scaleb(-digits), rounding=rounding)


def _round(value: Value, places: Value = 0) -> Decimal:
    return _quantize(value, places, ROUND_HALF_UP)


def _trunc(value: Value, places: Value = 0) -> Decimal:
    return _quantize(value, places, ROUND_DOWN)


def _to_integer(value: Value) -> int:
    try:
        amount = Decimal(value.strip()) if isinstance(value, str) else Decimal(number(value))
    except InvalidOperation as error:
        raise ExpressionError(f"TO_INTEGER cannot convert {value!r}") from error
    if amount != amount.to_integral_value():
        raise ExpressionError(f"TO_INTEGER of the fractional value {value!r} is not supported")
    return int(amount)


def _strftime_pattern(pattern: str) -> str:
    def replace(match: re.Match[str]) -> str:
        token = match.group(0).upper()
        if token not in _DATE_FORMAT_TOKENS:
            raise ExpressionError(f"date format element {token!r} is not supported")
        return _DATE_FORMAT_TOKENS[token]

    return _DATE_FORMAT_TOKEN.sub(replace, pattern.replace("%", "%%"))


def _to_char(value: Value, pattern: Value = None) -> str:
    if isinstance(value, datetime):
        if pattern is None:
            raise ExpressionError("TO_CHAR of a date needs an explicit format")
        return value.strftime(_strftime_pattern(text(pattern)))
    amount = number(value)
    return str(amount) if isinstance(amount, int) else format(amount, "f")


def _date_part(part: Value) -> str:
    return text(part).upper()


def _date_diff(first: Value, second: Value, part: Value) -> Decimal:
    if _date_part(part) != "DD":
        raise ExpressionError(f"DATE_DIFF in {part!r} is not supported, only 'DD'")
    microseconds = (date(first) - date(second)) // timedelta(microseconds=1)
    return Decimal(microseconds) / Decimal(86_400_000_000)


def _add_to_date(value: Value, part: Value, amount: Value) -> datetime:
    start = date(value)
    if _date_part(part) == "DD":
        return start + timedelta(days=whole(amount))
    if _date_part(part) == "MM":
        months = start.year * 12 + start.month - 1 + whole(amount)
        year, month = divmod(months, 12)
        last_day = calendar.monthrange(year, month + 1)[1]
        return start.replace(year=year, month=month + 1, day=min(start.day, last_day))
    raise ExpressionError(f"ADD_TO_DATE in {part!r} is not supported, only 'DD' and 'MM'")


@dataclass(frozen=True)
class Function:
    min_args: int
    max_args: int
    call: Callable[..., Value]
    null_on_null: bool = True


SCALAR_FUNCTIONS: dict[str, Function] = {
    "ISNULL": Function(1, 1, lambda value: value is None, null_on_null=False),
    "CONCAT": Function(2, 2, concat, null_on_null=False),
    "LTRIM": Function(1, 1, lambda value: text(value).lstrip(" ")),
    "RTRIM": Function(1, 1, lambda value: text(value).rstrip(" ")),
    "UPPER": Function(1, 1, lambda value: text(value).upper()),
    "LOWER": Function(1, 1, lambda value: text(value).lower()),
    "INITCAP": Function(1, 1, _initcap),
    "LENGTH": Function(1, 1, lambda value: len(text(value))),
    "SUBSTR": Function(2, 3, _substr),
    "INSTR": Function(2, 2, lambda value, search: text(value).find(text(search)) + 1),
    "ABS": Function(1, 1, lambda value: abs(number(value))),
    "ROUND": Function(1, 2, _round),
    "TRUNC": Function(1, 2, _trunc),
    "TO_INTEGER": Function(1, 1, _to_integer),
    "TO_CHAR": Function(1, 2, _to_char),
    "DATE_DIFF": Function(3, 3, _date_diff),
    "ADD_TO_DATE": Function(3, 3, _add_to_date),
}


def _sum(values: Sequence[int | Decimal]) -> Value:
    return sum(values) if values else None


def _avg(values: Sequence[int | Decimal]) -> Value:
    return Decimal(sum(values)) / len(values) if values else None


AGGREGATE_FUNCTIONS: dict[str, Callable[[list[Value]], Value]] = {
    "COUNT": lambda values: len(values),
    "SUM": lambda values: _sum([number(v) for v in values]),
    "AVG": lambda values: _avg([number(v) for v in values]),
    "MIN": lambda values: min(values, default=None),
    "MAX": lambda values: max(values, default=None),
}

# IIF and DECODE evaluate their branches lazily, so the evaluator handles them itself.
LAZY_FUNCTIONS: dict[str, tuple[int, int | None]] = {"IIF": (3, 3), "DECODE": (3, None)}


def arity_problem(function: str, count: int) -> str | None:
    """Explain why a call cannot be evaluated, or return None when it can."""
    if function in AGGREGATE_FUNCTIONS:
        low, high = 1, 1
    elif function in LAZY_FUNCTIONS:
        low, high = LAZY_FUNCTIONS[function][0], LAZY_FUNCTIONS[function][1]
    elif function in SCALAR_FUNCTIONS:
        low, high = SCALAR_FUNCTIONS[function].min_args, SCALAR_FUNCTIONS[function].max_args
    else:
        return f"function {function} is not supported"
    if count < low or (high is not None and count > high):
        return f"{function} with {count} argument(s) is not supported"
    return None
