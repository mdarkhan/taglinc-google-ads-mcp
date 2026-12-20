"""GAQL (Google Ads Query Language): a read-only validator and a safe query builder.

Search endpoints can't change anything, so validation is about clear errors, cost and
predictability, not about preventing writes:

- ``validate_readonly`` accepts exactly one ``SELECT … FROM <resource> [WHERE …]
  [ORDER BY …] [LIMIT n] [PARAMETERS …]`` statement following Google's grammar
  (https://developers.google.com/google-ads/api/docs/query/grammar), rejects everything else
  (``;``, comments, ``OR``, unknown characters, unbalanced quotes), caps ``LIMIT`` and returns
  a normalized query re-emitted from the parsed tokens, so what is sent is what was checked.
- ``Gaql`` builds queries for this server's own report tools from validated pieces (field
  names, enum values, literals); user text is never concatenated into a query.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final, Literal

MAX_LIMIT: Final = 10_000
MAX_SELECT_FIELDS: Final = 200
MAX_QUERY_CHARS: Final = 20_000

DATE_RANGES: Final = frozenset(
    {
        "TODAY",
        "YESTERDAY",
        "LAST_7_DAYS",
        "LAST_14_DAYS",
        "LAST_30_DAYS",
        "LAST_BUSINESS_WEEK",
        "LAST_MONTH",
        "LAST_WEEK_MON_SUN",
        "LAST_WEEK_SUN_SAT",
        "THIS_MONTH",
        "THIS_WEEK_MON_TODAY",
        "THIS_WEEK_SUN_TODAY",
    }
)
PARAMETERS: Final = frozenset({"include_drafts", "omit_unselected_resource_names"})
# Resources Google requires a LIMIT for (and that are expensive without one).
NEEDS_LIMIT: Final = frozenset({"change_event", "change_status"})

_KEYWORDS: Final = frozenset(
    {
        "SELECT", "FROM", "WHERE", "AND", "OR", "ORDER", "BY", "ASC", "DESC", "LIMIT",
        "PARAMETERS", "IN", "NOT", "LIKE", "CONTAINS", "ANY", "ALL", "NONE", "IS", "NULL",
        "DURING", "BETWEEN", "REGEXP_MATCH", "TRUE", "FALSE",
    }
)  # fmt: skip
_TOKEN_RE: Final = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<string>'(?:[^'\\\n\r]|\\[\\'"nrt])*'|"(?:[^"\\\n\r]|\\[\\'"nrt])*")
  | (?P<number>-?[0-9]+(?:\.[0-9]+)?)
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
  | (?P<op>!=|>=|<=|=|>|<)
  | (?P<punct>[(),])
    """,
    re.VERBOSE,
)
_FIELD_RE: Final = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_RESOURCE_RE: Final = re.compile(r"^[a-z][a-z0-9_]*$")
_ENUM_RE: Final = re.compile(r"^[A-Z][A-Z0-9_]*$")
_COMPARISON: Final = frozenset({"=", "!=", ">", ">=", "<", "<="})

TokenKind = Literal["string", "number", "name", "keyword", "op", "punct"]


class GaqlError(ValueError):
    """The query is not an acceptable read-only GAQL query. The message says why."""


@dataclass(frozen=True)
class Token:
    kind: TokenKind
    text: str
    pos: int


@dataclass(frozen=True)
class ValidatedQuery:
    query: str  # normalized; this exact text is sent to Google
    resource: str
    fields: tuple[str, ...]
    limit: int | None
    limit_added: bool = False  # True if the validator added LIMIT


def tokenize(query: str) -> list[Token]:
    if len(query) > MAX_QUERY_CHARS:
        raise GaqlError(f"The query is longer than {MAX_QUERY_CHARS} characters.")
    tokens: list[Token] = []
    pos = 0
    while pos < len(query):
        match = _TOKEN_RE.match(query, pos)
        if match is None:
            char = query[pos]
            what = "a quote that is never closed" if char in "'\"" else repr(char)
            raise GaqlError(
                f"Unexpected {what} at position {pos}. GAQL queries are a single SELECT "
                "statement; ';', comments and other symbols are not allowed."
            )
        kind = match.lastgroup
        text = match.group()
        if kind == "name" and text.upper() in _KEYWORDS:
            tokens.append(Token("keyword", text.upper(), pos))
        elif kind != "ws":
            tokens.append(Token(kind, text, pos))  # type: ignore[arg-type]
        pos = match.end()
    return tokens


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.i = 0
        self.out: list[str] = []

    # ---- token helpers ---------------------------------------------------------------
    def peek(self, offset: int = 0) -> Token | None:
        j = self.i + offset
        return self.tokens[j] if j < len(self.tokens) else None

    def at_keyword(self, *words: str) -> bool:
        token = self.peek()
        return token is not None and token.kind == "keyword" and token.text in words

    def take(self) -> Token:
        token = self.peek()
        if token is None:
            raise GaqlError("The query ends too early.")
        self.i += 1
        self.out.append(token.text)
        return token

    def expect_keyword(self, word: str) -> None:
        token = self.peek()
        if token is None or token.kind != "keyword" or token.text != word:
            found = "the end of the query" if token is None else repr(token.text)
            raise GaqlError(f"Expected {word} but found {found}.")
        self.take()

    def expect_punct(self, char: str) -> None:
        token = self.peek()
        if token is None or token.kind != "punct" or token.text != char:
            found = "the end of the query" if token is None else repr(token.text)
            raise GaqlError(f"Expected '{char}' but found {found}.")
        self.take()

    def field_name(self, what: str = "a field name") -> str:
        token = self.peek()
        if token is None or token.kind != "name" or not _FIELD_RE.fullmatch(token.text):
            found = "the end of the query" if token is None else repr(token.text)
            raise GaqlError(f"Expected {what} (e.g. campaign.name) but found {found}.")
        return self.take().text

    # ---- grammar -----------------------------------------------------------------------
    def literal(self) -> None:
        token = self.peek()
        if token is None:
            raise GaqlError("Expected a value but the query ends.")
        is_bool = token.kind == "keyword" and token.text in ("TRUE", "FALSE")
        is_enum = token.kind == "name" and _ENUM_RE.fullmatch(token.text) is not None
        if token.kind in ("string", "number") or is_bool or is_enum:
            self.take()
        else:
            raise GaqlError(f"Expected a value (string, number or ENUM) but found {token.text!r}.")

    def literal_list(self) -> None:
        self.expect_punct("(")
        self.literal()
        while self.at_comma():
            self.take()
            self.literal()
        self.expect_punct(")")

    def string_literal(self, operator: str) -> None:
        token = self.peek()
        if token is None or token.kind != "string":
            raise GaqlError(f"{operator} needs a quoted string.")
        self.take()

    def condition(self) -> None:  # noqa: PLR0912 - one branch per GAQL operator
        self.field_name()
        token = self.peek()
        if token is None:
            raise GaqlError("A WHERE condition is missing its operator.")
        if token.kind == "op" and token.text in _COMPARISON:
            self.take()
            self.literal()
        elif self.at_keyword("IS"):
            self.take()
            if self.at_keyword("NOT"):
                self.take()
            self.expect_keyword("NULL")
        elif self.at_keyword("NOT"):
            self.take()
            if self.at_keyword("IN"):
                self.take()
                self.literal_list()
            elif self.at_keyword("LIKE", "REGEXP_MATCH"):
                operator = self.take().text
                self.string_literal(operator)
            else:
                raise GaqlError("NOT must be followed by IN, LIKE or REGEXP_MATCH.")
        elif self.at_keyword("IN"):
            self.take()
            self.literal_list()
        elif self.at_keyword("LIKE", "REGEXP_MATCH"):
            operator = self.take().text
            self.string_literal(operator)
        elif self.at_keyword("CONTAINS"):
            self.take()
            if not self.at_keyword("ANY", "ALL", "NONE"):
                raise GaqlError("CONTAINS must be followed by ANY, ALL or NONE.")
            self.take()
            self.literal_list()
        elif self.at_keyword("DURING"):
            self.take()
            value = self.peek()
            if value is None or value.kind != "name" or value.text not in DATE_RANGES:
                raise GaqlError(
                    "DURING needs a date range such as LAST_30_DAYS. Allowed: "
                    + ", ".join(sorted(DATE_RANGES))
                    + ". For other ranges use BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'."
                )
            self.take()
        elif self.at_keyword("BETWEEN"):
            self.take()
            self.literal()
            self.expect_keyword("AND")
            self.literal()
        else:
            raise GaqlError(f"Unknown operator {token.text!r} in WHERE.")

    def at_comma(self) -> bool:
        token = self.peek()
        return token is not None and token.kind == "punct" and token.text == ","

    def select_list(self) -> list[str]:
        self.expect_keyword("SELECT")
        fields = [self.field_name()]
        while self.at_comma():
            self.take()
            fields.append(self.field_name())
        if len(fields) > MAX_SELECT_FIELDS:
            raise GaqlError(f"Select at most {MAX_SELECT_FIELDS} fields.")
        return fields

    def from_resource(self) -> str:
        self.expect_keyword("FROM")
        token = self.peek()
        if token is None or token.kind != "name" or not _RESOURCE_RE.fullmatch(token.text):
            raise GaqlError("FROM needs one resource name such as campaign or ad_group.")
        return self.take().text

    def where(self) -> None:
        self.take()  # WHERE
        self.condition()
        while self.at_keyword("AND", "OR"):
            if self.at_keyword("OR"):
                raise GaqlError("GAQL doesn't support OR. Use IN (...) or REGEXP_MATCH instead.")
            self.take()
            self.condition()

    def order_by(self) -> None:
        self.take()  # ORDER
        self.expect_keyword("BY")
        while True:
            self.field_name("a field to sort by")
            if self.at_keyword("ASC", "DESC"):
                self.take()
            if not self.at_comma():
                return
            self.take()

    def limit(self) -> int:
        self.take()  # LIMIT
        token = self.peek()
        if token is None or token.kind != "number" or not token.text.isdigit():
            raise GaqlError("LIMIT needs a positive whole number.")
        return int(self.take().text)

    def parameters(self) -> None:
        self.take()  # PARAMETERS
        self.parameter()
        while self.at_comma():
            self.take()
            self.parameter()

    def parse(self) -> tuple[str, list[str], int | None, int]:
        """Returns (resource, fields, limit, index in ``out`` where LIMIT goes)."""
        fields = self.select_list()
        resource = self.from_resource()
        if self.at_keyword("WHERE"):
            self.where()
        if self.at_keyword("ORDER"):
            self.order_by()
        limit: int | None = None
        if self.at_keyword("LIMIT"):
            limit = self.limit()
        limit_at = len(self.out)
        if self.at_keyword("PARAMETERS"):
            self.parameters()
        rest = self.peek()
        if rest is not None:
            raise GaqlError(f"Unexpected {rest.text!r} at position {rest.pos}.")
        return resource, fields, limit, limit_at

    def parameter(self) -> None:
        token = self.peek()
        if token is None or token.kind != "name" or token.text not in PARAMETERS:
            raise GaqlError("PARAMETERS allows: " + ", ".join(sorted(PARAMETERS)) + ".")
        self.take()
        op = self.peek()
        if op is None or op.text != "=":
            raise GaqlError("PARAMETERS needs name = true or false.")
        self.take()
        if not self.at_keyword("TRUE", "FALSE"):
            raise GaqlError("PARAMETERS values must be true or false.")
        self.take()
        self.out[-1] = self.out[-1].lower()  # Google's examples write include_drafts=true


def _join(parts: Sequence[str]) -> str:
    """Join token texts with single spaces, none before ``,``/``)`` or after ``(``.

    Works on whole tokens: a string literal's text includes its quotes, so a literal that
    contains ", " is never changed.
    """
    out: list[str] = []
    for part in parts:
        if out and part not in (",", ")") and out[-1] != "(":
            out.append(" ")
        out.append(part)
    return "".join(out)


def validate_readonly(
    query: str,
    *,
    max_limit: int = MAX_LIMIT,
    default_limit: int | None = None,
    allowed_resources: Iterable[str] | None = None,
) -> ValidatedQuery:
    """Check a free-form GAQL query and return it normalized. Raises ``GaqlError``."""
    tokens = tokenize(query)
    if not tokens:
        raise GaqlError("The query is empty.")
    parser = _Parser(tokens)
    resource, fields, limit, limit_at = parser.parse()
    if allowed_resources is not None and resource not in set(allowed_resources):
        raise GaqlError(f"Queries on {resource} are not allowed here.")
    if limit is not None and not 1 <= limit <= max_limit:
        raise GaqlError(f"LIMIT must be between 1 and {max_limit}.")
    out = list(parser.out)
    added = False
    if limit is None:
        if resource in NEEDS_LIMIT and default_limit is None:
            raise GaqlError(f"Queries on {resource} need a LIMIT (at most {max_limit}).")
        if default_limit is not None:
            limit = min(default_limit, max_limit)
            out[limit_at:limit_at] = ["LIMIT", str(limit)]
            added = True
    return ValidatedQuery(
        query=_join(out),
        resource=resource,
        fields=tuple(fields),
        limit=limit,
        limit_added=added,
    )


# ---- builder ---------------------------------------------------------------------------
def check_field(name: str) -> str:
    if not _FIELD_RE.fullmatch(name):
        raise GaqlError(f"Not a valid GAQL field name: {name!r}")
    return name


def check_enum(value: str) -> str:
    if not _ENUM_RE.fullmatch(value):
        raise GaqlError(f"Not a valid enum value: {value!r}")
    return value


def quote(value: str) -> str:
    """A GAQL string literal with backslash, quote and newline escapes."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f"'{escaped}'"


def literal(value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return repr(value)
    return quote(value)


def eq(name: str, value: str | int | float | bool) -> str:
    return f"{check_field(name)} = {literal(value)}"


def enum_eq(name: str, value: str) -> str:
    return f"{check_field(name)} = {check_enum(value)}"


def enum_in(name: str, values: Iterable[str], *, negate: bool = False) -> str:
    items = ", ".join(check_enum(v) for v in values)
    if not items:
        raise GaqlError("IN needs at least one value.")
    return f"{check_field(name)} {'NOT IN' if negate else 'IN'} ({items})"


def id_in(name: str, values: Iterable[int | str]) -> str:
    items = [str(v) for v in values]
    if not items or not all(i.isdigit() for i in items):
        raise GaqlError("IDs must be numbers.")
    return f"{check_field(name)} IN ({', '.join(items)})"


def during(name: str, date_range: str) -> str:
    if date_range not in DATE_RANGES:
        raise GaqlError(f"Unknown date range {date_range!r}.")
    return f"{check_field(name)} DURING {date_range}"


def between_dates(name: str, start: date, end: date) -> str:
    if end < start:
        raise GaqlError("The end date is before the start date.")
    return f"{check_field(name)} BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'"


def compare(name: str, operator: str, value: int | float) -> str:
    if operator not in _COMPARISON:
        raise GaqlError(f"Unknown comparison {operator!r}.")
    return f"{check_field(name)} {operator} {literal(value)}"


@dataclass
class Gaql:
    """A query built from validated pieces; ``build()`` also runs the validator."""

    select: Sequence[str]
    resource: str
    where: list[str] = field(default_factory=list)
    order_by: list[tuple[str, bool]] = field(default_factory=list)  # (field, descending)
    limit: int | None = None

    def build(self) -> str:
        if not self.select:
            raise GaqlError("Select at least one field.")
        if not _RESOURCE_RE.fullmatch(self.resource):
            raise GaqlError(f"Not a valid resource: {self.resource!r}")
        parts = [
            "SELECT " + ", ".join(check_field(f) for f in self.select),
            "FROM " + self.resource,
        ]
        if self.where:
            parts.append("WHERE " + " AND ".join(self.where))
        if self.order_by:
            parts.append(
                "ORDER BY "
                + ", ".join(f"{check_field(f)} {'DESC' if d else 'ASC'}" for f, d in self.order_by)
            )
        if self.limit is not None:
            parts.append(f"LIMIT {int(self.limit)}")
        return validate_readonly(" ".join(parts)).query
