from datetime import datetime
from decimal import Decimal

import pytest

from etlmig.evaluator import evaluate, problems
from etlmig.expression import Binary, Call, Const, ExpressionError, Ref, Unary, parse
from etlmig.functions import Value


def run(text: str, **row: Value) -> Value:
    return evaluate(parse(text), row)


def test_arithmetic_binds_tighter_than_concat_and_comparison() -> None:
    assert parse("A + B * 2 >= 10") == Binary(
        ">=", Binary("+", Ref("A"), Binary("*", Ref("B"), Const(2))), Const(10)
    )


def test_not_binds_like_a_unary_operator() -> None:
    assert parse("NOT ISNULL(A) AND B = 'x'") == Binary(
        "AND", Unary("NOT", Call("ISNULL", (Ref("A"),))), Binary("=", Ref("B"), Const("x"))
    )
    assert parse("NOT A = B") == Binary("=", Unary("NOT", Ref("A")), Ref("B"))


def test_every_not_equal_spelling_parses_the_same() -> None:
    assert parse("A <> 1") == parse("A != 1") == parse("A ^= 1")


def test_function_names_and_keywords_ignore_case() -> None:
    assert parse("iif(a, true, null)") == Call("IIF", (Ref("a"), Const(True), Const(None)))


@pytest.mark.parametrize("text", ["A +", "IIF(A, 1", "A % 2", ":LKP.X(A)", "A B"])
def test_malformed_expressions_are_rejected(text: str) -> None:
    with pytest.raises(ExpressionError):
        parse(text)


def test_arithmetic_is_exact_and_division_never_truncates() -> None:
    assert run("7 / 2") == Decimal("3.5")
    assert run("A * 0.85", A=Decimal("10.10")) == Decimal("8.5850")
    assert run("-A + 1", A=5) == -4


def test_null_propagates_through_arithmetic_and_comparison() -> None:
    assert run("A + 1", A=None) is None
    assert run("A = 1", A=None) is None
    assert run("A <= B", A=1, B=None) is None


def test_and_or_use_three_valued_logic() -> None:
    assert run("A AND FALSE", A=None) is False
    assert run("A AND TRUE", A=None) is None
    assert run("A OR TRUE", A=None) is True
    assert run("A OR FALSE", A=None) is None
    assert run("NOT A", A=None) is None


def test_concat_skips_null_operands() -> None:
    assert run("A || ' ' || B", A="Noah", B=None) == "Noah "
    assert run("A || B", A=None, B=None) is None
    assert run("CONCAT(A, B)", A=None, B="x") == "x"


def test_iif_treats_a_null_condition_as_false_and_skips_the_other_branch() -> None:
    assert run("IIF(A > 0, 'pos', 'other')", A=None) == "other"
    assert run("IIF(B = 0, 0, A / B)", A=1, B=0) == 0


def test_decode_returns_first_match_then_default_then_null() -> None:
    assert run("DECODE(S, 'AP', 'Approved', 'PD', 'Paid', 'Open')", S="PD") == "Paid"
    assert run("DECODE(S, 'AP', 'Approved', 'Open')", S="XX") == "Open"
    assert run("DECODE(S, 'AP', 'Approved')", S="XX") is None
    assert run("DECODE(TRUE, A < 0, 'neg', A > 0, 'pos')", A=5) == "pos"
    assert run("DECODE(TRUE, A < 0, 'neg', A > 0, 'pos')", A=None) is None


def test_string_functions() -> None:
    assert run("LTRIM(RTRIM(A))", A="  ava ") == "ava"
    assert run("INITCAP(A)", A="o'CONNOR jean-luc") == "O'Connor Jean-Luc"
    assert run("UPPER(A) || LOWER(A)", A="aB") == "ABab"
    assert run("LENGTH(A)", A="abc") == 3
    assert run("INSTR(A, '@')", A="a@b") == 2
    assert run("INSTR(A, '@')", A="ab") == 0
    assert run("SUBSTR(A, INSTR(A, '@') + 1)", A="ann@example.com") == "example.com"
    assert run("SUBSTR(A, 0, 2)", A="abcdef") == "ab"
    assert run("SUBSTR(A, -2)", A="abcdef") == "ef"
    assert run("UPPER(A)", A=None) is None


def test_round_is_half_away_from_zero_on_exact_decimals() -> None:
    assert run("ROUND(A * 0.85, 2)", A=Decimal("10.10")) == Decimal("8.59")
    assert run("ROUND(A, 2)", A=Decimal("-8.585")) == Decimal("-8.59")
    assert run("ROUND(A)", A=Decimal("2.5")) == Decimal("3")
    assert run("TRUNC(A / 100)", A=20240229) == Decimal("202402")
    assert run("TRUNC(A, 1)", A=Decimal("-1.99")) == Decimal("-1.9")
    assert run("ABS(A)", A=Decimal("-1.5")) == Decimal("1.5")


def test_conversions() -> None:
    day = datetime(2024, 2, 29, 13, 5, 9)
    assert run("TO_CHAR(D, 'YYYYMMDD')", D=day) == "20240229"
    assert run("TO_CHAR(D, 'YYYY-MM-DD HH24:MI:SS')", D=day) == "2024-02-29 13:05:09"
    assert run("TO_INTEGER(TO_CHAR(D, 'YYYYMMDD'))", D=day) == 20240229
    assert run("TO_CHAR(A)", A=42) == "42"
    assert run("TO_CHAR(A)", A=Decimal("8.50")) == "8.50"
    with pytest.raises(ExpressionError, match="fractional"):
        run("TO_INTEGER(A)", A=Decimal("1.5"))
    with pytest.raises(ExpressionError, match="date format element"):
        run("TO_CHAR(D, 'MON')", D=day)


def test_date_arithmetic_clamps_to_the_end_of_the_month() -> None:
    assert run("ADD_TO_DATE(D, 'MM', 6)", D=datetime(2023, 8, 31)) == datetime(2024, 2, 29)
    assert run("ADD_TO_DATE(D, 'MM', -2)", D=datetime(2024, 1, 15)) == datetime(2023, 11, 15)
    assert run("ADD_TO_DATE(D, 'DD', 1)", D=datetime(2024, 2, 28)) == datetime(2024, 2, 29)
    assert run("ADD_TO_DATE(D, 'MM', N)", D=datetime(2024, 1, 15), N=None) is None
    assert run("DATE_DIFF(A, B, 'DD')", A=datetime(2024, 3, 1), B=datetime(2024, 2, 1)) == 29
    assert run("DATE_DIFF(A, B, 'DD')", A=datetime(2024, 3, 1, 12), B=datetime(2024, 3, 1)) == (
        Decimal("0.5")
    )


def test_aggregates_ignore_nulls_and_work_inside_other_functions() -> None:
    group: list[dict[str, Value]] = [
        {"AMOUNT": Decimal("10.00"), "FLAG": "Y"},
        {"AMOUNT": Decimal("10.01"), "FLAG": "N"},
        {"AMOUNT": None, "FLAG": "Y"},
        {"AMOUNT": Decimal("10.01"), "FLAG": "Y"},
    ]

    def aggregate(text: str) -> Value:
        return evaluate(parse(text), group[-1], group)

    assert aggregate("COUNT(AMOUNT)") == 3
    assert aggregate("SUM(AMOUNT)") == Decimal("30.02")
    assert aggregate("ROUND(AVG(AMOUNT), 2)") == Decimal("10.01")
    assert aggregate("MIN(AMOUNT)") == Decimal("10.00")
    assert aggregate("MAX(AMOUNT)") == Decimal("10.01")
    assert aggregate("SUM(IIF(FLAG = 'Y', 1, 0))") == 3
    assert evaluate(parse("SUM(AMOUNT)"), {"AMOUNT": None}, [{"AMOUNT": None}]) is None


def test_aggregate_outside_an_aggregator_is_rejected() -> None:
    with pytest.raises(ExpressionError, match="only allowed in an Aggregator"):
        run("SUM(A)", A=1)
    with pytest.raises(ExpressionError, match="not nested"):
        evaluate(parse("MAX(SUM(A))"), {"A": 1}, [{"A": 1}])


def test_runtime_errors_name_the_cause() -> None:
    with pytest.raises(ExpressionError, match="unknown port B"):
        run("A + B", A=1)
    with pytest.raises(ExpressionError, match="division by zero"):
        run("A / 0", A=1)
    with pytest.raises(ExpressionError, match="cannot compare"):
        run("A = 'x'", A=1)
    with pytest.raises(ExpressionError, match="expected a string"):
        run("UPPER(A)", A=1)


def test_problems_lists_unsupported_functions_and_argument_counts() -> None:
    assert problems(parse("REG_REPLACE(A, 'x', '') || METAPHONE(A)")) == [
        "function REG_REPLACE is not supported",
        "function METAPHONE is not supported",
    ]
    assert problems(parse("IIF(A, 1)")) == ["IIF with 2 argument(s) is not supported"]
    assert problems(parse("LTRIM(A, 'x')")) == ["LTRIM with 2 argument(s) is not supported"]
    assert problems(parse("ROUND(SUM(A), 2)")) == []
