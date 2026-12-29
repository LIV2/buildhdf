"""Changing one thing in a YAML file and leaving the rest of its text alone.

Build files are written by hand and full of comments, which loading and dumping
them would lose. Here the parser only says where a value is in the text, and that
piece is replaced. Every edit is checked: the new text must load as the old data
with just that change, else EditError is raised and nothing changes.

A path is a tuple of keys and indexes: ("target", "partition", 0, "size").
"""

from __future__ import annotations

import copy
import json
import re

import yaml


class EditError(ValueError):
    pass


def load(text: str) -> dict:
    data = yaml.safe_load(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise EditError("expected a mapping at the top level")
    return data


# ------------------------------------------------------------------ writing values


def flow(value) -> str:
    """A value on one line, as it is written inside [...] and {...} too."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{flow(k)}: {flow(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(flow(v) for v in value) + "]"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return yaml.safe_dump(value).split("\n")[0]
    text = str(value)
    if ":" not in text and "#" not in text:  # Amiga paths are quoted, as people write them
        try:
            if yaml.safe_load(f"[{text}]") == [text] and yaml.safe_load(f"k: {text}") == {"k": text}:
                return text
        except yaml.YAMLError:
            pass
    elif re.match(r"https?://[^\s,\[\]{}#\"']+$", text) and not text.endswith(":"):
        return text
    return json.dumps(text, ensure_ascii=False)


def _entry(key, value, indent: int) -> list[str]:
    """The lines of ``key: value``: a list of mappings gets a line for each."""
    pad = " " * indent
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        return [f"{pad}{flow(key)}:"] + [f"{pad}  - {flow(v)}" for v in value]
    if isinstance(value, dict) and value:
        out = [f"{pad}{flow(key)}:"]
        for k, v in value.items():
            out += _entry(k, v, indent + 2)
        return out
    return [f"{pad}{flow(key)}: {flow(value)}"]


def _item(value, indent: int) -> list[str]:
    """The lines of a ``- value`` list item, a mapping's keys below each other."""
    pad = " " * indent
    if isinstance(value, dict) and value:
        lines = [line for k, v in value.items() for line in _entry(k, v, indent + 2)]
        return [f"{pad}- {lines[0].lstrip()}"] + lines[1:]
    return [f"{pad}- {flow(value)}"]


# ------------------------------------------------------------------ finding values


def _child(node, key):
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if k.value == str(key):
                return k, v
    elif isinstance(node, yaml.SequenceNode) and isinstance(key, int) and 0 <= key < len(node.value):
        return None, node.value[key]
    return None, None


def _find(text: str, path: tuple):
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    for key in path:
        node = _child(node, key)[1]
        if node is None:
            return None
    return node


def _end(node) -> int:
    """Where a value's text ends. A block's own end mark is after the comments
    that follow it, so its last value's is used."""
    if isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        return _end(last[1] if isinstance(last, tuple) else last)
    return node.end_mark.index


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _line_end(text: str, index: int) -> int:
    """After the line break of the line ``index`` is on (a block scalar's end is
    already the start of the next line)."""
    if index and text[index - 1] == "\n":
        return index
    end = text.find("\n", index)
    return len(text) if end < 0 else end + 1


def _insert_lines(text: str, index: int, lines: list[str]) -> str:
    before = text[:index]
    if before and not before.endswith("\n"):
        before += "\n"
    return before + "\n".join(lines) + "\n" + text[index:]


def line_of(text: str, path: tuple) -> int:
    """The line (from 0) a value is on, or 0."""
    try:
        node = _find(text, path)
    except yaml.YAMLError:
        return 0
    return node.start_mark.line if node is not None else 0


def _is_block(node) -> bool:
    return isinstance(node, yaml.CollectionNode) and not node.flow_style and bool(node.value)


# ------------------------------------------------------------------ the edits


def _get(data, path):
    for key in path:
        data = data[key]
    return data


def _checked(text: str, expected) -> str:
    try:
        same = load(text) == expected
    except (yaml.YAMLError, EditError, RecursionError):  # (a list that is in itself)
        same = False
    if not same:
        raise EditError("This part of the file is written in a way the form can't change. "
                        "Edit it on the YAML page.")
    return text


def _replace(text: str, path: tuple, value) -> str:
    """Write a new value where the old one is."""
    node = _find(text, path)
    start, end = node.start_mark.index, _end(node)
    if not _is_block(node):
        new = flow(value)
        gap = " " if start and text[start - 1] in ":-" else ""  # an empty value: "key:"
        return text[:start] + gap + new + text[end:]
    # a block: written again below its key, or after its dash
    parent = _find(text, path[:-1])
    if isinstance(parent, yaml.MappingNode) and not parent.flow_style:
        key = _child(parent, path[-1])[0]
        first = _line_start(text, key.start_mark.index)
        if text[first:key.start_mark.index].strip():  # "- key:" on the dash's line
            lines = _entry(path[-1], value, key.start_mark.column)
            lines[0] = lines[0].lstrip()
            first = key.start_mark.index
        else:
            lines = _entry(path[-1], value, key.start_mark.column)
        return _insert_text(text, first, _line_end(text, end), lines)
    if isinstance(parent, yaml.SequenceNode) and not parent.flow_style:
        first = _line_start(text, start)
        return _insert_text(text, first, _line_end(text, end), _item(value, parent.start_mark.column))
    return text[:start] + flow(value) + text[end:]


def _insert_text(text: str, start: int, end: int, lines: list[str]) -> str:
    return text[:start] + "\n".join(lines) + "\n" + text[end:]


def set_value(text: str, path: tuple, value) -> str:
    """Set the value at ``path``; the mappings on the way are made if needed."""
    data = load(text)
    expected = copy.deepcopy(data)
    here, depth = expected, 0
    while depth < len(path) - 1:  # as far as the path exists and holds something
        nxt = here.get(path[depth]) if isinstance(here, dict) else here[path[depth]]
        if nxt is None or nxt == {}:
            break
        here, depth = nxt, depth + 1
    if not isinstance(here, (dict, list)):
        raise EditError(f"{path[depth - 1]}: expected a mapping")
    new = value
    for key in reversed(path[depth + 1:]):
        new = {key: new}
    key, parent = path[depth], path[:depth]
    exists = isinstance(here, list) or key in here
    if exists and here[key] == new and type(here[key]) is type(new):
        return text
    here[key] = copy.deepcopy(new)
    if exists:
        node = _find(text, parent + (key,))
        if isinstance(new, (dict, list)) and new and not _is_block(node) and not parent:
            # "step: []" at the top level becomes a list with a line for each item
            k = _child(_find(text, ()), key)[0]
            out = _insert_text(text, k.start_mark.index, _line_end(text, _end(node)), _entry(key, new, 0))
        else:
            out = _replace(text, parent + (key,), new)
        return _checked(out, expected)
    node = _find(text, parent)
    if node is None or (not parent and not node.value):  # an empty file
        out = _insert_lines(text, len(text), _entry(key, new, 0))
    elif _is_block(node):
        out = _insert_lines(text, _line_end(text, _end(node)), _entry(key, new, node.start_mark.column))
    else:
        out = _replace(text, parent, _get(expected, parent))
    return _checked(out, expected)


def delete(text: str, path: tuple) -> str:
    """Remove a key or a list item, with the comment right above an item."""
    expected = load(text)
    parent = _get(expected, path[:-1])
    if isinstance(parent, dict) and path[-1] not in parent:
        return text
    del parent[path[-1]]
    node = _find(text, path[:-1])
    if not parent and len(path) > 1:  # nothing left in it: the key above goes, or an empty list stays
        if isinstance(parent, dict) and isinstance(path[-2], str):
            return delete(text, path[:-1])
        return _checked(_replace_block_flow(text, path[:-1], parent), expected)
    if not _is_block(node):
        return _checked(_replace(text, path[:-1], parent), expected)
    if isinstance(node, yaml.SequenceNode):
        start, end = _item_span(text, node, path[-1])
        return _checked(text[:start] + text[end:], expected)
    key, value = _child(node, path[-1])
    start, end = _line_start(text, key.start_mark.index), _line_end(text, _end(value))
    if text[start:key.start_mark.index].strip():  # "- key: value" on the dash's line
        return _checked(_replace(text, path[:-1], parent), expected)
    return _checked(text[:start] + text[end:], expected)


def _replace_block_flow(text: str, path: tuple, value) -> str:
    """``key:`` and the block below it as ``key: []``."""
    node = _find(text, path)
    if not _is_block(node):
        return _replace(text, path, value)
    key = _child(_find(text, path[:-1]), path[-1])[0]
    if key is None:
        raise EditError("Edit it on the YAML page.")
    return _insert_text(text, key.start_mark.index, _line_end(text, _end(node)), [f"{flow(path[-1])}: {flow(value)}"])


def _item_span(text: str, node, index: int) -> tuple[int, int]:
    """The lines of a block list's item, from the comment lines right above it. A
    commented-out item ("# - include: x") is not a comment on the next one."""
    item = node.value[index]
    start = _line_start(text, item.start_mark.index)
    while text[start:].split("\n", 1)[0].strip() == "" or not text[start:].lstrip(" ").startswith("-"):
        if start == 0:  # "-" on a line above its value
            raise EditError("Edit it on the YAML page.")
        start = _line_start(text, start - 1)
    end = _line_end(text, _end(item))
    pad = " " * node.start_mark.column
    top = start
    while top > 0:
        above = _line_start(text, top - 1)
        line = text[above:top]
        if not line.startswith(pad + "#") or re.match(r"\s*#\s*(- |\w[\w-]*:\s)", line):
            break
        top = above
    return top, end


def insert_item(text: str, path: tuple, index: int, value) -> str:
    """Put ``value`` in the list at ``path`` before item ``index``."""
    expected = load(text)
    items = _get(expected, path) if _exists(expected, path) else None
    if not items:
        return set_value(text, path, [value])
    items.insert(index, copy.deepcopy(value))
    node = _find(text, path)
    if not _is_block(node):
        return _checked(_replace(text, path, items), expected)
    at = _item_span(text, node, index)[0] if index < len(node.value) \
        else _line_end(text, _end(node))
    return _checked(_insert_lines(text, at, _item(value, node.start_mark.column)), expected)


def move_item(text: str, path: tuple, index: int, to: int) -> str:
    """Move a list's item so that it becomes number ``to``."""
    expected = load(text)
    items = _get(expected, path)
    if index == to:
        return text
    items.insert(to, items.pop(index))
    node = _find(text, path)
    if not _is_block(node):
        return _checked(_replace(text, path, items), expected)
    start, end = _item_span(text, node, index)
    if to < index:
        at = _item_span(text, node, to)[0]
    else:
        at = _item_span(text, node, to)[1]
    block = text[start:end]
    if not block.endswith("\n"):
        block += "\n"
    if at <= start:
        out = text[:at] + block + text[at:start] + text[end:]
    else:
        between = text[end:at]
        if not between.endswith("\n"):
            between += "\n"
        out = text[:start] + between + block + text[at:]
    return _checked(out, expected)


def _exists(data, path) -> bool:
    try:
        _get(data, path)
        return True
    except (KeyError, IndexError, TypeError):
        return False
