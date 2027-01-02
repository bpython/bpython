"""Line-editor abstraction for bpython frontends.

Defines the :class:`Editor` interface shared by :class:`EmacsEditor` and
:class:`~bpython.vi.ViEditor` so frontends delegate mode handling, status
labels, and readline edits through one uniform interface.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, cast


class EditMode(Enum):
    EMACS = "emacs"
    VI = "vi"


class EditorAction(Enum):
    EXECUTE = "execute"
    HISTORY_UP = "history_up"
    HISTORY_DOWN = "history_down"
    HISTORY_FIRST = "history_first"
    HISTORY_LAST = "history_last"
    SEARCH_FORWARD = "search_forward"
    SEARCH_BACKWARD = "search_backward"


ActionArg = int | str | tuple[str, int] | None


class EditKeyMap(Protocol):
    """Protocol satisfied by curtsiesfrontend.manual_readline.AbstractEdits."""

    @property
    def cut_buffer_edits(
        self,
    ) -> Mapping[str, Callable[..., tuple[int, str, str]]]: ...

    @property
    def simple_edits(self) -> Mapping[str, Callable[..., object]]: ...

    def call(
        self,
        key: str,
        *,
        cursor_offset: int,
        line: str,
        cut_buffer: str,
    ) -> object: ...


@dataclass
class EditorResult:
    handled: bool
    line: str
    cursor_offset: int
    cut_buffer: str | None = None
    action: EditorAction | None = None
    action_arg: ActionArg = None


class Editor(ABC):
    """Abstract line editor consumed by a bpython frontend."""

    @property
    @abstractmethod
    def status_label(self) -> str | None:
        """Permanent status-bar label for this editor, or None when silent."""

    @abstractmethod
    def feed(
        self,
        key: str,
        line: str,
        cursor_offset: int,
        cut_buffer: str = "",
    ) -> EditorResult:
        """Intercept a key before standard frontend bindings."""

    @abstractmethod
    def handle_edit_key(
        self,
        key: str,
        line: str,
        cursor_offset: int,
        cut_buffer: str = "",
    ) -> EditorResult:
        """Handle line-editing / readline bindings when key fell through."""

    def new_line(self) -> None:
        """Reset per-line editor state when a new prompt begins."""

    def help_text(self) -> str:
        """Return optional extra help text for this editing mode."""
        return ""


class EmacsEditor(Editor):
    """Default emacs-style line editor backed by ``manual_readline`` edits."""

    def __init__(self, edit_keys: EditKeyMap | None = None) -> None:
        self._edit_keys = edit_keys

    @property
    def status_label(self) -> str | None:
        return None

    def feed(
        self,
        key: str,
        line: str,
        cursor_offset: int,
        cut_buffer: str = "",
    ) -> EditorResult:
        return EditorResult(handled=False, line=line, cursor_offset=cursor_offset)

    def handle_edit_key(
        self,
        key: str,
        line: str,
        cursor_offset: int,
        cut_buffer: str = "",
    ) -> EditorResult:
        if self._edit_keys is None:
            return EditorResult(handled=False, line=line, cursor_offset=cursor_offset)
        if key in self._edit_keys.cut_buffer_edits:
            func = self._edit_keys.cut_buffer_edits[key]
            new_cursor, new_line, cut = func(cursor_offset, line)
            return EditorResult(
                handled=True,
                line=new_line,
                cursor_offset=new_cursor,
                cut_buffer=cut,
            )
        if key in self._edit_keys.simple_edits:
            new_cursor, new_line = cast(
                tuple[int, str],
                self._edit_keys.call(
                    key,
                    cursor_offset=cursor_offset,
                    line=line,
                    cut_buffer=cut_buffer,
                ),
            )
            return EditorResult(
                handled=True,
                line=new_line,
                cursor_offset=new_cursor,
            )
        return EditorResult(handled=False, line=line, cursor_offset=cursor_offset)


def create_editor(mode: EditMode, edit_keys: EditKeyMap | None = None) -> Editor:
    """Instantiate the configured :class:`Editor` implementation."""
    if mode is EditMode.VI:
        from .vi import ViEditor

        return ViEditor(edit_keys=edit_keys)
    return EmacsEditor(edit_keys=edit_keys)
