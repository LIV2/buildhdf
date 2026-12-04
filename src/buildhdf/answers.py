"""Unattended answers for ask* functions, from a job file (YAML).

Example::

    settings:
      user-level: 2           # 0 novice, 1 average, 2 expert
      language: english
      pretend: false

    system:                   # what (getversion) and (database ...) report
      kickstart: "40.68"      # versions must be quoted
      vblank: 50
      cpu: 68020

    answer:
      - function: askbool                       # optional: limit to one ask function
        prompt: 'Select "Install Release 3.1"'  # optional: regex searched in the prompt
        nth: 1                                  # optional: only the nth matching call
        always: false                           # also apply when not shown (novice)
        value: 1

Values: askbool takes true/false, 1/0 or a choice label, and so does startup (the
expert-mode confirmation of its S:User-Startup change, when it has a prompt). askchoice
takes an index or a label. askoptions takes a bitmask or a list of labels and
indexes. askstring, askdir and askfile take a string, asknumber an integer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Question:
    function: str
    prompt: str
    help: str = ""
    choices: list = field(default_factory=list)
    default: object = None
    shown: bool = True
    answer: object = None
    source: str = "default"  # "default" or "answers"
    line: int = 0


@dataclass
class AnswerRule:
    value: object
    function: str | None = None
    prompt: re.Pattern | None = None
    nth: int | None = None
    always: bool = False
    hits: int = 0

    def matches(self, q: Question) -> bool:
        if self.function and self.function != q.function:
            return False
        if self.prompt and not self.prompt.search(q.prompt):
            return False
        return True


class Answers:
    def __init__(self, rules=None, settings=None, system=None):
        self.rules: list[AnswerRule] = rules or []
        self.settings: dict = settings or {}
        self.system: dict = system or {}

    @classmethod
    def load(cls, path: str | Path) -> "Answers":
        from . import config

        return cls.from_dict(config.load(str(path)))

    @classmethod
    def from_dict(cls, data: dict) -> "Answers":
        rules = []
        for i, entry in enumerate(data.get("answer", [])):
            if "value" not in entry:
                raise ValueError(f"answer #{i + 1} has no value")
            prompt = entry.get("prompt")
            rules.append(
                AnswerRule(
                    value=entry["value"],
                    function=entry.get("function"),
                    prompt=re.compile(prompt, re.IGNORECASE | re.DOTALL) if prompt else None,
                    nth=entry.get("nth"),
                    always=bool(entry.get("always", False)),
                )
            )
        return cls(rules, dict(data.get("settings", {})), dict(data.get("system", {})))

    def find(self, q: Question):
        """Return the matching rule's value, or None if no rule matches."""
        for rule in self.rules:
            if not rule.matches(q):
                continue
            if not q.shown and not rule.always:
                continue
            rule.hits += 1
            if rule.nth is not None and rule.hits != rule.nth:
                continue
            return rule.value
        return None
