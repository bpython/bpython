import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from bpython.paste import PasteFailed, PasteHelper


@unittest.skipIf(sys.platform == "win32", "helper scripts need a shebang")
class TestPasteHelper(unittest.TestCase):
    def make_helper(self, body: str) -> str:
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as f:
            f.write(f"#!{sys.executable}\n{body}\n")
        Path(path).chmod(stat.S_IRWXU)
        self.addCleanup(os.unlink, path)
        return path

    def test_no_output(self) -> None:
        helper = PasteHelper(self.make_helper("import sys; sys.stdin.read()"))
        with self.assertRaisesRegex(PasteFailed, "No output"):
            helper.paste("x = 1")

    def test_whitespace_only_output(self) -> None:
        helper = PasteHelper(
            self.make_helper("import sys; sys.stdin.read(); print('  ')")
        )
        with self.assertRaisesRegex(PasteFailed, "No output"):
            helper.paste("x = 1")

    def test_url_output(self) -> None:
        helper = PasteHelper(
            self.make_helper(
                "import sys; sys.stdin.read(); print('https://example.com/paste/1')"
            )
        )
        self.assertEqual(
            helper.paste("x = 1"), ("https://example.com/paste/1", None)
        )
