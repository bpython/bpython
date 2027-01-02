from curtsies.fmtfuncs import bold, cyan, green, yellow

from bpython.curtsiesfrontend import parse
from bpython.test import unittest


class TestExecArgs(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse.parse("\x01y\x03print\x04"), yellow("print"))

        self.assertEqual(
            parse.parse(
                "\x01y\x03print\x04\x01c\x03 \x04\x01g\x031\x04\x01c"
                "\x03 \x04\x01Y\x03+\x04\x01c\x03 \x04\x01g\x032\x04"
            ),
            yellow("print")
            + cyan(" ")
            + green("1")
            + cyan(" ")
            + bold(yellow("+"))
            + cyan(" ")
            + green("2"),
        )

    def test_parse_text_containing_end_marker(self):
        for text in ("\x04", "a\x04b", "a\x04", "\x04\x04b", "a\x04\x01b"):
            with self.subTest(text=text):
                self.assertEqual(
                    parse.parse(f"\x01y\x03{text}\x04\x01c\x03 \x04"),
                    yellow(text) + cyan(" "),
                )
                self.assertEqual(parse.parse(f"\x01y\x03{text}\x04"), yellow(text))

    def test_peal_off_string(self):
        self.assertEqual(
            parse.peel_off_string("\x01RI\x03]\x04asdf"),
            (
                {
                    "bg": "I",
                    "string": "]",
                    "fg": "R",
                    "colormarker": "\x01RI",
                    "bold": "",
                },
                "asdf",
            ),
        )
