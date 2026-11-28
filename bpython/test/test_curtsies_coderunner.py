import code
import io
import sys
import unittest
from unittest import mock

from bpython.curtsiesfrontend.coderunner import CodeRunner, Done, FakeOutput


class TestCodeRunner(unittest.TestCase):
    def setUp(self):
        self.orig_stdout = sys.stdout
        self.orig_stderr = sys.stderr

    def tearDown(self):
        sys.stdout = self.orig_stdout
        sys.stderr = self.orig_stderr

    def test_simple(self):
        c = CodeRunner(
            request_refresh=lambda: self.orig_stdout.flush() or self.orig_stderr.flush()
        )
        stdout = FakeOutput(c, lambda *args, **kwargs: None, None)
        stderr = FakeOutput(c, lambda *args, **kwargs: None, None)
        sys.stdout = stdout
        sys.stdout = stderr
        c.load_code("1 + 1")
        c.run_code()
        c.run_code()
        c.run_code()

    def test_exception(self):
        c = CodeRunner(
            request_refresh=lambda: self.orig_stdout.flush() or self.orig_stderr.flush()
        )

        def ctrlc():
            raise KeyboardInterrupt()

        stdout = FakeOutput(c, lambda x: ctrlc(), None)
        stderr = FakeOutput(c, lambda *args, **kwargs: None, None)
        sys.stdout = stdout
        sys.stderr = stderr
        c.load_code("1 + 1")
        c.run_code()

    def test_context_is_preserved_between_commands(self):
        interp = code.InteractiveInterpreter(locals={})
        c = CodeRunner(interp=interp)

        c.load_code("import decimal")
        self.assertIsInstance(c.run_code(), Done)

        c.load_code("decimal.getcontext().rounding = decimal.ROUND_HALF_UP")
        c.run_code()

        c.load_code("rounding = decimal.getcontext().rounding")
        c.run_code()

        self.assertEqual(interp.locals["rounding"], "ROUND_HALF_UP")


class TestFakeOutput(unittest.TestCase):
    def assert_unicode(self, s):
        self.assertIsInstance(s, str)

    def test_bytes(self):
        out = FakeOutput(mock.Mock(), self.assert_unicode, None)
        out.write("native string type")

    def real_fileobj(self, errors):
        return io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors=errors)

    def test_encodable_text_is_written_unchanged(self):
        written = []
        out = FakeOutput(mock.Mock(), written.append, self.real_fileobj("strict"))
        out.write("ok \u00e9 \u2713\n")
        self.assertEqual(written, ["ok \u00e9 \u2713\n"])

    def test_unencodable_text_raises_with_strict_errors(self):
        written = []
        out = FakeOutput(mock.Mock(), written.append, self.real_fileobj("strict"))
        with self.assertRaises(UnicodeEncodeError):
            out.write("\udcfc")
        self.assertEqual(written, [])

    def test_unencodable_text_is_escaped_with_backslashreplace(self):
        written = []
        out = FakeOutput(
            mock.Mock(), written.append, self.real_fileobj("backslashreplace")
        )
        out.write("\udcfc\n")
        self.assertEqual(written, ["\\udcfc\n"])
