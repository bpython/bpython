import tempfile
import unittest
from pathlib import Path
from typing import cast

from curtsies.window import CursorAwareWindow

from bpython import config
from bpython.curtsiesfrontend import repl as curtsiesrepl
from bpython.editor import EditMode, Editor, EditorAction, EmacsEditor, create_editor
from bpython.test.test_curtsies_repl import create_repl, setup_config
from bpython.vi import ViEditor, ViMode


def feed(editor, keys, line="", cursor=0):
    """Feed keys, simulating a frontend that inserts in insert mode."""
    result = None
    for key in keys:
        result = editor.feed(key, line, cursor)
        if not result.handled and editor.mode == ViMode.INSERT and len(key) == 1:
            line = line[:cursor] + key + line[cursor:]
            cursor += 1
        else:
            line, cursor = result.line, result.cursor_offset
    return line, cursor


class TestViEditor(unittest.TestCase):
    def test_insert_and_escape(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["i", "a", "b", "c"])
        self.assertEqual(editor.mode, ViMode.INSERT)
        self.assertEqual((line, cursor), ("abc", 3))
        line, cursor = feed(editor, ["<ESC>"], line, cursor)
        self.assertEqual(editor.mode, ViMode.NORMAL)
        self.assertEqual((line, cursor), ("abc", 2))

    def test_insert_mode_keys_are_not_handled(self):
        editor = ViEditor()
        feed(editor, ["i"])
        result = editor.feed("x", "", 0)
        self.assertFalse(result.handled)

    def test_motions(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["w"], "foo bar_baz qux", 0)
        self.assertEqual(cursor, 4)
        line, cursor = feed(editor, ["w"], line, cursor)
        self.assertEqual(cursor, 12)
        line, cursor = feed(editor, ["b"], line, cursor)
        self.assertEqual(cursor, 4)
        line, cursor = feed(editor, ["e"], line, cursor)
        self.assertEqual(cursor, 10)
        line, cursor = feed(editor, ["$"], line, cursor)
        self.assertEqual(cursor, 14)
        line, cursor = feed(editor, ["0"], line, cursor)
        self.assertEqual(cursor, 0)
        line, cursor = feed(editor, ["^"], "  foo", 4)
        self.assertEqual(cursor, 2)
        line, cursor = feed(editor, ["h", "l", "l"], "abc", 1)
        self.assertEqual(cursor, 2)

    def test_counts_and_operators(self):
        editor = ViEditor()
        line, _cursor = feed(editor, ["2", "d", "w"], "one two three four", 0)
        self.assertEqual(line, "three four")
        line, _cursor = feed(editor, ["d", "2", "w"], "one two three four", 0)
        self.assertEqual(line, "three four")
        line, _cursor = feed(editor, ["d", "e"], "foo bar", 0)
        self.assertEqual(line, " bar")
        line, _cursor = feed(editor, ["d", "$"], "foo bar", 0)
        self.assertEqual(line, "")
        line, _cursor = feed(editor, ["d", "b"], "foo bar", 4)
        self.assertEqual(line, "bar")

    def test_linewise_operators(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["d", "d"], "print(1)", 3)
        self.assertEqual((line, cursor), ("", 0))
        self.assertEqual(editor.register, "print(1)")
        line, cursor = feed(editor, ["c", "c", "x", "<ESC>"], "abc", 1)
        self.assertEqual(line, "x")
        self.assertEqual(editor.mode, ViMode.NORMAL)
        line, cursor = feed(editor, ["y", "y"], "abc", 1)
        self.assertEqual(editor.register, "abc")
        self.assertEqual(line, "abc")

    def test_delete_and_paste(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["2", "x"], "abcdef", 1)
        self.assertEqual(line, "adef")
        line, cursor = feed(editor, ["X"], line, cursor)
        self.assertEqual(line, "def")
        line, cursor = feed(editor, ["y", "w", "p"], "foo bar", 0)
        self.assertEqual(line, "ffoo oo bar")
        line, cursor = feed(editor, ["P"], "foo bar", 0)
        self.assertEqual(line, "foo foo bar")

    def test_find_motions(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["f", "a"], "xayaza", 0)
        self.assertEqual(cursor, 1)
        line, cursor = feed(editor, [";"], line, cursor)
        self.assertEqual(cursor, 3)
        line, cursor = feed(editor, [","], line, cursor)
        self.assertEqual(cursor, 1)
        line, cursor = feed(editor, ["t", "z"], line, cursor)
        self.assertEqual(cursor, 3)
        line, cursor = feed(editor, ["d", "f", ";"], "a;b;c", 0)
        self.assertEqual(line, "b;c")
        line, cursor = feed(editor, ["c", "t", ";"], "a;b;c", 0)
        self.assertEqual((line, editor.mode), (";b;c", ViMode.INSERT))

    def test_replace_and_substitute(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["r", "x"], "abc", 1)
        self.assertEqual(line, "axc")
        line, cursor = feed(editor, ["R", "y", "z", "<ESC>"], line, cursor)
        self.assertEqual(line, "ayz")
        self.assertEqual(editor.mode, ViMode.NORMAL)
        line, cursor = feed(editor, ["s", "Q", "<ESC>"], "abc", 1)
        self.assertEqual(line, "aQc")

    def test_visual_mode(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["v", "l", "l", "d"], "abcdef", 1)
        self.assertEqual((line, cursor), ("aef", 1))
        self.assertEqual(editor.mode, ViMode.NORMAL)
        self.assertEqual(editor.register, "bcd")
        line, cursor = feed(editor, ["v", "e", "y"], "foo bar", 0)
        self.assertEqual(editor.register, "foo")
        line, cursor = feed(editor, ["v", "l", "<ESC>"], "abc", 0)
        self.assertEqual(editor.mode, ViMode.NORMAL)

    def test_undo(self):
        editor = ViEditor()
        line, cursor = feed(editor, ["i", "x", "<ESC>"], "abc", 2)
        self.assertEqual(line, "abxc")
        line, cursor = feed(editor, ["u"], line, cursor)
        self.assertEqual((line, cursor), ("abc", 2))
        line, cursor = feed(editor, ["x", "u"], line, cursor)
        self.assertEqual(line, "abc")

    def test_normal_mode_swallows_unknown_characters(self):
        editor = ViEditor()
        line, _cursor = feed(editor, list("zqme"), "abc", 0)
        # "e" is a motion, so the cursor may move, but nothing is typed
        self.assertEqual(line, "abc")

    def test_empty_line(self):
        editor = ViEditor()
        for key in ["h", "l", "w", "e", "b", "$", "x", "X", "p", "u", "d", "d"]:
            editor.feed(key, "", 0)
        self.assertEqual(editor.mode, ViMode.NORMAL)

    def test_search(self):
        editor = ViEditor()
        result = None
        for key in ["/", "b", "a", "r", "\n"]:
            result = editor.feed(key, "foo bar", 0)
        self.assertEqual(result.action, EditorAction.SEARCH_FORWARD)
        self.assertEqual(result.action_arg, "bar")
        result = editor.feed("n", "foo bar", 0)
        self.assertEqual(result.action, EditorAction.SEARCH_FORWARD)
        self.assertEqual(result.action_arg, ("bar", 1))
        result = editor.feed("N", "foo bar", 0)
        self.assertEqual(result.action, EditorAction.SEARCH_BACKWARD)

    def test_new_line_resets_mode_but_keeps_register(self):
        editor = ViEditor()
        feed(editor, ["d", "d"], "abc", 0)
        feed(editor, ["i", "x"])
        editor.new_line()
        self.assertEqual(editor.mode, ViMode.NORMAL)
        self.assertEqual(editor.register, "abc")


class TestViConfig(unittest.TestCase):
    def load_config(self, content):
        with tempfile.NamedTemporaryFile("w", suffix=".config") as f:
            f.write(content)
            f.flush()
            return config.Config(Path(f.name))

    def test_default_is_emacs(self):
        self.assertEqual(self.load_config("").edit_mode, EditMode.EMACS)

    def test_vi(self):
        struct = self.load_config("[general]\nedit_mode = vi\n")
        self.assertEqual(struct.edit_mode, EditMode.VI)

    def test_invalid_falls_back_to_emacs(self):
        struct = self.load_config("[general]\nedit_mode = nano\n")
        self.assertEqual(struct.edit_mode, EditMode.EMACS)


class TestEditorInterface(unittest.TestCase):
    def test_create_editor_selects_implementation(self):
        emacs = create_editor(EditMode.EMACS)
        vi = create_editor(EditMode.VI)
        self.assertIsInstance(emacs, Editor)
        self.assertIsInstance(emacs, EmacsEditor)
        self.assertIsNone(emacs.status_label)
        self.assertIsInstance(vi, Editor)
        self.assertIsInstance(vi, ViEditor)
        self.assertEqual(vi.status_label, "[NORMAL]")

    def test_emacs_editor_handles_readline_edits(self):
        from curtsies.configfile_keynames import keymap as key_dispatch

        from bpython.curtsiesfrontend.manual_readline import edit_keys

        configured = edit_keys.mapping_with_config(setup_config({}), key_dispatch)
        editor = EmacsEditor(configured)
        self.assertFalse(editor.feed("a", "hello", 5).handled)
        res = editor.handle_edit_key("<Ctrl-a>", "hello", 5)
        self.assertTrue(res.handled)
        self.assertEqual((res.line, res.cursor_offset), ("hello", 0))
        res = editor.handle_edit_key("<Ctrl-k>", "hello", 2)
        self.assertTrue(res.handled)
        self.assertEqual(
            (res.line, res.cursor_offset, res.cut_buffer), ("he", 2, "llo")
        )

    def test_config_loads_edit_mode_enum(self):
        import tempfile
        from pathlib import Path

        from bpython.config import Config

        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config"
            cfg_file.write_text("[general]\nedit_mode = vi\n", encoding="utf-8")
            cfg = Config(cfg_file)
            self.assertIs(cfg.edit_mode, EditMode.VI)

            cfg_file.write_text("[general]\nedit_mode = bogus\n", encoding="utf-8")
            cfg_bad = Config(cfg_file)
            self.assertIs(cfg_bad.edit_mode, EditMode.EMACS)


def create_vi_repl():
    repl_config = setup_config({"editor": "true", "edit_mode": EditMode.VI})
    repl = curtsiesrepl.BaseRepl(repl_config, cast(CursorAwareWindow, None))
    repl.width = 80
    repl.height = 20
    return repl


def type_line(repl, text):
    repl.process_event("i")
    for char in text:
        repl.process_event("<SPACE>" if char == " " else char)
    repl.process_event("<ESC>")
    repl.process_event("\n")


class TestViRepl(unittest.TestCase):
    def setUp(self):
        self.repl = create_vi_repl()

    def test_starts_in_normal_mode_with_status(self):
        self.assertEqual(self.repl.editor.mode, ViMode.NORMAL)
        self.assertIn("NORMAL", self.repl.status_bar.current_line)

    def test_typing_requires_insert_mode(self):
        self.repl.process_event("x")
        self.repl.process_event("q")
        self.assertEqual(self.repl.current_line, "")
        self.repl.process_event("i")
        self.assertIn("INSERT", self.repl.status_bar.current_line)
        for char in "a = 1":
            self.repl.process_event("<SPACE>" if char == " " else char)
        self.assertEqual(self.repl.current_line, "a = 1")
        self.repl.process_event("<ESC>")
        self.assertEqual(self.repl.editor.mode, ViMode.NORMAL)
        self.assertEqual(self.repl.cursor_offset, 4)

    def test_execute_from_normal_and_insert(self):
        type_line(self.repl, "b = 2")
        self.assertEqual(self.repl.history, ["b = 2"])
        self.assertEqual(self.repl.editor.mode, ViMode.NORMAL)
        # enter in insert mode executes too and resets to normal mode
        self.repl.process_event("i")
        for char in "c = 3":
            self.repl.process_event("<SPACE>" if char == " " else char)
        self.assertEqual(self.repl.editor.mode, ViMode.INSERT)
        self.repl.process_event("\n")
        self.assertEqual(self.repl.history, ["b = 2", "c = 3"])
        self.assertEqual(self.repl.editor.mode, ViMode.NORMAL)

    def test_motions_and_undo(self):
        self.repl.process_event("i")
        for char in "foo bar":
            self.repl.process_event("<SPACE>" if char == " " else char)
        self.repl.process_event("<ESC>")
        self.repl.process_event("0")
        self.repl.process_event("d")
        self.repl.process_event("w")
        self.assertEqual(self.repl.current_line, "bar")
        self.repl.process_event("u")
        self.assertEqual(self.repl.current_line, "foo bar")

    def test_history_motions(self):
        type_line(self.repl, "x = 1")
        type_line(self.repl, "y = 2")
        self.repl.process_event("k")
        self.assertEqual(self.repl.current_line, "y = 2")
        self.repl.process_event("k")
        self.assertEqual(self.repl.current_line, "x = 1")
        self.repl.process_event("j")
        self.assertEqual(self.repl.current_line, "y = 2")
        self.repl.process_event("j")
        self.assertEqual(self.repl.current_line, "")

    def test_search_history(self):
        type_line(self.repl, "alpha = 1")
        type_line(self.repl, "beta = 2")
        self.repl.process_event("/")
        for char in "alpha":
            self.repl.process_event(char)
        self.repl.process_event("\n")
        self.assertEqual(self.repl.current_line, "alpha = 1")

    def test_paint(self):
        self.repl.process_event("i")
        self.repl.process_event("x")
        array, _cursor = self.repl.paint()
        self.assertGreater(array.shape[1], 0)

    def test_emacs_mode_is_unaffected(self):
        repl = create_repl()
        self.assertEqual(repl.config.edit_mode, EditMode.EMACS)
        repl.process_event("i")
        self.assertEqual(repl.current_line, "i")


if __name__ == "__main__":
    unittest.main()
