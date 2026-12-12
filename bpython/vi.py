"""A small vi-style line editor state machine.

This module is deliberately frontend independent: it receives one key
at a time together with the current line and cursor offset, and returns
the new line/cursor plus any action (such as "execute this line" or
"move through the history") that the frontend should perform.

Modes:

* ``NORMAL``  - commands and motions (``h``, ``j``, ``w``, ``dd`` ...)
* ``INSERT``  - text is inserted; the frontend handles the keys that
  insert characters (so completion, bracket matching, etc. keep working)
  and only ``<ESC>`` is intercepted here
* ``REPLACE`` - typed characters overwrite the character under the cursor
* ``VISUAL``  - characterwise selection extended with the normal motions

Only a single logical line is edited, so multi-line motions are mapped
onto the history (``j``/``k``/``gg``/``G``) or the ends of the line
(``dj`` is treated like ``dd``).  The yank register is characterwise.

Key names follow the curtsies frontend (for example ``"<ESC>"`` or
``"<LEFT>"``); the common urwid key names (``"esc"``, ``"left"`` ...)
are accepted as aliases so other frontends can reuse this module.
"""

from dataclasses import dataclass
from enum import Enum


class ViMode(Enum):
    NORMAL = "NORMAL"
    INSERT = "INSERT"
    REPLACE = "REPLACE"
    VISUAL = "VISUAL"


# action_arg is a count (int) for history/execute actions, a query
# string for a fresh search, or a (query, count) tuple when repeating
# a search with ``n``/``N``.
ActionArg = int | str | tuple[str, int] | None


@dataclass
class ViResult:
    handled: bool
    line: str
    cursor_offset: int
    mode: ViMode
    action: str | None = None
    action_arg: ActionArg = None


_ENTER_KEYS = ("\n", "\r", "<PADENTER>", "<Ctrl-j>", "<Ctrl-m>")
_ESC_KEYS = ("<ESC>", "<Ctrl-[>")
_KEY_ALIASES = {
    "esc": "<ESC>",
    "left": "<LEFT>",
    "right": "<RIGHT>",
    "up": "<UP>",
    "down": "<DOWN>",
    "home": "<HOME>",
    "end": "<END>",
    "backspace": "<BACKSPACE>",
    "delete": "<DELETE>",
    "tab": "<TAB>",
    "enter": "\n",
    "space": " ",
    "ctrl [": "<ESC>",
}
_MOTION_KEYS = ("h", "l", "w", "e", "b", "0", "^", "$")
_FIND_KEYS = ("f", "F", "t", "T")
_OPERATORS = ("d", "c", "y")


def _normalize_key(key: str) -> str:
    key = _KEY_ALIASES.get(key, key)
    if key == "<SPACE>":
        return " "
    return key


def _char_class(char: str) -> int:
    if char.isspace():
        return 0
    if char.isalnum() or char == "_":
        return 1
    return 2


def _first_nonblank(line: str) -> int:
    for i, char in enumerate(line):
        if not char.isspace():
            return i
    return 0


def _word_forward_once(line: str, pos: int) -> int:
    n = len(line)
    if pos >= n:
        return n
    i = pos + 1
    cls = _char_class(line[pos])
    if cls:
        while i < n and _char_class(line[i]) == cls:
            i += 1
    while i < n and _char_class(line[i]) == 0:
        i += 1
    return i


def _word_end_once(line: str, pos: int) -> int:
    n = len(line)
    if pos >= n - 1:
        return max(0, n - 1)
    i = pos + 1
    while i < n and _char_class(line[i]) == 0:
        i += 1
    if i >= n:
        return max(0, n - 1)
    cls = _char_class(line[i])
    while i + 1 < n and _char_class(line[i + 1]) == cls:
        i += 1
    return i


def _word_back_once(line: str, pos: int) -> int:
    if pos <= 0:
        return 0
    i = pos - 1
    while i >= 0 and _char_class(line[i]) == 0:
        i -= 1
    if i < 0:
        return 0
    cls = _char_class(line[i])
    while i - 1 >= 0 and _char_class(line[i - 1]) == cls:
        i -= 1
    return i


class ViEditor:
    """Stateful vi editing machine for a single line."""

    def __init__(self, mode: ViMode = ViMode.NORMAL) -> None:
        self.mode = mode
        self._init_state()

    def _init_state(self) -> None:
        self.register = ""
        self._count_before = ""
        self._count_after = ""
        self._operator: str | None = None
        self._pending_find: str | None = None
        self._pending_g = False
        self._pending_r = False
        self._anchor: int | None = None
        self._search_query: str | None = None
        self._search_dir = 1
        self._last_search: tuple[int, str] | None = None
        self._last_find: tuple[str, str] | None = None
        self._undo_stack: list[tuple[str, int]] = []
        self._insert_snapshot: tuple[str, int] | None = None

    @property
    def mode_label(self) -> str:
        return self.mode.value

    def reset(self) -> None:
        """Forget everything, including the register."""
        self.mode = ViMode.NORMAL
        self._init_state()

    def new_line(self) -> None:
        """Reset per-line state, keeping the register and last search."""
        register = self.register
        last_search = self._last_search
        last_find = self._last_find
        self.mode = ViMode.NORMAL
        self._init_state()
        self.register = register
        self._last_search = last_search
        self._last_find = last_find

    # -- helpers -------------------------------------------------------

    def _result(
        self,
        line: str,
        cursor: int,
        handled: bool = True,
        action: str | None = None,
        action_arg: ActionArg = None,
    ) -> ViResult:
        return ViResult(handled, line, cursor, self.mode, action, action_arg)

    @staticmethod
    def _clamp_normal(line: str, cursor: int) -> int:
        if not line:
            return 0
        return min(max(0, cursor), len(line) - 1)

    def _clear_pending(self) -> None:
        self._count_before = ""
        self._count_after = ""
        self._operator = None
        self._pending_find = None
        self._pending_g = False
        self._pending_r = False

    def _count(self) -> int:
        before = int(self._count_before) if self._count_before else 1
        after = int(self._count_after) if self._count_after else 1
        return before * after

    def _push_undo(self, snapshot: tuple[str, int]) -> None:
        if not self._undo_stack or self._undo_stack[-1] != snapshot:
            self._undo_stack.append(snapshot)

    def _motion_range(
        self,
        motion: str,
        line: str,
        cursor: int,
        count: int,
        find_char: str | None = None,
    ) -> tuple[int, int, int] | None:
        """Return (plain_cursor_target, range_start, range_end) or None."""
        n = len(line)
        cursor = (
            self._clamp_normal(line, cursor)
            if self._operator or self.mode == ViMode.VISUAL
            else cursor
        )
        if motion in ("h", "<LEFT>"):
            target = max(0, cursor - count)
            return target, target, cursor
        if motion in ("l", "<RIGHT>"):
            end = min(n, cursor + count)
            target = max(cursor, min(end, max(0, n - 1))) if n else 0
            return target, cursor, end
        if motion == "<HOME>" or motion == "0":
            return 0, 0, cursor
        if motion == "^":
            target = _first_nonblank(line)
            return target, target, cursor
        if motion in ("$", "<END>"):
            return max(0, n - 1), cursor, n
        if motion == "gg":
            return 0, 0, cursor
        if motion == "G":
            return max(0, n - 1), cursor, n
        if motion == "w":
            target = cursor
            for _ in range(count):
                target = _word_forward_once(line, target)
            plain = min(target, max(0, n - 1)) if n else 0
            return plain, cursor, min(target, n)
        if motion == "e":
            target = cursor
            for _ in range(count):
                target = _word_end_once(line, target)
            return target, cursor, min(n, target + 1) if n else 0
        if motion == "b":
            target = cursor
            for _ in range(count):
                target = _word_back_once(line, target)
            return target, target, cursor
        if motion in ("f", "F", "t", "T") and find_char is not None:
            target = cursor
            for _ in range(count):
                if motion in ("f", "t"):
                    found = line.find(find_char, target + 1)
                    if found == -1:
                        return cursor, cursor, cursor
                    target = found if motion == "f" else found - 1
                else:
                    found = line.rfind(find_char, 0, target)
                    if found == -1:
                        return cursor, cursor, cursor
                    target = found if motion == "F" else found + 1
            if motion == "f":
                return target, cursor, min(n, target + 1)
            if motion == "t":
                return target, cursor, target + 1
            if motion == "F":
                return target, target, cursor
            return target, target, cursor
        return None

    def _operate(
        self,
        operator: str,
        line: str,
        cursor: int,
        start: int,
        end: int,
        end_motion: str | None = None,
    ) -> tuple[str, int]:
        """Apply d/c/y to the half-open range [start, end)."""
        n = len(line)
        start = min(max(0, start), n)
        end = min(max(start, end), n)
        text = line[start:end]
        if operator == "y":
            if text:
                self.register = text
            if end_motion not in ("$", "<END>", "G"):
                cursor = start
            return line, self._clamp_normal(line, cursor)
        # delete (and, for c, fall through to insert mode)
        if text or operator == "c":
            self.register = text
        new_line = line[:start] + line[end:]
        if operator == "c":
            self._insert_snapshot = (line, cursor)
            self.mode = ViMode.INSERT
            return new_line, start
        self._push_undo((line, cursor))
        return new_line, self._clamp_normal(new_line, start)

    def _enter_insert(
        self, line: str, cursor: int, new_cursor: int | None = None
    ) -> tuple[str, int]:
        self._insert_snapshot = (line, cursor)
        self.mode = ViMode.INSERT
        return line, cursor if new_cursor is None else new_cursor

    def _leave_insert(self, line: str, cursor: int) -> tuple[str, int]:
        if self._insert_snapshot is not None and self._insert_snapshot[0] != line:
            self._push_undo(self._insert_snapshot)
        self._insert_snapshot = None
        self.mode = ViMode.NORMAL
        self._anchor = None
        stepped = cursor - 1 if cursor > 0 else cursor
        return line, self._clamp_normal(line, stepped)

    # -- main entry point ----------------------------------------------

    def feed(self, key: str, line: str, cursor_offset: int) -> ViResult:
        key = _normalize_key(key)
        if self._search_query is not None:
            return self._feed_search(key, line, cursor_offset)
        if self.mode == ViMode.INSERT:
            return self._feed_insert(key, line, cursor_offset)
        if self.mode == ViMode.REPLACE:
            return self._feed_replace(key, line, cursor_offset)
        if self.mode == ViMode.VISUAL:
            return self._feed_visual(key, line, cursor_offset)
        return self._feed_normal(key, line, cursor_offset)

    def _feed_search(self, key: str, line: str, cursor: int) -> ViResult:
        assert self._search_query is not None
        if key in _ESC_KEYS:
            self._search_query = None
            return self._result(line, cursor)
        if key in _ENTER_KEYS:
            query = self._search_query
            direction = self._search_dir
            self._search_query = None
            self._last_search = (direction, query)
            action = "search_forward" if direction > 0 else "search_backward"
            return self._result(line, cursor, action=action, action_arg=query)
        if key == "<BACKSPACE>":
            self._search_query = self._search_query[:-1]
            return self._result(line, cursor)
        if len(key) == 1:
            self._search_query += key
            return self._result(line, cursor)
        # swallow other special keys while searching
        return self._result(line, cursor)

    def _feed_insert(self, key: str, line: str, cursor: int) -> ViResult:
        if key in _ESC_KEYS:
            new_line, new_cursor = self._leave_insert(line, cursor)
            return self._result(new_line, new_cursor)
        # Everything else (typing, enter, tab completion, arrows, ...)
        # is left to the frontend's normal insert-mode handling.
        return self._result(line, cursor, handled=False)

    def _feed_replace(self, key: str, line: str, cursor: int) -> ViResult:
        if key in _ESC_KEYS:
            new_line, new_cursor = self._leave_insert(line, cursor)
            return self._result(new_line, new_cursor)
        if key in _ENTER_KEYS:
            new_line, new_cursor = self._leave_insert(line, cursor)
            return self._result(new_line, new_cursor, action="execute")
        if key == "<BACKSPACE>":
            if cursor > 0:
                line = line[: cursor - 1] + line[cursor:]
                cursor -= 1
            return self._result(line, cursor)
        if len(key) == 1:
            if cursor < len(line):
                line = line[:cursor] + key + line[cursor + 1 :]
            else:
                line += key
            return self._result(line, cursor + 1)
        return self._result(line, cursor, handled=False)

    # -- normal mode -----------------------------------------------------

    def _feed_normal(self, key: str, line: str, cursor: int) -> ViResult:
        cursor = self._clamp_normal(line, cursor)

        if self._pending_r:
            self._pending_r = False
            self._clear_pending()
            if len(key) == 1 and line:
                self._push_undo((line, cursor))
                line = line[:cursor] + key + line[cursor + 1 :]
            return self._result(line, cursor)

        if self._pending_find is not None:
            kind = self._pending_find
            self._pending_find = None
            if key in _ESC_KEYS or len(key) != 1:
                self._clear_pending()
                return self._result(line, cursor)
            self._last_find = (kind, key)
            return self._do_motion(kind, line, cursor, find_char=key)

        if self._pending_g:
            self._pending_g = False
            if key != "g":
                self._clear_pending()
                return self._result(line, cursor)
            if self._operator is None:
                # on a single-line prompt gg jumps to the oldest
                # history entry (G jumps back to the newest one)
                count = self._count()
                self._clear_pending()
                return self._result(
                    line, cursor, action="history_first", action_arg=count
                )
            return self._do_motion("gg", line, cursor)

        if key in _ESC_KEYS:
            self._clear_pending()
            return self._result(line, cursor)

        if key in _ENTER_KEYS:
            self._clear_pending()
            return self._result(line, cursor, action="execute")

        if key == "<UP>":
            count = self._count()
            had_operator = self._operator is not None
            self._clear_pending()
            if had_operator:
                return self._result(line, cursor)
            return self._result(line, cursor, action="history_up", action_arg=count)
        if key == "<DOWN>":
            count = self._count()
            had_operator = self._operator is not None
            self._clear_pending()
            if had_operator:
                return self._result(line, cursor)
            return self._result(line, cursor, action="history_down", action_arg=count)

        # counts: "0" is a motion unless a count is already being typed
        active = self._count_after if self._operator else self._count_before
        if key.isdigit() and not (key == "0" and not active):
            if self._operator:
                self._count_after = (self._count_after + key)[:6]
            else:
                self._count_before = (self._count_before + key)[:6]
            return self._result(line, cursor)

        if key in ("<LEFT>", "<RIGHT>", "<HOME>", "<END>", "<BACKSPACE>"):
            motion = {
                "<LEFT>": "h",
                "<RIGHT>": "l",
                "<HOME>": "0",
                "<END>": "$",
                "<BACKSPACE>": "h",
            }[key]
            return self._do_motion(motion, line, cursor)
        if key == "<DELETE>":
            if self._operator:
                self._clear_pending()
                return self._result(line, cursor)
            count = self._count()
            self._clear_pending()
            new_line, new_cursor = self._delete_at(line, cursor, count)
            return self._result(new_line, new_cursor)
        if len(key) > 1:
            # Function keys, Tab, control keys, ... keep their usual
            # frontend meaning, but cancel any pending vi command.
            self._clear_pending()
            return self._result(line, cursor, handled=False)

        # single printable character from here on
        if key == " ":
            return self._do_motion("l", line, cursor)
        if key in ("j", "k"):
            count = self._count()
            if self._operator:
                operator = self._operator
                self._clear_pending()
                new_line, new_cursor = self._operate(
                    operator, line, cursor, 0, len(line)
                )
                return self._result(new_line, new_cursor)
            self._clear_pending()
            action = "history_down" if key == "j" else "history_up"
            return self._result(line, cursor, action=action, action_arg=count)
        if key == "G":
            if self._operator:
                return self._do_motion("G", line, cursor)
            count = self._count()
            self._clear_pending()
            return self._result(line, cursor, action="history_last", action_arg=count)
        if key == "g":
            self._pending_g = True
            return self._result(line, cursor)
        if key in _MOTION_KEYS:
            return self._do_motion(key, line, cursor)
        if key in _FIND_KEYS:
            # remember the motion kind; _count_after/_count_before stay
            # so a count typed before or after the operator still works
            if self._pending_find is None:
                self._pending_find = key
            return self._result(line, cursor)
        if key in (";", ","):
            return self._repeat_find(key == ",", line, cursor)
        if key in _OPERATORS:
            return self._operator_key(key, line, cursor)

        if self._operator is not None:
            self._clear_pending()
            return self._result(line, cursor)

        # single-character commands
        if key == "i":
            self._clear_pending()
            new_line, new_cursor = self._enter_insert(line, cursor)
            return self._result(new_line, new_cursor)
        if key == "a":
            self._clear_pending()
            new_cursor = min(len(line), cursor + 1)
            new_line, new_cursor = self._enter_insert(line, cursor, new_cursor)
            return self._result(new_line, new_cursor)
        if key == "A":
            self._clear_pending()
            new_line, new_cursor = self._enter_insert(line, cursor, len(line))
            return self._result(new_line, new_cursor)
        if key == "I":
            self._clear_pending()
            new_line, new_cursor = self._enter_insert(
                line, cursor, _first_nonblank(line)
            )
            return self._result(new_line, new_cursor)
        if key == "o":
            # no line below to open on a single-line prompt: append at end
            self._clear_pending()
            new_line, new_cursor = self._enter_insert(line, cursor, len(line))
            return self._result(new_line, new_cursor)
        if key == "O":
            # ... and above means: insert at the first non-blank
            self._clear_pending()
            new_line, new_cursor = self._enter_insert(
                line, cursor, _first_nonblank(line)
            )
            return self._result(new_line, new_cursor)
        if key == "s":
            count = self._count()
            self._clear_pending()
            new_line, new_cursor = self._delete_at(
                line, cursor, count, enter_insert=True
            )
            return self._result(new_line, new_cursor)
        if key == "S":
            self._clear_pending()
            self.register = line
            self._insert_snapshot = (line, cursor)
            self.mode = ViMode.INSERT
            return self._result("", 0)
        if key == "x":
            count = self._count()
            self._clear_pending()
            new_line, new_cursor = self._delete_at(line, cursor, count)
            return self._result(new_line, new_cursor)
        if key == "X":
            count = self._count()
            self._clear_pending()
            if cursor and line:
                self._push_undo((line, cursor))
                start = max(0, cursor - count)
                self.register = line[start:cursor]
                line = line[:start] + line[cursor:]
                cursor = self._clamp_normal(line, start)
            return self._result(line, cursor)
        if key == "D":
            self._clear_pending()
            new_line, new_cursor = self._operate("d", line, cursor, cursor, len(line))
            return self._result(new_line, new_cursor)
        if key == "C":
            self._clear_pending()
            new_line, new_cursor = self._operate("c", line, cursor, cursor, len(line))
            return self._result(new_line, new_cursor)
        if key == "Y":
            self._clear_pending()
            new_line, new_cursor = self._operate(
                "y", line, cursor, cursor, len(line), end_motion="$"
            )
            return self._result(new_line, new_cursor)
        if key in ("p", "P"):
            count = self._count()
            self._clear_pending()
            return self._paste(key == "p", line, cursor, count)
        if key == "u":
            count = self._count()
            self._clear_pending()
            for _ in range(count):
                if not self._undo_stack:
                    break
                line, cursor = self._undo_stack.pop()
                cursor = self._clamp_normal(line, cursor)
            return self._result(line, cursor)
        if key == "r":
            self._clear_pending()
            if line:
                self._pending_r = True
            return self._result(line, cursor)
        if key == "R":
            self._clear_pending()
            self._insert_snapshot = (line, cursor)
            self.mode = ViMode.REPLACE
            return self._result(line, cursor)
        if key == "v":
            self._clear_pending()
            self.mode = ViMode.VISUAL
            self._anchor = cursor
            return self._result(line, cursor)
        if key in ("/", "?"):
            self._clear_pending()
            self._search_dir = 1 if key == "/" else -1
            self._search_query = ""
            return self._result(line, cursor)
        if key in ("n", "N"):
            count = self._count()
            self._clear_pending()
            if self._last_search is not None:
                direction, query = self._last_search
                if key == "N":
                    direction = -direction
                action = "search_forward" if direction > 0 else "search_backward"
                return self._result(
                    line, cursor, action=action, action_arg=(query, count)
                )
            return self._result(line, cursor)

        # unknown normal-mode character: swallow it instead of typing it
        self._clear_pending()
        return self._result(line, cursor)

    def _delete_at(
        self, line: str, cursor: int, count: int, enter_insert: bool = False
    ) -> tuple[str, int]:
        if not line:
            if enter_insert:
                self._insert_snapshot = (line, cursor)
                self.mode = ViMode.INSERT
            return line, cursor
        end = min(len(line), cursor + count)
        text = line[cursor:end]
        if text:
            self.register = text
        new_line = line[:cursor] + line[end:]
        if enter_insert:
            self._insert_snapshot = (line, cursor)
            self.mode = ViMode.INSERT
            return new_line, cursor
        if text:
            self._push_undo((line, cursor))
        return new_line, self._clamp_normal(new_line, cursor)

    def _paste(self, after: bool, line: str, cursor: int, count: int) -> ViResult:
        if not self.register:
            return self._result(line, cursor)
        self._push_undo((line, cursor))
        text = self.register * count
        if not line:
            return self._result(text, self._clamp_normal(text, 0))
        pos = cursor + 1 if after else cursor
        new_line = line[:pos] + text + line[pos:]
        new_cursor = self._clamp_normal(new_line, pos + len(text) - 1)
        return self._result(new_line, new_cursor)

    def _operator_key(self, key: str, line: str, cursor: int) -> ViResult:
        if self._operator is None:
            self._operator = key
            self._count_after = ""
            return self._result(line, cursor)
        if self._operator == key and not self._count_after:
            operator = key
            self._clear_pending()
            new_line, new_cursor = self._operate(operator, line, cursor, 0, len(line))
            return self._result(new_line, new_cursor)
        # e.g. "dy": not a valid sequence, cancel
        self._clear_pending()
        return self._result(line, cursor)

    def _do_motion(
        self,
        motion: str,
        line: str,
        cursor: int,
        find_char: str | None = None,
    ) -> ViResult:
        count = self._count()
        operator = self._operator
        result = self._motion_range(motion, line, cursor, count, find_char)
        self._clear_pending()
        if result is None:
            return self._result(line, cursor)
        target, start, end = result
        if operator is not None:
            new_line, new_cursor = self._operate(
                operator, line, cursor, start, end, end_motion=motion
            )
            return self._result(new_line, new_cursor)
        return self._result(line, self._clamp_normal(line, target))

    def _repeat_find(self, reverse: bool, line: str, cursor: int) -> ViResult:
        if self._last_find is None:
            self._clear_pending()
            return self._result(line, cursor)
        kind, char = self._last_find
        if reverse:
            kind = {"f": "F", "F": "f", "t": "T", "T": "t"}[kind]
        return self._do_motion(kind, line, cursor, find_char=char)

    # -- visual mode -----------------------------------------------------

    def _feed_visual(self, key: str, line: str, cursor: int) -> ViResult:
        cursor = self._clamp_normal(line, cursor)
        if self._anchor is None:
            self._anchor = cursor

        if self._pending_find is not None:
            kind = self._pending_find
            self._pending_find = None
            if key in _ESC_KEYS or len(key) != 1:
                self._count_before = ""
                return self._result(line, cursor)
            self._last_find = (kind, key)
            return self._visual_motion(kind, line, cursor, find_char=key)
        if self._pending_g:
            self._pending_g = False
            if key != "g":
                self._count_before = ""
                return self._result(line, cursor)
            return self._visual_motion("gg", line, cursor)

        if key in _ESC_KEYS or key == "v":
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            return self._result(line, cursor)
        if key in _ENTER_KEYS:
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            return self._result(line, cursor, action="execute")
        if key in ("<UP>", "<DOWN>"):
            count = self._count()
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            action = "history_up" if key == "<UP>" else "history_down"
            return self._result(line, cursor, action=action, action_arg=count)
        active = self._count_before
        if key.isdigit() and not (key == "0" and not active):
            self._count_before = (self._count_before + key)[:6]
            return self._result(line, cursor)
        if key in ("<LEFT>", "<RIGHT>", "<HOME>", "<END>", "<BACKSPACE>"):
            motion = {
                "<LEFT>": "h",
                "<RIGHT>": "l",
                "<HOME>": "0",
                "<END>": "$",
                "<BACKSPACE>": "h",
            }[key]
            return self._visual_motion(motion, line, cursor)
        if len(key) > 1:
            self._count_before = ""
            return self._result(line, cursor, handled=False)
        if key == " ":
            return self._visual_motion("l", line, cursor)
        if key in _MOTION_KEYS:
            return self._visual_motion(key, line, cursor)
        if key in _FIND_KEYS:
            self._pending_find = key
            return self._result(line, cursor)
        if key in (";", ","):
            if self._last_find is None:
                self._count_before = ""
                return self._result(line, cursor)
            kind, char = self._last_find
            if key == ",":
                kind = {"f": "F", "F": "f", "t": "T", "T": "t"}[kind]
            return self._visual_motion(kind, line, cursor, find_char=char)
        if key == "g":
            self._pending_g = True
            return self._result(line, cursor)
        if key == "o":
            self._anchor, cursor = cursor, self._anchor
            self._count_before = ""
            return self._result(line, cursor)
        if key in ("d", "y", "c"):
            return self._visual_operate(key, line, cursor)
        if key in ("j", "k"):
            # moving through the history leaves visual mode
            count = self._count()
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            action = "history_down" if key == "j" else "history_up"
            return self._result(line, cursor, action=action, action_arg=count)
        # unknown visual-mode character: swallow it
        self._count_before = ""
        return self._result(line, cursor)

    def _visual_motion(
        self, motion: str, line: str, cursor: int, find_char: str | None = None
    ) -> ViResult:
        count = self._count()
        self._count_before = ""
        result = self._motion_range(motion, line, cursor, count, find_char)
        if result is None:
            return self._result(line, cursor)
        target, _start, _end = result
        return self._result(line, self._clamp_normal(line, target))

    def _visual_operate(self, operator: str, line: str, cursor: int) -> ViResult:
        assert self._anchor is not None
        self._count_before = ""
        start = min(self._anchor, cursor)
        end = max(self._anchor, cursor) + 1
        self.mode = ViMode.NORMAL
        self._anchor = None
        new_line, new_cursor = self._operate(operator, line, cursor, start, end)
        return self._result(new_line, new_cursor)
