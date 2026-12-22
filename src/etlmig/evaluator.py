"""Evaluate parsed expressions over one row, or over a group of rows inside an Aggregator.

NULL handling follows PowerCenter: arithmetic and comparisons with NULL give NULL, AND and OR
use three-valued logic, and a NULL condition counts as false.
"""

import operator
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal

from etlmig.expression import Binary, Call, Const, ExpressionError, Node, Ref, Unary, walk
from etlmig.functions import (
    AGGREGATE_FUNCTIONS,
    SCALAR_FUNCTIONS,
    Value,
    arity_problem,
    concat,
    number,
)

Row = Mapping[str, Value]

_COMPARISONS: dict[str, Callable[[object, object], object]] = {
    "=": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def problems(node: Node) -> list[str]:
    """Reasons the evaluator cannot run this expression: unknown functions or argument counts."""
    found = []
    for item in walk(node):
        if isinstance(item, Call):
            problem = arity_problem(item.function, len(item.args))
            if problem and problem not in found:
                found.append(problem)
    return found


def is_true(value: Value) -> bool:
    """Truth of a condition: NULL and zero are false."""
    return value is not None and number(value) != 0


def evaluate(node: Node, row: Row, group: Sequence[Row] | None = None) -> Value:
    """Evaluate an expression. Pass the rows of a group to allow aggregate functions."""
    match node:
        case Const(value):
            return value
        case Ref(name):
            if name not in row:
                raise ExpressionError(f"unknown port {name}")
            return row[name]
        case Unary("NOT", operand):
            value = evaluate(operand, row, group)
            return None if value is None else not is_true(value)
        case Unary(_, operand):
            value = evaluate(operand, row, group)
            return None if value is None else -number(value)
        case Binary(op, left, right):
            return _binary(op, evaluate(left, row, group), evaluate(right, row, group))
        case Call(function, args):
            return _call(function, args, row, group)


def _binary(op: str, left: Value, right: Value) -> Value:
    if op == "AND":
        return _and(left, right)
    if op == "OR":
        return _or(left, right)
    if op == "||":
        return concat(left, right)
    if left is None or right is None:
        return None
    if op in ("+", "-", "*", "/"):
        return _arithmetic(op, number(left), number(right))
    return _compare(op, left, right)


def _and(left: Value, right: Value) -> Value:
    if (left is not None and not is_true(left)) or (right is not None and not is_true(right)):
        return False
    return None if left is None or right is None else True


def _or(left: Value, right: Value) -> Value:
    if is_true(left) or is_true(right):
        return True
    return None if left is None or right is None else False


def _arithmetic(op: str, left: int | Decimal, right: int | Decimal) -> Value:
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if right == 0:
        raise ExpressionError("division by zero")
    return Decimal(left) / Decimal(right)


def _family(value: Value) -> type:
    if isinstance(value, int | Decimal):
        return Decimal
    if isinstance(value, str | datetime):
        return type(value)
    raise ExpressionError(f"cannot compare {value!r}")


def _compare(op: str, left: Value, right: Value) -> bool:
    if _family(left) is not _family(right):
        raise ExpressionError(f"cannot compare {left!r} with {right!r}")
    return bool(_COMPARISONS[op](left, right))


def _call(function: str, args: tuple[Node, ...], row: Row, group: Sequence[Row] | None) -> Value:
    problem = arity_problem(function, len(args))
    if problem:
        raise ExpressionError(problem)
    if function == "IIF":
        chosen = args[1] if is_true(evaluate(args[0], row, group)) else args[2]
        return evaluate(chosen, row, group)
    if function == "DECODE":
        return _decode(args, row, group)
    if function in AGGREGATE_FUNCTIONS:
        if group is None:
            raise ExpressionError(f"{function} is only allowed in an Aggregator, and not nested")
        values = [evaluate(args[0], member) for member in group]
        return AGGREGATE_FUNCTIONS[function]([v for v in values if v is not None])
    scalar = SCALAR_FUNCTIONS[function]
    values = [evaluate(arg, row, group) for arg in args]
    if scalar.null_on_null and any(value is None for value in values):
        return None
    return scalar.call(*values)


def _decode(args: tuple[Node, ...], row: Row, group: Sequence[Row] | None) -> Value:
    """DECODE(value, search1, result1, ..., default): the first equal search wins."""
    value = evaluate(args[0], row, group)
    pairs = args[1:]
    for index in range(0, len(pairs) - 1, 2):
        if _binary("=", value, evaluate(pairs[index], row, group)):
            return evaluate(pairs[index + 1], row, group)
    return evaluate(pairs[-1], row, group) if len(pairs) % 2 else None
