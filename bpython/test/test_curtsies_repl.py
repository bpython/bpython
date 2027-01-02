import code
import io
import os
import signal
import sys
import tempfile
import time
import unittest
import warnings
from contextlib import contextmanager
from functools import partial
from importlib import invalidate_caches
from typing import cast
from unittest import TestCase, mock

import greenlet
from curtsies import events, fmtstr
from curtsies.window import CursorAwareWindow

from bpython import args, autocomplete, config
from bpython.curtsiesfrontend import events as bpythonevents
from bpython.curtsiesfrontend import interpreter
from bpython.curtsiesfrontend import repl as curtsiesrepl
from bpython.curtsiesfrontend.repl import LineType
from bpython.test import (
    TEST_CONFIG,
    MagicIterMock,
)


def setup_config(conf):
    config_struct = config.Config(TEST_CONFIG)
    for key, value in conf.items():
        if not hasattr(config_struct, key):
            raise ValueError(f"{key!r} is not a valid config attribute")
        setattr(config_struct, key, value)
    return config_struct


class TestCurtsiesRepl(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def cfwp(self, source):
        return interpreter.code_finished_will_parse(source, self.repl.interp.compile)

    def test_attribute_completion_stops_after_opening_parenthesis(self):
        for prefix in ("", "str("):
            with self.subTest(prefix=prefix):
                repl = create_repl()
                repl.interp.locals["time"] = time
                for character in prefix + "time.time":
                    repl.process_event(character)
                self.assertIn("time.time_ns", repl.matches_iter.matches)

                repl.process_event("(")

                self.assertEqual(repl.matches_iter.matches, [])
                self.assertIsNotNone(repl.funcprops)
                self.assertEqual(repl.funcprops.func, "time.time")
                self.assertTrue(repl.list_win_visible)

    def test_nested_method_call_keeps_parameter_completion(self):
        class Target:
            def method(self, scale=None):
                return scale

        self.repl.interp.locals["obj"] = Target()
        for character in "result = str(obj.method(":
            self.repl.process_event(character)

        self.assertIn("scale=", self.repl.matches_iter.matches)
        self.assertIsNotNone(self.repl.funcprops)
        self.assertEqual(self.repl.funcprops.func, "obj.method")

        self.repl.process_event("s")
        self.repl.process_event("c")
        self.repl.on_tab()
        self.assertEqual(self.repl.current_line, "result = str(obj.method(scale=")
        for character in "3))":
            self.repl.process_event(character)
        self.repl.on_enter()
        self.assertEqual(self.repl.interp.locals["result"], "3")

    def test_auto_display_list_disabled_shows_matches_only_on_tab(self):
        self.repl.config.auto_display_list = False
        self.repl.interp.locals.update(completion_alpha=1, completion_beta=2)
        for character in "completion_":
            self.repl.process_event(character)

        self.assertEqual(
            self.repl.matches_iter.matches, ["completion_alpha", "completion_beta"]
        )
        self.assertFalse(self.repl.list_win_visible)

        self.repl.on_tab()
        self.assertTrue(self.repl.list_win_visible)
        self.assertEqual(self.repl.current_line, "completion_alpha")
        self.repl.on_tab()
        self.assertEqual(self.repl.current_line, "completion_beta")

        self.repl.update_completion()
        self.assertFalse(self.repl.list_win_visible)

    def test_auto_display_list_disabled_still_completes_single_match(self):
        self.repl.config.auto_display_list = False
        self.repl.interp.locals["completion_alpha"] = 1
        for character in "completion_a":
            self.repl.process_event(character)

        self.assertFalse(self.repl.list_win_visible)
        self.repl.on_tab()
        self.assertEqual(self.repl.current_line, "completion_alpha")
        self.assertFalse(self.repl.list_win_visible)

    def test_code_finished_will_parse(self):
        self.repl.buffer = ["1 + 1"]
        self.assertTrue(self.cfwp("\n".join(self.repl.buffer)), (True, True))
        self.repl.buffer = ["def foo(x):"]
        self.assertTrue(self.cfwp("\n".join(self.repl.buffer)), (False, True))
        self.repl.buffer = ["def foo(x)"]
        self.assertTrue(self.cfwp("\n".join(self.repl.buffer)), (True, False))
        self.repl.buffer = ["def foo(x):", "return 1"]
        self.assertTrue(self.cfwp("\n".join(self.repl.buffer)), (True, False))
        self.repl.buffer = ["def foo(x):", "    return 1"]
        self.assertTrue(self.cfwp("\n".join(self.repl.buffer)), (True, True))
        self.repl.buffer = ["def foo(x):", "    return 1", ""]
        self.assertTrue(self.cfwp("\n".join(self.repl.buffer)), (True, True))

    def test_backspace_in_file_prompt(self):
        bar = self.repl.status_bar
        answers = []
        for binding, key in (
            ("C-h", "<BACKSPACE>"),
            ("C-h", "<BACKSPACE>"),
            ("C-h", "<Ctrl-h>"),
            ("F8", "<F8>"),
        ):
            with self.subTest(binding=binding, key=key):
                bar.config.backspace_key = binding
                answers.clear()
                prompt = greenlet.greenlet(
                    lambda: answers.append(bar.file_prompt("Save: "))
                )
                prompt.switch()
                for event in ("a", "x", key, "b", "<Ctrl-j>"):
                    self.repl.process_event(event)
                self.assertEqual(answers, ["ab"])

    def test_file_prompt_controls_take_priority_over_backspace(self):
        bar = self.repl.status_bar
        for binding, key, result in (
            ("C-[", "<ESC>", False),
            ("C-j", "<Ctrl-j>", "a"),
        ):
            with self.subTest(binding=binding):
                bar.config.backspace_key = binding
                answers = []
                prompt = greenlet.greenlet(
                    lambda: answers.append(bar.file_prompt("Save: "))
                )
                prompt.switch()
                for event in ("a", key):
                    self.repl.process_event(event)
                self.assertEqual(answers, [result])
                self.assertFalse(bar.in_prompt)

    def test_external_communication(self):
        with mock.patch.object(self.repl, "focus_on_subprocess", return_value=0):
            self.repl.send_current_block_to_external_editor()
            self.repl.send_session_to_external_editor()

    @unittest.skipUnless(
        all(map(config.can_encode, "å∂ßƒ")), "Charset can not encode characters"
    )
    def test_external_communication_encoding(self):
        with captured_output():
            self.repl.display_lines.append('>>> "åß∂ƒ"')
            self.repl.history.append('"åß∂ƒ"')
            self.repl.all_logical_lines.append(('"åß∂ƒ"', LineType.INPUT))
            with mock.patch.object(
                self.repl, "focus_on_subprocess", return_value=0
            ):
                self.repl.send_session_to_external_editor()

    def test_get_last_word(self):
        self.repl.rl_history.entries = ["1", "2 3", "4 5 6"]
        self.repl._set_current_line("abcde")
        self.repl.get_last_word()
        self.assertEqual(self.repl.current_line, "abcde6")
        self.repl.get_last_word()
        self.assertEqual(self.repl.current_line, "abcde3")

    def test_forward_incremental_search_restores_draft_after_long_history(self):
        self.repl.rl_history.entries = (
            ["needle oldest"]
            + [f"ordinary {i}" for i in range(100)]
            + ["needle newest"]
        )
        self.repl._set_current_line("unsent draft")
        self.repl.process_event("<Esc+r>")
        for character in "needle":
            self.repl.process_event(character)
        self.assertEqual(self.repl.current_line, "needle newest")
        self.repl.process_event("<Esc+r>")
        self.assertEqual(self.repl.current_line, "needle oldest")
        self.repl.process_event("<Esc+s>")
        self.assertEqual(self.repl.current_line, "needle newest")
        self.repl.process_event("<Esc+s>")
        self.assertEqual(self.repl.current_line, "unsent draft")
        self.assertEqual(self.repl.rl_history.index, 0)

    def test_forward_incremental_search_keeps_newest_match_while_typing(self):
        self.repl.rl_history.entries = ["needle oldest", "needle newest"]
        self.repl._set_current_line("draft")
        self.repl.process_event("<Esc+r>")
        self.repl.process_event("n")
        self.repl.process_event("<Esc+r>")
        self.assertEqual(self.repl.current_line, "needle oldest")
        self.repl.process_event("<Esc+s>")
        self.assertEqual(self.repl.current_line, "needle newest")
        for character in "eedle":
            self.repl.process_event(character)
            self.assertEqual(self.repl.current_line, "needle newest")
        self.repl.process_event("<Esc+s>")
        self.assertEqual(self.repl.current_line, "draft")

    def test_last_word(self):
        self.assertEqual(curtsiesrepl._last_word(""), "")
        self.assertEqual(curtsiesrepl._last_word(" "), "")
        self.assertEqual(curtsiesrepl._last_word("a"), "a")
        self.assertEqual(curtsiesrepl._last_word("a b"), "b")

    @unittest.skip("this is the behavior of bash - not currently implemented")
    def test_get_last_word_with_prev_line(self):
        self.repl.rl_history.entries = ["1", "2 3", "4 5 6"]
        self.repl._set_current_line("abcde")
        self.repl.up_one_line()
        self.assertEqual(self.repl.current_line, "4 5 6")
        self.repl.get_last_word()
        self.assertEqual(self.repl.current_line, "4 5 63")
        self.repl.get_last_word()
        self.assertEqual(self.repl.current_line, "4 5 64")
        self.repl.up_one_line()
        self.assertEqual(self.repl.current_line, "2 3")


def mock_next(obj, return_value):
    obj.__next__.return_value = return_value


class TestExternalEditor(TestCase):
    def setUp(self):
        self.repl = create_repl()
        self.repl.scroll_offset = 5
        self.repl.get_term_hw = mock.Mock(return_value=(20, 50))
        self.repl.get_cursor_vertical_diff = mock.Mock(return_value=1)
        self.returncode = 0
        self.resize = False

        self.orig_handler = mock.Mock()
        self.repl.orig_sigwinch_handler = self.orig_handler
        previous = signal.signal(signal.SIGWINCH, self.repl.sigwinch_handler)
        self.addCleanup(signal.signal, signal.SIGWINCH, previous)

        self.repl.orig_stdin = None
        self.repl.orig_tcattrs = []
        self.repl.window = mock.MagicMock()
        self.repl.window.t.configure_mock(save="", restore="")
        self.repl.window.t.move.return_value = ""

        patcher = mock.patch.object(curtsiesrepl, "Termmode")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(curtsiesrepl.subprocess, "Popen")
        self.popen = patcher.start()
        self.addCleanup(patcher.stop)
        self.popen.return_value.wait.side_effect = self.run_editor

    def run_editor(self):
        if self.resize:
            self.repl.get_term_hw.return_value = (30, 90)
            os.kill(os.getpid(), signal.SIGWINCH)
        # The editor would receive the answer to the query as input
        self.repl.get_cursor_vertical_diff.assert_not_called()
        return self.returncode

    def assert_resized_once(self):
        self.orig_handler.assert_called_once()
        self.repl.get_cursor_vertical_diff.assert_called_once_with()
        self.assertEqual((self.repl.height, self.repl.width), (30, 90))
        self.assertEqual(self.repl.scroll_offset, 4)
        self.assertEqual(
            signal.getsignal(signal.SIGWINCH), self.repl.sigwinch_handler
        )

    def test_resize_while_editing_session(self):
        self.resize = True
        self.repl.send_session_to_external_editor()
        self.assert_resized_once()

    def test_resize_while_editing_current_block(self):
        self.resize = True
        self.repl.send_current_block_to_external_editor()
        self.assert_resized_once()

    def test_resize_while_editing_file(self):
        self.resize = True
        self.assertTrue(self.repl.open_in_external_editor("config"))
        self.assert_resized_once()

    def test_no_resize(self):
        self.repl.send_session_to_external_editor()
        self.repl.get_cursor_vertical_diff.assert_not_called()

    def test_editor_fails(self):
        self.returncode = 1
        self.assertFalse(self.repl.open_in_external_editor("config"))

    def test_editor_not_found(self):
        self.popen.side_effect = FileNotFoundError
        with self.assertRaises(FileNotFoundError):
            self.repl.open_in_external_editor("config")
        self.assertEqual(
            signal.getsignal(signal.SIGWINCH), self.repl.sigwinch_handler
        )

    def test_current_block_kept_if_editor_not_found(self):
        self.popen.side_effect = FileNotFoundError
        self.repl.current_line = "a = 1"
        self.repl.send_current_block_to_external_editor()
        self.assertEqual(self.repl.current_line, "a = 1")
        self.assertEqual(self.repl.history, [])
        self.assertIn("Could not run editor", self.repl.status_bar.current_line)

    def test_session_kept_if_editor_not_found(self):
        self.repl.current_line = "a = 1"
        self.repl.on_enter()
        self.popen.side_effect = FileNotFoundError
        self.repl.send_session_to_external_editor()
        self.assertEqual(self.repl.history, ["a = 1"])
        self.assertIn("Could not run editor", self.repl.status_bar.current_line)

    def test_pager_not_found(self):
        self.popen.side_effect = FileNotFoundError
        self.repl.pager("text")
        self.assertIn("Could not run pager", self.repl.status_bar.current_line)

    def test_outside_main_thread(self):
        with mock.patch.object(
            curtsiesrepl, "is_main_thread", return_value=False
        ), mock.patch.object(curtsiesrepl.signal, "signal") as set_handler:
            self.assertTrue(self.repl.open_in_external_editor("config"))
        set_handler.assert_not_called()


class TestCurtsiesReplTab(TestCase):
    def setUp(self):
        self.repl = create_repl()
        self.repl.matches_iter = MagicIterMock()

        def add_matches(*args, **kwargs):
            self.repl.matches_iter.matches = ["aaa", "aab", "aac"]

        self.repl.complete = mock.Mock(side_effect=add_matches, return_value=True)

    def test_tab_with_no_matches_triggers_completion(self):
        self.repl._current_line = " asdf"
        self.repl._cursor_offset = 5
        self.repl.matches_iter.matches = []
        self.repl.matches_iter.is_cseq.return_value = False
        self.repl.matches_iter.cur_line.return_value = (None, None)
        self.repl.on_tab()
        self.repl.complete.assert_called_once_with(tab=True)

    def test_tab_after_indentation_adds_space(self):
        self.repl._current_line = "    "
        self.repl._cursor_offset = 4
        self.repl.on_tab()
        self.assertEqual(self.repl._current_line, "        ")
        self.assertEqual(self.repl._cursor_offset, 8)

    def test_tab_at_beginning_of_line_adds_space(self):
        self.repl._current_line = ""
        self.repl._cursor_offset = 0
        self.repl.on_tab()
        self.assertEqual(self.repl._current_line, "    ")
        self.assertEqual(self.repl._cursor_offset, 4)

    def test_tab_with_no_matches_selects_first(self):
        self.repl._current_line = " aa"
        self.repl._cursor_offset = 3
        self.repl.matches_iter.matches = []
        self.repl.matches_iter.is_cseq.return_value = False

        mock_next(self.repl.matches_iter, None)
        self.repl.matches_iter.cur_line.return_value = (None, None)
        self.repl.on_tab()
        self.repl.complete.assert_called_once_with(tab=True)
        self.repl.matches_iter.cur_line.assert_called_once_with()

    def test_tab_with_matches_selects_next_match(self):
        self.repl._current_line = " aa"
        self.repl._cursor_offset = 3
        self.repl.complete()
        self.repl.matches_iter.is_cseq.return_value = False
        mock_next(self.repl.matches_iter, None)
        self.repl.matches_iter.cur_line.return_value = (None, None)
        self.repl.on_tab()
        self.repl.matches_iter.cur_line.assert_called_once_with()

    def test_tab_completes_common_sequence(self):
        self.repl._current_line = " a"
        self.repl._cursor_offset = 2
        self.repl.matches_iter.matches = ["aaa", "aab", "aac"]
        self.repl.matches_iter.is_cseq.return_value = True
        self.repl.matches_iter.substitute_cseq.return_value = (None, None)
        self.repl.on_tab()
        self.repl.matches_iter.substitute_cseq.assert_called_once_with()


class TestCurtsiesReplFilenameCompletion(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def test_list_win_visible_match_selected_on_tab_multiple_options(self):
        self.repl._current_line = " './'"
        self.repl._cursor_offset = 2
        with mock.patch("bpython.autocomplete.get_completer") as m:
            m.return_value = (
                ["./abc", "./abcd", "./bcd"],
                autocomplete.FilenameCompletion(),
            )
            self.repl.update_completion()
            self.assertEqual(self.repl.list_win_visible, False)
            self.repl.on_tab()
        self.assertEqual(self.repl.current_match, "./abc")
        self.assertEqual(self.repl.list_win_visible, True)

    def test_list_win_not_visible_and_cseq_if_cseq(self):
        self.repl._current_line = " './a'"
        self.repl._cursor_offset = 5
        with mock.patch("bpython.autocomplete.get_completer") as m:
            m.return_value = (
                ["./abcd", "./abce"],
                autocomplete.FilenameCompletion(),
            )
            self.repl.update_completion()
            self.assertEqual(self.repl.list_win_visible, False)
        self.repl.on_tab()
        self.assertEqual(self.repl._current_line, " './abc'")
        self.assertEqual(self.repl.current_match, None)
        self.assertEqual(self.repl.list_win_visible, False)

    def test_list_win_not_visible_and_match_selected_if_one_option(self):
        self.repl._current_line = " './a'"
        self.repl._cursor_offset = 5
        with mock.patch("bpython.autocomplete.get_completer") as m:
            m.return_value = (["./abcd"], autocomplete.FilenameCompletion())
            self.repl.update_completion()
            self.assertEqual(self.repl.list_win_visible, False)
        self.repl.on_tab()
        self.assertEqual(self.repl._current_line, " './abcd'")
        self.assertEqual(self.repl.current_match, None)
        self.assertEqual(self.repl.list_win_visible, False)


# from http://stackoverflow.com/a/17981937/398212 - thanks @rkennedy
@contextmanager
def captured_output():
    new_out, new_err = io.StringIO(), io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    try:
        sys.stdout, sys.stderr = new_out, new_err
        yield sys.stdout, sys.stderr
    finally:
        sys.stdout, sys.stderr = old_out, old_err


def create_repl(**kwargs):
    config = setup_config({"editor": "true"})
    repl = curtsiesrepl.BaseRepl(config, cast(CursorAwareWindow, None), **kwargs)
    os.environ["PAGER"] = "true"
    os.environ.pop("PYTHONSTARTUP", None)
    repl.width = 50
    repl.height = 20
    return repl


class TestFutureImports(TestCase):
    def test_repl(self):
        repl = create_repl()
        with captured_output() as (out, _err):
            repl.push("1 / 2")
        self.assertEqual(out.getvalue(), "0.5\n")

    def test_interactive(self):
        interp = code.InteractiveInterpreter(locals={})
        with captured_output() as (out, _err):
            with tempfile.NamedTemporaryFile(mode="w", suffix=".py") as f:
                f.write("print(1/2)\n")
                f.flush()
                args.exec_code(interp, [f.name])

            repl = create_repl(interp=interp)
            repl.push("1 / 2")

        self.assertEqual(out.getvalue(), "0.5\n0.5\n")


class TestSyntaxWarnings(TestCase):
    def test_syntax_warning_shown_once(self):
        repl = create_repl()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with captured_output():
                repl.push('assert (1 + 1 == 2, "math error")')
        syntax_warnings = [w for w in caught if w.category is SyntaxWarning]
        self.assertEqual(len(syntax_warnings), 1)


class TestStdOutErr(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def test_newline(self):
        self.repl.send_to_stdouterr("\n\n")
        self.assertEqual(self.repl.display_lines[-2], "")
        self.assertEqual(self.repl.display_lines[-1], "")
        self.assertEqual(self.repl.current_stdouterr_line, "")

    def test_leading_newline(self):
        self.repl.send_to_stdouterr("\nfoo\n")
        self.assertEqual(self.repl.display_lines[-2], "")
        self.assertEqual(self.repl.display_lines[-1], "foo")
        self.assertEqual(self.repl.current_stdouterr_line, "")

    def test_no_trailing_newline(self):
        self.repl.send_to_stdouterr("foo")
        self.assertEqual(self.repl.current_stdouterr_line, "foo")

    def test_print_without_newline_then_print_with_leading_newline(self):
        self.repl.send_to_stdouterr("foo")
        self.repl.send_to_stdouterr("\nbar\n")
        self.assertEqual(self.repl.display_lines[-2], "foo")
        self.assertEqual(self.repl.display_lines[-1], "bar")
        self.assertEqual(self.repl.current_stdouterr_line, "")

    def test_control_characters_without_trailing_newline(self):
        # e.g. print("", end="\r") (#900) or sys.stdout.write("\x1b[1;1H")
        # (#985) used to fail an assertion in paint()
        for output, cursor_pos in (
            ("\r", (0, 5)),
            ("\n\r", (1, 5)),
            ("a\tb", (0, 7)),
            ("\x1b[1;1H", (0, 4)),
            ("\x1b[91m", (0, 4)),
        ):
            with self.subTest(output=output):
                repl = create_repl()
                repl.send_to_stdouterr(output)
                self.assertEqual(repl.paint()[1], cursor_pos)

    def test_control_characters_then_wide_characters(self):
        self.repl.send_to_stdouterr("\r")
        self.repl.current_line = "中" * 10
        self.repl.cursor_offset = 3
        self.assertEqual(self.repl.paint()[1], (0, 8))

    def test_control_characters_before_input(self):
        # e.g. 1/0 followed by input("\r> "): after a traceback the current
        # output line is a FmtStr
        self.repl.send_to_stdouterr(fmtstr("ZeroDivisionError\n", fg="red"))
        self.repl.send_to_stdouterr("\r> ")
        self.repl.stdin.has_focus = True
        self.assertEqual(self.repl.paint()[1], (1, 3))

    def test_control_characters_typed_into_input(self):
        self.repl.stdin.has_focus = True
        for key in "a\xadb":  # wcswidth returns -1 for a soft hyphen
            self.repl.stdin.process_event(key)
        self.assertEqual(self.repl.paint()[1], (0, 3))


class TestPredictedIndent(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def test_simple(self):
        self.assertEqual(self.repl.predicted_indent(""), 0)
        self.assertEqual(self.repl.predicted_indent("class Foo:"), 4)
        self.assertEqual(self.repl.predicted_indent("class Foo: pass"), 0)
        self.assertEqual(self.repl.predicted_indent("def asdf():"), 4)
        self.assertEqual(self.repl.predicted_indent("def asdf(): return 7"), 0)

    def test_dedent_after_end_of_block(self):
        for line in ("return", "return 7", "return(7)", "pass  # todo", "..."):
            with self.subTest(line=line):
                self.assertEqual(self.repl.predicted_indent(f"        {line}"), 4)

    def test_no_dedent_after_name_starting_with_keyword(self):
        for line in ("password = 1", "return_value = 1", "breakpoint()"):
            with self.subTest(line=line):
                self.assertEqual(self.repl.predicted_indent(f"        {line}"), 8)

    @unittest.skip("This would be interesting")
    def test_complex(self):
        self.assertEqual(self.repl.predicted_indent("[a, "), 1)
        self.assertEqual(self.repl.predicted_indent("reduce(asdfasdf, "), 7)


class TestCurtsiesReevaluate(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def test_variable_is_cleared(self):
        self.repl._current_line = "b = 10"
        self.repl.on_enter()
        self.assertIn("b", self.repl.interp.locals)
        self.repl.undo()
        self.assertNotIn("b", self.repl.interp.locals)


class TestCurtsiesReevaluateWithImport(TestCase):
    def setUp(self):
        self.repl = create_repl()
        self.open = partial(io.open, mode="wt", encoding="utf-8")
        self.dont_write_bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        self.sys_path = sys.path
        sys.path = self.sys_path[:]

        # Because these tests create Python source files at runtime,
        # it's possible in Python >=3.3 for the importlib.machinery.FileFinder
        # for a directory to have an outdated cache when
        # * a module in that directory is imported,
        # * then a new module is created in that directory,
        # * then that new module is imported.
        # Automatic cache invalidation is based on the second-resolution mtime
        # of the directory, so we need to manually call invalidate_caches().
        #
        # see https://docs.python.org/3/library/importlib.html
        # sections #importlib.machinery.FileFinder and
        # #importlib.invalidate_caches
        invalidate_caches()

    def tearDown(self):
        sys.dont_write_bytecode = self.dont_write_bytecode
        sys.path = self.sys_path

    def push(self, line):
        self.repl._current_line = line
        self.repl.on_enter()

    def head(self, path):
        self.push("import sys")
        self.push(f'sys.path.append("{path}")')

    @staticmethod
    @contextmanager
    def tempfile():
        with tempfile.NamedTemporaryFile(suffix=".py") as temp:
            path, name = os.path.split(temp.name)
            yield temp.name, path, name.replace(".py", "")

    def test_module_content_changed(self):
        with self.tempfile() as (fullpath, path, modname):
            print(modname)
            with self.open(fullpath) as f:
                f.write("a = 0\n")
            self.head(path)
            self.push(f"import {modname}")
            self.push(f"a = {modname}.a")
            self.assertIn("a", self.repl.interp.locals)
            self.assertEqual(self.repl.interp.locals["a"], 0)
            with self.open(fullpath) as f:
                f.write("a = 1\n")
            self.repl.clear_modules_and_reevaluate()
            self.assertIn("a", self.repl.interp.locals)
            self.assertEqual(self.repl.interp.locals["a"], 1)

    def test_import_module_with_rewind(self):
        with self.tempfile() as (fullpath, path, modname):
            print(modname)
            with self.open(fullpath) as f:
                f.write("a = 0\n")
            self.head(path)
            self.push(f"import {modname}")
            self.assertIn(modname, self.repl.interp.locals)
            self.repl.undo()
            self.assertNotIn(modname, self.repl.interp.locals)
            self.repl.clear_modules_and_reevaluate()
            self.assertNotIn(modname, self.repl.interp.locals)
            self.push(f"import {modname}")
            self.push(f"a = {modname}.a")
            self.assertIn("a", self.repl.interp.locals)
            self.assertEqual(self.repl.interp.locals["a"], 0)
            with self.open(fullpath) as f:
                f.write("a = 1\n")
            self.repl.clear_modules_and_reevaluate()
            self.assertIn("a", self.repl.interp.locals)
            self.assertEqual(self.repl.interp.locals["a"], 1)


class TestCurtsiesPagerText(TestCase):
    def setUp(self):
        self.repl = create_repl()
        self.repl.pager = self.assert_pager_gets_unicode

    def assert_pager_gets_unicode(self, text):
        self.assertIsInstance(text, str)

    def test_help(self):
        self.repl.pager(self.repl.help_text())

    @unittest.skipUnless(
        all(map(config.can_encode, "å∂ßƒ")), "Charset can not encode characters"
    )
    def test_show_source_not_formatted(self):
        self.repl.config.highlight_show_source = False
        self.repl.get_source_of_current_name = lambda: "source code å∂ßƒåß∂ƒ"
        self.repl.show_source()

    @unittest.skipUnless(
        all(map(config.can_encode, "å∂ßƒ")), "Charset can not encode characters"
    )
    def test_show_source_formatted(self):
        self.repl.config.highlight_show_source = True
        self.repl.get_source_of_current_name = lambda: "source code å∂ßƒåß∂ƒ"
        self.repl.show_source()


class TestCurtsiesStartup(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def write_startup_file(self, fname, encoding):
        with open(fname, mode="w", encoding=encoding) as f:
            f.write("# coding: ")
            f.write(encoding)
            f.write("\n")
            f.write('a = "äöü"\n')

    def test_startup_event_utf8(self):
        with tempfile.NamedTemporaryFile() as temp:
            self.write_startup_file(temp.name, "utf-8")
            with mock.patch.dict("os.environ", {"PYTHONSTARTUP": temp.name}):
                self.repl.process_event(bpythonevents.RunStartupFileEvent())
        self.assertIn("a", self.repl.interp.locals)

    def test_startup_event_latin1(self):
        with tempfile.NamedTemporaryFile() as temp:
            self.write_startup_file(temp.name, "latin-1")
            with mock.patch.dict("os.environ", {"PYTHONSTARTUP": temp.name}):
                self.repl.process_event(bpythonevents.RunStartupFileEvent())
        self.assertIn("a", self.repl.interp.locals)


class TestCurtsiesPasteEvents(TestCase):
    def setUp(self):
        self.repl = create_repl()

    def test_control_events_in_small_paste(self):
        self.assertGreaterEqual(
            curtsiesrepl.MAX_EVENTS_POSSIBLY_NOT_PASTE,
            6,
            "test assumes UI lag could cause 6 events",
        )
        p = events.PasteEvent()
        p.events = ["a", "b", "c", "d", "<Ctrl-a>", "e"]
        self.repl.process_event(p)
        self.assertEqual(self.repl.current_line, "eabcd")

    def test_control_events_in_large_paste(self):
        """Large paste events should ignore control characters"""
        p = events.PasteEvent()
        p.events = ["a", "<Ctrl-a>"] + [
            "e"
        ] * curtsiesrepl.MAX_EVENTS_POSSIBLY_NOT_PASTE
        self.repl.process_event(p)
        self.assertEqual(
            self.repl.current_line,
            "a" + "e" * curtsiesrepl.MAX_EVENTS_POSSIBLY_NOT_PASTE,
        )

    def paste(self, source):
        """Paste source as the key events curtsies would report for it"""
        p = events.PasteEvent()
        p.events = [
            {" ": "<SPACE>", "\t": "<TAB>", "\n": "<Ctrl-j>"}.get(c, c) for c in source
        ]
        self.repl.process_event(p)
        return [
            line
            for line, line_type in self.repl.all_logical_lines
            if line_type == LineType.INPUT
        ]

    def test_repaint_pasted_output_before_code_finishes(self):
        seen_before_finish = []

        def finish():
            seen_before_finish.append(repaint.call_count)

        self.repl.interp.locals["finish"] = finish
        with (
            self.repl,
            mock.patch.object(
                self.repl, "_paint_paste_output", create=True
            ) as repaint,
            mock.patch.object(curtsiesrepl.time, "monotonic", return_value=5.0),
        ):
            self.paste('print("visible"); finish()\n')
            self.paste('print("second"); finish()\n')

        # Several writes within one paste are coalesced, but a new paste
        # paints its own first output even when it starts immediately.
        self.assertEqual(seen_before_finish, [1, 2])
        self.assertFalse(self.repl.fake_refresh_requested)
        self.assertFalse(self.repl.coderunner.running)

    def test_repeated_content_keys_are_not_compressed(self):
        """A run of spaces is indentation, not a key being held down"""
        for key in ("<SPACE>", "<TAB>", "<Ctrl-j>"):
            with self.subTest(key=key):
                p = events.PasteEvent()
                p.events = [key] * 10
                self.assertIsNone(curtsiesrepl.compress_paste_event(p))

    def test_repeated_control_keys_are_still_compressed(self):
        p = events.PasteEvent()
        p.events = ["<Ctrl-a>"] * 10
        self.assertEqual(curtsiesrepl.compress_paste_event(p), "<Ctrl-a>")

    def test_deep_indentation_is_preserved(self):
        """Indentation long enough to fill a read must survive (#1057)"""
        self.assertEqual(self.paste(" " * 12 + "x"), [])
        self.assertEqual(self.repl.current_line, " " * 12 + "x")

    def test_space_indented_paste(self):
        self.assertEqual(
            self.paste("for i in (1, 2):\n    x = i\n    y = x\n"),
            ["for i in (1, 2):", "    x = i", "    y = x"],
        )

    def test_blank_lines_before_clauses_in_paste(self):
        """Blank lines must not end a block before its other clauses (#382)"""
        self.assertEqual(
            self.paste(
                "try:\n    x = 1\n\nexcept ValueError:\n    x = 2\n"
                "\nelse:\n    x = 3\n\n"
            ),
            [
                "try:",
                "    x = 1",
                "    ",
                "except ValueError:",
                "    x = 2",
                "    ",
                "else:",
                "    x = 3",
                "",
            ],
        )
        self.assertEqual(self.repl.interp.locals["x"], 3)

    def test_tab_indented_paste(self):
        """Tabs carry indentation and must not be dropped (#1057)"""
        self.assertEqual(
            self.paste("for i in (1, 2):\n\tx = i\n\ty = x\n"),
            ["for i in (1, 2):", "    x = i", "    y = x"],
        )

    def type_while_running(self, source, keys):
        """Run source and process keys that were typed before it finished"""
        self.repl.interp.locals["seen"] = []
        self.repl.current_line = source
        p = events.PasteEvent()
        p.events = ["<Ctrl-m>"] + keys
        with self.repl:
            self.repl.process_event(p)
        self.assertFalse(self.repl.coderunner.running)
        return self.repl.interp.locals["seen"]

    def test_keys_typed_while_code_prints(self):
        """Printing code must finish before the next key is handled (#748)"""
        seen = self.type_while_running(
            "print(1); print(2); seen.append(3)", ["<UP>", "<Ctrl-m>", "x"]
        )
        self.assertEqual(seen, [3, 3])
        self.assertEqual(self.repl.current_line, "x")

    def test_keys_typed_before_code_reads_input(self):
        seen = self.type_while_running(
            "print(1); seen.append(input()); print(2); seen.append(3)",
            ["b", "<LEFT>", "a", "<Ctrl-m>", "x"],
        )
        self.assertEqual(seen, ["ab", 3])
        self.assertEqual(self.repl.current_line, "x")

    def test_plain_keys_typed_before_code_reads_input(self):
        """Without special keys the event is handled as a real paste"""
        seen = self.type_while_running(
            "print(1); seen.append(input()); print(2); seen.append(3)",
            ["a", "b", "<Ctrl-m>", "x"],
        )
        self.assertEqual(seen, ["ab", 3])
        self.assertEqual(self.repl.current_line, "x")

    def test_status_message_between_typed_keys(self):
        """A message needs a refresh, but there is no code to resume"""
        seen = self.type_while_running(
            "print(1); seen.append(2)", ["<Ctrl-g>", "x"]
        )
        self.assertEqual(seen, [2])
        self.assertEqual(self.repl.current_line, "x")


if __name__ == "__main__":
    unittest.main()
