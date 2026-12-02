"""AmigaDOS wildcard patterns translated to Python regular expressions.

  ?        any single character
  #p       zero or more of p (p = a character, a [class] or a (group))
  #?       any string
  *        any string (DOS "wildstar")
  (a|b)    alternation
  ~p       anything that does not match p
  [abc]    character class, [a-z] ranges, [~abc] negated
  %        the empty string
  'c       the literal character c

Matching is case-insensitive and anchored to the whole name.

Limitation: ``~p`` is exact when it covers the rest of the pattern (``~(#?.info)``,
``~(Locale)``), which is how scripts use it. For ``~p`` followed by more pattern
``r``, it is approximated as "the remaining name ends with something matching r and
does not match p followed by r".
"""

from __future__ import annotations

import functools
import re


class PatternError(ValueError):
    pass


class _Parser:
    def __init__(self, pat: str):
        self.p = pat
        self.i = 0

    def peek(self):
        return self.p[self.i] if self.i < len(self.p) else None

    def take(self):
        c = self.peek()
        self.i += 1
        return c

    def parse_alternatives(self, closing: str | None) -> str:
        alts = [self.parse_sequence(closing)]
        while self.peek() == "|":
            self.take()
            alts.append(self.parse_sequence(closing))
        return "|".join(alts) if len(alts) > 1 else alts[0]

    def parse_sequence(self, closing: str | None) -> str:
        parts = []
        while True:
            c = self.peek()
            if c is None or c == "|" or (closing is not None and c == closing):
                break
            if c == "~":
                self.take()
                negated = self.parse_item()
                rest = self.parse_sequence(closing)
                parts.append(f"(?:(?!(?:{negated}){rest}$).*?){rest}" if rest else f"(?!(?:{negated})$).*")
                break
            parts.append(self.parse_item())
        return "".join(parts)

    def parse_item(self) -> str:
        c = self.take()
        if c is None:
            raise PatternError("pattern ends unexpectedly")
        if c == "?":
            return "."
        if c == "*":
            return ".*"
        if c == "%":
            return ""
        if c == "#":
            inner = self.parse_item()
            return f"(?:{inner})*"
        if c == "(":
            inner = self.parse_alternatives(")")
            if self.take() != ")":
                raise PatternError("missing ')'")
            return f"(?:{inner})"
        if c == "[":
            return self.parse_class()
        if c == "'":
            nxt = self.take()
            if nxt is None:
                raise PatternError("pattern ends after '")
            return re.escape(nxt)
        if c == "~":
            # a negation inside an item position, e.g. #~x
            return f"(?!{self.parse_item()})."
        return re.escape(c)

    def parse_class(self) -> str:
        out = ["["]
        if self.peek() == "~":
            self.take()
            out.append("^")
        first = True
        while True:
            c = self.take()
            if c is None:
                raise PatternError("missing ']'")
            if c == "]" and not first:
                break
            first = False
            if c == "'":
                out.append(re.escape(self.take() or ""))
            elif c in "\\^[]":
                out.append("\\" + c)
            else:
                out.append(c)  # '-' stays raw so ranges like a-z work
        out.append("]")
        return "".join(out)


@functools.lru_cache(maxsize=512)
def compile_pattern(pattern: str) -> re.Pattern:
    parser = _Parser(pattern)
    body = parser.parse_alternatives(None)
    if parser.i < len(pattern):
        raise PatternError(f"unexpected {pattern[parser.i]!r} in pattern {pattern!r}")
    return re.compile(f"(?:{body})\\Z", re.IGNORECASE | re.DOTALL)


def match(pattern: str, name: str) -> bool:
    return compile_pattern(pattern).match(name) is not None


def is_wild(pattern: str) -> bool:
    """True if the pattern has any wildcard characters."""
    return any(c in pattern for c in "?#()|~[]%*'")
