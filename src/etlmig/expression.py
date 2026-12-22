"""Parser for the subset of the PowerCenter transformation language found in port expressions.

Precedence follows the PowerCenter operator table, where NOT binds like a unary operator
(tighter than comparison), unlike SQL:

    ( )  >  unary + - NOT  >  * /  >  + -  >  ||  >  < <= > >=  >  = <> != ^=  >  AND  >  OR
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

from etlmig.errors import ToolkitError


class ExpressionError(ToolkitError):
    """An expression cannot be parsed or evaluated."""


@dataclass(frozen=True)
class Const:
    value: int | Decimal | str | bool | None


@dataclass(frozen=True)
class Ref:
    """A reference to a port by name."""

    name: str


@dataclass(frozen=True)
class Unary:
    op: str
    operand: "Node"


@dataclass(frozen=True)
class Binary:
    op: str
    left: "Node"
    right: "Node"


@dataclass(frozen=True)
class Call:
    function: str
    args: tuple["Node", ...]


Node = Const | Ref | Unary | Binary | Call

_TOKEN = re.compile(
    r"""\s*(?:
        (?P<number>\d+(?:\.\d+)?)
      | (?P<string>'[^']*')
      | (?P<name>[A-Za-z_][A-Za-z0-9_$]*)
      | (?P<op>\|\||!=|<>|\^=|<=|>=|[-+*/=<>(),])
    )""",
    re.VERBOSE,
)
_KEYWORD_VALUES: dict[str, bool | None] = {"TRUE": True, "FALSE": False, "NULL": None}
_NOT_EQUAL = {"<>", "!=", "^="}


def _tokenize(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            if not text[position:].strip():
                break
            snippet = text[position:].strip()[:20]
            raise ExpressionError(f"unexpected text {snippet!r} in expression {text!r}")
        kind = match.lastgroup or ""
        tokens.append((kind, match.group(kind)))
        position = match.end()
    tokens.append(("end", ""))
    return tokens


class _Parser:
    def __init__(self, text: str) -> None:
        self._text = text
        self._tokens = _tokenize(text)
        self._index = 0

    def parse(self) -> Node:
        node = self._or()
        if self._peek()[0] != "end":
            raise self._error(f"unexpected {self._peek()[1]!r}")
        return node

    def _peek(self) -> tuple[str, str]:
        return self._tokens[self._index]

    def _next(self) -> tuple[str, str]:
        token = self._tokens[self._index]
        self._index += 1
        return token

    def _error(self, message: str) -> ExpressionError:
        return ExpressionError(f"{message} in expression {self._text!r}")

    def _accept_op(self, *ops: str) -> str | None:
        kind, text = self._peek()
        if kind == "op" and text in ops:
            self._index += 1
            return text
        return None

    def _accept_keyword(self, keyword: str) -> bool:
        kind, text = self._peek()
        if kind == "name" and text.upper() == keyword:
            self._index += 1
            return True
        return False

    def _or(self) -> Node:
        node = self._and()
        while self._accept_keyword("OR"):
            node = Binary("OR", node, self._and())
        return node

    def _and(self) -> Node:
        node = self._equality()
        while self._accept_keyword("AND"):
            node = Binary("AND", node, self._equality())
        return node

    def _equality(self) -> Node:
        node = self._relational()
        while op := self._accept_op("=", *_NOT_EQUAL):
            node = Binary("!=" if op in _NOT_EQUAL else "=", node, self._relational())
        return node

    def _relational(self) -> Node:
        node = self._concat()
        while op := self._accept_op("<", "<=", ">", ">="):
            node = Binary(op, node, self._concat())
        return node

    def _concat(self) -> Node:
        node = self._additive()
        while self._accept_op("||"):
            node = Binary("||", node, self._additive())
        return node

    def _additive(self) -> Node:
        node = self._multiplicative()
        while op := self._accept_op("+", "-"):
            node = Binary(op, node, self._multiplicative())
        return node

    def _multiplicative(self) -> Node:
        node = self._unary()
        while op := self._accept_op("*", "/"):
            node = Binary(op, node, self._unary())
        return node

    def _unary(self) -> Node:
        if self._accept_keyword("NOT"):
            return Unary("NOT", self._unary())
        if self._accept_op("-"):
            return Unary("-", self._unary())
        if self._accept_op("+"):
            return self._unary()
        return self._primary()

    def _primary(self) -> Node:
        kind, text = self._next()
        if kind == "number":
            return Const(Decimal(text) if "." in text else int(text))
        if kind == "string":
            return Const(text[1:-1])
        if kind == "op" and text == "(":
            node = self._or()
            self._expect(")")
            return node
        if kind == "name":
            if self._accept_op("("):
                return Call(text.upper(), self._arguments())
            if text.upper() in _KEYWORD_VALUES:
                return Const(_KEYWORD_VALUES[text.upper()])
            return Ref(text)
        raise self._error(f"unexpected {text!r}" if text else "unexpected end")

    def _arguments(self) -> tuple[Node, ...]:
        if self._accept_op(")"):
            return ()
        args = [self._or()]
        while self._accept_op(","):
            args.append(self._or())
        self._expect(")")
        return tuple(args)

    def _expect(self, op: str) -> None:
        if not self._accept_op(op):
            raise self._error(f"expected {op!r}")


def parse(text: str) -> Node:
    """Parse expression text into a syntax tree."""
    return _Parser(text).parse()


def walk(node: Node) -> Iterator[Node]:
    """Yield the node and every node below it."""
    yield node
    match node:
        case Unary(_, operand):
            yield from walk(operand)
        case Binary(_, left, right):
            yield from walk(left)
            yield from walk(right)
        case Call(_, args):
            for arg in args:
                yield from walk(arg)
