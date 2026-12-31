import contextlib
import stat
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path

from bpython.paste import PasteFailed, PasteHelper


class TestPasteHelper(unittest.TestCase):
    @contextlib.contextmanager
    def make_helper(self, body: str) -> Iterator[str]:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "helper.py"
            path.write_text(f"#!{sys.executable}\n{body}\n")
            path.chmod(stat.S_IRWXU)
            yield str(path)

    def test_no_output(self) -> None:
        with self.make_helper("import sys; sys.stdin.read()") as path:
            helper = PasteHelper(path)
            with self.assertRaisesRegex(PasteFailed, "No output"):
                helper.paste("x = 1")

    def test_whitespace_only_output(self) -> None:
        with self.make_helper(
            "import sys; sys.stdin.read(); print('  ')"
        ) as path:
            helper = PasteHelper(path)
            with self.assertRaisesRegex(PasteFailed, "No output"):
                helper.paste("x = 1")

    def test_url_output(self) -> None:
        with self.make_helper(
            "import sys; sys.stdin.read(); "
            "print('https://example.com/paste/1')"
        ) as path:
            helper = PasteHelper(path)
            self.assertEqual(
                helper.paste("x = 1"), ("https://example.com/paste/1", None)
            )
