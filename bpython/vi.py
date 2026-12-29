"""A vi-style line editor implementing :class:`~bpython.editor.Editor`.

Modes:

* ``NORMAL``  - commands and motions (``h``, ``j``, ``w``, ``dd`` ...)
* ``INSERT``  - text is inserted; the frontend handles character insertion
  (so completion, bracket matching, etc. keep working) while readline edits
  delegate to :class:`~bpython.editor.EmacsEditor` and ``<ESC>`` returns to
  normal mode
* ``REPLACE`` - typed characters overwrite the character under the cursor
* ``VISUAL``  - characterwise selection extended with the normal motions
"""

from dataclasses import dataclass
from enum import Enum

from .editor import (
    ActionArg,
    EditKeyMap,
    Editor,
    EditorAction,
    EditorResult,
    EmacsEditor,
)


class ViMode(Enum):
    NORMAL = "NORMAL"
    INSERT = "INSERT"
    REPLACE = "REPLACE"
    VISUAL = "VISUAL"


class CharClass(Enum):
    SPACE = 0
    WORD = 1
    PUNCT = 2


class SpecialKey(Enum):
    ESC = "<ESC>"
    LEFT = "<LEFT>"
    RIGHT = "<RIGHT>"
    UP = "<UP>"
    DOWN = "<DOWN>"
    HOME = "<HOME>"
    END = "<END>"
    BACKSPACE = "<BACKSPACE>"
    DELETE = "<DELETE>"
    TAB = "<TAB>"
    ENTER = "\n"
    SPACE = " "


class ViOperator(Enum):
    DELETE = "d"
    CHANGE = "c"
    YANK = "y"


class ViMotion(Enum):
    LEFT = "h"
    RIGHT = "l"
    WORD_NEXT = "w"
    WORD_END = "e"
    WORD_BACK = "b"
    LINE_START = "0"
    FIRST_NONBLANK = "^"
    LINE_END = "$"
    TOP = "gg"
    BOTTOM = "G"


class ViFindKind(Enum):
    FIND_FORWARD = "f"
    FIND_BACKWARD = "F"
    TILL_FORWARD = "t"
    TILL_BACKWARD = "T"

    def reversed(self) -> "ViFindKind":
        return _REVERSED_FIND[self]


_REVERSED_FIND = {
    ViFindKind.FIND_FORWARD: ViFindKind.FIND_BACKWARD,
    ViFindKind.FIND_BACKWARD: ViFindKind.FIND_FORWARD,
    ViFindKind.TILL_FORWARD: ViFindKind.TILL_BACKWARD,
    ViFindKind.TILL_BACKWARD: ViFindKind.TILL_FORWARD,
}


@dataclass
class ViResult(EditorResult):
    mode: ViMode = ViMode.NORMAL


_ENTER_KEYS = frozenset(
    (SpecialKey.ENTER.value, "\r", "<PADENTER>", "<Ctrl-j>", "<Ctrl-m>")
)
_ESC_KEYS = frozenset((SpecialKey.ESC.value, "<Ctrl-[>"))
_KEY_ALIASES: dict[str, SpecialKey] = {
    "esc": SpecialKey.ESC,
    "left": SpecialKey.LEFT,
    "right": SpecialKey.RIGHT,
    "up": SpecialKey.UP,
    "down": SpecialKey.DOWN,
    "home": SpecialKey.HOME,
    "end": SpecialKey.END,
    "backspace": SpecialKey.BACKSPACE,
    "delete": SpecialKey.DELETE,
    "tab": SpecialKey.TAB,
    "enter": SpecialKey.ENTER,
    "space": SpecialKey.SPACE,
    "<SPACE>": SpecialKey.SPACE,
    "ctrl [": SpecialKey.ESC,
}
_MOTION_BY_KEY: dict[str, ViMotion] = {
    m.value: m for m in ViMotion if m is not ViMotion.TOP
}
_FIND_BY_KEY: dict[str, ViFindKind] = {f.value: f for f in ViFindKind}
_OPERATOR_BY_KEY: dict[str, ViOperator] = {op.value: op for op in ViOperator}
_NAV_TO_MOTION: dict[str, ViMotion] = {
    SpecialKey.LEFT.value: ViMotion.LEFT,
    SpecialKey.RIGHT.value: ViMotion.RIGHT,
    SpecialKey.HOME.value: ViMotion.LINE_START,
    SpecialKey.END.value: ViMotion.LINE_END,
    SpecialKey.BACKSPACE.value: ViMotion.LEFT,
}

_VI_HELP_TEXT = """
Vi editing is enabled (edit_mode = vi): new lines start in normal mode.
In normal mode: h/j/k/l and w/e/b move, 0/^/$ go to the start, first
non-blank and end of the line, x deletes a character, dd/cc/yy act on the
whole line, d/c/y take a motion (dw, de, d$, ...), p/P paste the yank
register, u undoes the last edit, / searches the history and v selects.
Enter executes the line from any mode. See i/a/A/I to insert text and
<ESC> to return to normal mode. Arrows and the configured control keys
keep working in insert mode.
"""


def _normalize_key(key: str) -> str:
    alias = _KEY_ALIASES.get(key)
    return alias.value if alias is not None else key


def _char_class(char: str) -> CharClass:
    if char.isspace():
        return CharClass.SPACE
    if char.isalnum() or char == "_":
        return CharClass.WORD
    return CharClass.PUNCT


def _clamp_normal(line: str, cursor: int) -> int:
    if not line:
        return 0
    return min(max(0, cursor), len(line) - 1)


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
    while i < n and _char_class(line[i]) is CharClass.SPACE:
        i += 1
    return i


def _word_end_once(line: str, pos: int) -> int:
    n = len(line)
    if pos >= n - 1:
        return max(0, n - 1)
    i = pos + 1
    while i < n and _char_class(line[i]) is CharClass.SPACE:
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
    while i >= 0 and _char_class(line[i]) is CharClass.SPACE:
        i -= 1
    if i < 0:
        return 0
    cls = _char_class(line[i])
    while i - 1 >= 0 and _char_class(line[i - 1]) == cls:
        i -= 1
    return i


class ViEditor(Editor):
    """Stateful vi editing machine for a single line."""

    def __init__(
        self,
        mode: ViMode = ViMode.NORMAL,
        edit_keys: EditKeyMap | None = None,
    ) -> None:
        self._emacs = EmacsEditor(edit_keys=edit_keys)
        self.mode = mode
        self._init_state()

    @property
    def status_label(self) -> str | None:
        return f"[{self.mode_label}]"

    def handle_edit_key(
        self,
        key: str,
        line: str,
        cursor_offset: int,
        cut_buffer: str = "",
    ) -> EditorResult:
        if self.mode is ViMode.INSERT:
            return self._emacs.handle_edit_key(key, line, cursor_offset, cut_buffer)
        return EditorResult(handled=False, line=line, cursor_offset=cursor_offset)

    def help_text(self) -> str:
        return _VI_HELP_TEXT

    def _init_state(self) -> None:
        self.register = ""
        self._count_before = ""
        self._count_after = ""
        self._operator: ViOperator | None = None
        self._pending_find: ViFindKind | None = None
        self._pending_g = False
        self._pending_r = False
        self._anchor: int | None = None
        self._search_query: str | None = None
        self._search_dir = 1
        self._last_search: tuple[int, str] | None = None
        self._last_find: tuple[ViFindKind, str] | None = None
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
        action: EditorAction | None = None,
        action_arg: ActionArg = None,
    ) -> ViResult:
        return ViResult(
            handled=handled,
            line=line,
            cursor_offset=cursor,
            cut_buffer=self.register or None,
            action=action,
            action_arg=action_arg,
            mode=self.mode,
        )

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
        motion: ViMotion | ViFindKind,
        line: str,
        cursor: int,
        count: int,
        find_char: str | None = None,
    ) -> tuple[int, int, int] | None:
        """Return (plain_cursor_target, range_start, range_end) or None."""
        n = len(line)
        cursor = (
            _clamp_normal(line, cursor)
            if self._operator or self.mode == ViMode.VISUAL
            else cursor
        )
        if motion is ViMotion.LEFT:
            target = max(0, cursor - count)
            return target, target, cursor
        if motion is ViMotion.RIGHT:
            end = min(n, cursor + count)
            target = max(cursor, min(end, max(0, n - 1))) if n else 0
            return target, cursor, end
        if motion is ViMotion.LINE_START:
            return 0, 0, cursor
        if motion is ViMotion.FIRST_NONBLANK:
            target = _first_nonblank(line)
            return target, target, cursor
        if motion is ViMotion.LINE_END:
            return max(0, n - 1), cursor, n
        if motion is ViMotion.TOP:
            return 0, 0, cursor
        if motion is ViMotion.BOTTOM:
            return max(0, n - 1), cursor, n
        if motion is ViMotion.WORD_NEXT:
            target = cursor
            for _ in range(count):
                target = _word_forward_once(line, target)
            plain = min(target, max(0, n - 1)) if n else 0
            return plain, cursor, min(target, n)
        if motion is ViMotion.WORD_END:
            target = cursor
            for _ in range(count):
                target = _word_end_once(line, target)
            return target, cursor, min(n, target + 1) if n else 0
        if motion is ViMotion.WORD_BACK:
            target = cursor
            for _ in range(count):
                target = _word_back_once(line, target)
            return target, target, cursor
        if isinstance(motion, ViFindKind) and find_char is not None:
            target = cursor
            for _ in range(count):
                if motion in (ViFindKind.FIND_FORWARD, ViFindKind.TILL_FORWARD):
                    found = line.find(find_char, target + 1)
                    if found == -1:
                        return cursor, cursor, cursor
                    target = found if motion is ViFindKind.FIND_FORWARD else found - 1
                else:
                    found = line.rfind(find_char, 0, target)
                    if found == -1:
                        return cursor, cursor, cursor
                    target = found if motion is ViFindKind.FIND_BACKWARD else found + 1
            if motion is ViFindKind.FIND_FORWARD:
                return target, cursor, min(n, target + 1)
            if motion is ViFindKind.TILL_FORWARD:
                return target, cursor, target + 1
            if motion is ViFindKind.FIND_BACKWARD:
                return target, target, cursor
            return target, target, cursor
        return None

    def _operate(
        self,
        operator: ViOperator,
        line: str,
        cursor: int,
        start: int,
        end: int,
        end_motion: ViMotion | ViFindKind | None = None,
    ) -> tuple[str, int]:
        """Apply d/c/y to the half-open range [start, end)."""
        n = len(line)
        start = min(max(0, start), n)
        end = min(max(start, end), n)
        text = line[start:end]
        if operator is ViOperator.YANK:
            if text:
                self.register = text
            if end_motion not in (ViMotion.LINE_END, ViMotion.BOTTOM):
                cursor = start
            return line, _clamp_normal(line, cursor)
        # delete (and, for c, fall through to insert mode)
        if text or operator is ViOperator.CHANGE:
            self.register = text
        new_line = line[:start] + line[end:]
        if operator is ViOperator.CHANGE:
            self._insert_snapshot = (line, cursor)
            self.mode = ViMode.INSERT
            return new_line, start
        self._push_undo((line, cursor))
        return new_line, _clamp_normal(new_line, start)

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
        return line, _clamp_normal(line, stepped)

    # -- main entry point ----------------------------------------------

    def feed(
        self, key: str, line: str, cursor_offset: int, cut_buffer: str = ""
    ) -> ViResult:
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
            action = (
                EditorAction.SEARCH_FORWARD
                if direction > 0
                else EditorAction.SEARCH_BACKWARD
            )
            return self._result(line, cursor, action=action, action_arg=query)
        if key == SpecialKey.BACKSPACE.value:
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
            return self._result(new_line, new_cursor, action=EditorAction.EXECUTE)
        if key == SpecialKey.BACKSPACE.value:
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
        cursor = _clamp_normal(line, cursor)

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
                    line, cursor, action=EditorAction.HISTORY_FIRST, action_arg=count
                )
            return self._do_motion(ViMotion.TOP, line, cursor)

        if key in _ESC_KEYS:
            self._clear_pending()
            return self._result(line, cursor)

        if key in _ENTER_KEYS:
            self._clear_pending()
            return self._result(line, cursor, action=EditorAction.EXECUTE)

        if key == SpecialKey.UP.value:
            count = self._count()
            had_operator = self._operator is not None
            self._clear_pending()
            if had_operator:
                return self._result(line, cursor)
            return self._result(
                line, cursor, action=EditorAction.HISTORY_UP, action_arg=count
            )
        if key == SpecialKey.DOWN.value:
            count = self._count()
            had_operator = self._operator is not None
            self._clear_pending()
            if had_operator:
                return self._result(line, cursor)
            return self._result(
                line, cursor, action=EditorAction.HISTORY_DOWN, action_arg=count
            )

        # counts: "0" is a motion unless a count is already being typed
        active = self._count_after if self._operator else self._count_before
        if key.isdigit() and not (key == "0" and not active):
            if self._operator:
                self._count_after = (self._count_after + key)[:6]
            else:
                self._count_before = (self._count_before + key)[:6]
            return self._result(line, cursor)

        if key in _NAV_TO_MOTION:
            motion = _NAV_TO_MOTION[key]
            return self._do_motion(motion, line, cursor)
        if key == SpecialKey.DELETE.value:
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
            return self._do_motion(ViMotion.RIGHT, line, cursor)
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
            action = (
                EditorAction.HISTORY_DOWN if key == "j" else EditorAction.HISTORY_UP
            )
            return self._result(line, cursor, action=action, action_arg=count)
        if key == "G":
            if self._operator:
                return self._do_motion(ViMotion.BOTTOM, line, cursor)
            count = self._count()
            self._clear_pending()
            return self._result(
                line, cursor, action=EditorAction.HISTORY_LAST, action_arg=count
            )
        if key == "g":
            self._pending_g = True
            return self._result(line, cursor)
        if key in _MOTION_BY_KEY:
            return self._do_motion(_MOTION_BY_KEY[key], line, cursor)
        if key in _FIND_BY_KEY:
            # remember the motion kind; _count_after/_count_before stay
            # so a count typed before or after the operator still works
            if self._pending_find is None:
                self._pending_find = _FIND_BY_KEY[key]
            return self._result(line, cursor)
        if key in (";", ","):
            return self._repeat_find(key == ",", line, cursor)
        if key in _OPERATOR_BY_KEY:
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
                cursor = _clamp_normal(line, start)
            return self._result(line, cursor)
        if key == "D":
            self._clear_pending()
            new_line, new_cursor = self._operate(
                ViOperator.DELETE, line, cursor, cursor, len(line)
            )
            return self._result(new_line, new_cursor)
        if key == "C":
            self._clear_pending()
            new_line, new_cursor = self._operate(
                ViOperator.CHANGE, line, cursor, cursor, len(line)
            )
            return self._result(new_line, new_cursor)
        if key == "Y":
            self._clear_pending()
            new_line, new_cursor = self._operate(
                ViOperator.YANK,
                line,
                cursor,
                cursor,
                len(line),
                end_motion=ViMotion.LINE_END,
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
                cursor = _clamp_normal(line, cursor)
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
                action = (
                    EditorAction.SEARCH_FORWARD
                    if direction > 0
                    else EditorAction.SEARCH_BACKWARD
                )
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
        return new_line, _clamp_normal(new_line, cursor)

    def _paste(self, after: bool, line: str, cursor: int, count: int) -> ViResult:
        if not self.register:
            return self._result(line, cursor)
        self._push_undo((line, cursor))
        text = self.register * count
        if not line:
            return self._result(text, _clamp_normal(text, 0))
        pos = cursor + 1 if after else cursor
        new_line = line[:pos] + text + line[pos:]
        new_cursor = _clamp_normal(new_line, pos + len(text) - 1)
        return self._result(new_line, new_cursor)

    def _operator_key(self, key: str, line: str, cursor: int) -> ViResult:
        if self._operator is None:
            self._operator = _OPERATOR_BY_KEY[key]
            self._count_after = ""
            return self._result(line, cursor)
        if self._operator is _OPERATOR_BY_KEY.get(key) and not self._count_after:
            operator = self._operator
            self._clear_pending()
            new_line, new_cursor = self._operate(operator, line, cursor, 0, len(line))
            return self._result(new_line, new_cursor)
        # e.g. "dy": not a valid sequence, cancel
        self._clear_pending()
        return self._result(line, cursor)

    def _do_motion(
        self,
        motion: ViMotion | ViFindKind,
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
        return self._result(line, _clamp_normal(line, target))

    def _repeat_find(self, reverse: bool, line: str, cursor: int) -> ViResult:
        if self._last_find is None:
            self._clear_pending()
            return self._result(line, cursor)
        kind, char = self._last_find
        if reverse:
            kind = kind.reversed()
        return self._do_motion(kind, line, cursor, find_char=char)

    # -- visual mode -----------------------------------------------------

    def _feed_visual(self, key: str, line: str, cursor: int) -> ViResult:
        cursor = _clamp_normal(line, cursor)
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
            return self._visual_motion(ViMotion.TOP, line, cursor)

        if key in _ESC_KEYS or key == "v":
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            return self._result(line, cursor)
        if key in _ENTER_KEYS:
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            return self._result(line, cursor, action=EditorAction.EXECUTE)
        if key in (SpecialKey.UP.value, SpecialKey.DOWN.value):
            count = self._count()
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            action = (
                EditorAction.HISTORY_UP
                if key == SpecialKey.UP.value
                else EditorAction.HISTORY_DOWN
            )
            return self._result(line, cursor, action=action, action_arg=count)
        active = self._count_before
        if key.isdigit() and not (key == "0" and not active):
            self._count_before = (self._count_before + key)[:6]
            return self._result(line, cursor)
        if key in _NAV_TO_MOTION:
            motion = _NAV_TO_MOTION[key]
            return self._visual_motion(motion, line, cursor)
        if len(key) > 1:
            self._count_before = ""
            return self._result(line, cursor, handled=False)
        if key == " ":
            return self._visual_motion(ViMotion.RIGHT, line, cursor)
        if key in _MOTION_BY_KEY:
            return self._visual_motion(_MOTION_BY_KEY[key], line, cursor)
        if key in _FIND_BY_KEY:
            self._pending_find = _FIND_BY_KEY[key]
            return self._result(line, cursor)
        if key in (";", ","):
            if self._last_find is None:
                self._count_before = ""
                return self._result(line, cursor)
            kind, char = self._last_find
            if key == ",":
                kind = kind.reversed()
            return self._visual_motion(kind, line, cursor, find_char=char)
        if key == "g":
            self._pending_g = True
            return self._result(line, cursor)
        if key == "o":
            self._anchor, cursor = cursor, self._anchor
            self._count_before = ""
            return self._result(line, cursor)
        if key in _OPERATOR_BY_KEY:
            return self._visual_operate(_OPERATOR_BY_KEY[key], line, cursor)
        if key in ("j", "k"):
            # moving through the history leaves visual mode
            count = self._count()
            self.mode = ViMode.NORMAL
            self._anchor = None
            self._clear_pending()
            action = (
                EditorAction.HISTORY_DOWN if key == "j" else EditorAction.HISTORY_UP
            )
            return self._result(line, cursor, action=action, action_arg=count)
        # unknown visual-mode character: swallow it
        self._count_before = ""
        return self._result(line, cursor)

    def _visual_motion(
        self,
        motion: ViMotion | ViFindKind,
        line: str,
        cursor: int,
        find_char: str | None = None,
    ) -> ViResult:
        count = self._count()
        self._count_before = ""
        result = self._motion_range(motion, line, cursor, count, find_char)
        if result is None:
            return self._result(line, cursor)
        target, _start, _end = result
        return self._result(line, _clamp_normal(line, target))

    def _visual_operate(self, operator: ViOperator, line: str, cursor: int) -> ViResult:
        assert self._anchor is not None
        self._count_before = ""
        start = min(self._anchor, cursor)
        end = max(self._anchor, cursor) + 1
        self.mode = ViMode.NORMAL
        self._anchor = None
        new_line, new_cursor = self._operate(operator, line, cursor, start, end)
        return self._result(new_line, new_cursor)
