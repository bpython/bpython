import time
from collections.abc import Callable
from typing import cast

import greenlet
from curtsies import events
from curtsies.configfile_keynames import keymap as key_dispatch

from ..config import Config
from ..curtsiesfrontend.events import RefreshRequestEvent
from ..curtsiesfrontend.manual_readline import backspace, edit_keys
from ..repl import Interaction


class StatusBar(Interaction):
    """StatusBar and Interaction for Repl

    Passing of control back and forth between calls that use interact api
    (notify, confirm, file_prompt) like bpython.Repl.write2file and events on
    the main thread happens via those calls and
    self.wait_for_request_or_notify.

    Calling one of these three is required for the main thread to regain
    control!

    This is probably a terrible idea, and better would be rewriting this
    functionality in a evented or callback style, but trying to integrate
    bpython.Repl code.
    """

    def __init__(
        self,
        config: Config,
        permanent_text: str = "",
        request_refresh: Callable[[], None] = lambda: None,
        schedule_refresh: Callable[[float], None] = lambda when: None,
    ) -> None:
        self._current_line = ""
        self.cursor_offset_in_line = 0
        self.in_prompt = False
        self.in_confirm = False
        self.waiting_for_refresh = False
        self.prompt = ""
        self._message = ""
        self.message_start_time = time.time()
        self.message_time = 3.0
        self.permanent_stack = []
        if permanent_text:
            self.permanent_stack.append(permanent_text)
        self.main_context = greenlet.getcurrent()
        self.request_context: greenlet.greenlet | None = None
        self.request_refresh = request_refresh
        self.schedule_refresh = schedule_refresh

        super().__init__(config)

    def push_permanent_message(self, msg: str) -> None:
        self._message = ""
        self.permanent_stack.append(msg)

    def pop_permanent_message(self, msg: str) -> None:
        if msg in self.permanent_stack:
            self.permanent_stack.remove(msg)
        else:
            raise ValueError(f"Message {msg!r} was not in permanent_stack")

    @property
    def has_focus(self) -> bool:
        return self.in_prompt or self.in_confirm or self.waiting_for_refresh

    def message(self, msg: str, schedule_refresh: bool = True) -> None:
        """Sets a temporary message"""
        self.message_start_time = time.time()
        self._message = msg
        if schedule_refresh:
            self.schedule_refresh(time.time() + self.message_time)

    def _check_for_expired_message(self) -> None:
        if self._message and time.time() > self.message_start_time + self.message_time:
            self._message = ""

    def process_event(self, e: str | events.Event) -> None:
        """Returns True if shutting down"""
        assert self.in_prompt or self.in_confirm or self.waiting_for_refresh
        assert self.request_context is not None
        if isinstance(e, RefreshRequestEvent):
            self.waiting_for_refresh = False
            self.request_context.switch()
        elif isinstance(e, events.PasteEvent):
            for ee in e.events:
                # strip control seq
                self.add_normal_character(ee if len(ee) == 1 else ee[-1])
        elif e == "<ESC>" or isinstance(e, events.SigIntEvent):
            self.request_context.switch(False)
            self.escape()
        elif e == "<Ctrl-c>":  # TODO can this be removed?
            raise KeyboardInterrupt()
        elif e == "<Ctrl-d>":  # TODO this isn't a very intuitive behavior
            raise SystemExit()
        elif self.in_prompt and e in ("\n", "\r", "<Ctrl-j>", "Ctrl-m>"):
            line = self._current_line
            self.escape()
            self.request_context.switch(line)
        elif self.in_prompt and e in key_dispatch[self.config.backspace_key]:
            self.cursor_offset_in_line, self._current_line = backspace(
                self.cursor_offset_in_line, self._current_line
            )
        elif e in edit_keys:
            assert isinstance(e, str)
            self.cursor_offset_in_line, self._current_line = edit_keys.simple_edits[e](
                self.cursor_offset_in_line, self._current_line
            )
        elif self.in_confirm:
            assert isinstance(e, str)
            if e.lower() == "y":
                self.request_context.switch(True)
            else:
                self.request_context.switch(False)
            self.escape()
        else:  # add normal character
            assert isinstance(e, str)
            self.add_normal_character(e)

    def add_normal_character(self, e: str) -> None:
        if e == "<SPACE>":
            e = " "
        if len(e) > 1:
            return
        self._current_line = (
            self._current_line[: self.cursor_offset_in_line]
            + e
            + self._current_line[self.cursor_offset_in_line :]
        )
        self.cursor_offset_in_line += 1

    def escape(self) -> None:
        """unfocus from statusbar, clear prompt state, wait for notify call"""
        self.in_prompt = False
        self.in_confirm = False
        self.prompt = ""
        self._current_line = ""
        self.cursor_offset_in_line = 0

    @property
    def current_line(self) -> str:
        self._check_for_expired_message()
        if self.in_prompt:
            return self.prompt + self._current_line
        if self.in_confirm:
            return self.prompt
        if self._message:
            return self._message
        if self.permanent_stack:
            return self.permanent_stack[-1]
        return ""

    @property
    def should_show_message(self) -> bool:
        return bool(self.current_line)

    # interaction interface - should be called from other greenlets
    def notify(self, s: str, n: float = 3.0, wait_for_keypress: bool = False) -> None:
        self.request_context = greenlet.getcurrent()
        self.message_time = n
        self.message(s, schedule_refresh=wait_for_keypress)
        self.waiting_for_refresh = True
        self.request_refresh()
        self.main_context.switch(s)

    # below really ought to be called from greenlets other than main because
    # they block
    def confirm(self, s: str) -> bool:
        """Expected to return True or False, given question prompt q"""
        self.request_context = greenlet.getcurrent()
        self.prompt = s
        self.in_confirm = True
        return cast(bool, self.main_context.switch(s))

    def file_prompt(self, s: str) -> str | None:
        """Expected to return a file name, given"""
        self.request_context = greenlet.getcurrent()
        self.prompt = s
        self.in_prompt = True
        return cast(str | None, self.main_context.switch(s))
