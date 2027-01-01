import code
import errno
import io
import os
import pty
import re
import select
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir, redirect_stderr
from pathlib import Path
from textwrap import dedent
from unittest import TestCase
from unittest.mock import patch

from bpython import args
from bpython.config import getpreferredencoding
from bpython.repl import Interpreter


def run_with_tty(command):
    # based on https://stackoverflow.com/questions/52954248/capture-output-as-a-tty-in-python
    master_stdout, slave_stdout = pty.openpty()
    master_stderr, slave_stderr = pty.openpty()
    master_stdin, slave_stdin = pty.openpty()

    p = subprocess.Popen(
        command,
        stdout=slave_stdout,
        stderr=slave_stderr,
        stdin=slave_stdin,
        close_fds=True,
    )
    for fd in (slave_stdout, slave_stderr, slave_stdin):
        os.close(fd)

    readable = [master_stdout, master_stderr]
    result = {master_stdout: b"", master_stderr: b""}
    try:
        while readable:
            ready, _, _ = select.select(readable, [], [], 1)
            for fd in ready:
                try:
                    data = os.read(fd, 512)
                except OSError as e:
                    if e.errno != errno.EIO:
                        raise
                    # EIO means EOF on some systems
                    readable.remove(fd)
                else:
                    if not data:  # EOF
                        readable.remove(fd)
                    result[fd] += data
    finally:
        for fd in (master_stdout, master_stderr, master_stdin):
            os.close(fd)
        if p.poll() is None:
            p.kill()
        p.wait()

    if p.returncode:
        raise RuntimeError(f"Subprocess exited with {p.returncode}")

    return (
        result[master_stdout].decode(getpreferredencoding()),
        result[master_stderr].decode(getpreferredencoding()),
    )


class TestExecArgs(unittest.TestCase):
    def test_exec_directory(self):
        with tempfile.TemporaryDirectory() as tempdir, chdir(tempdir):
            os.mkdir("app")
            self._check_exec_directory("app")

    @unittest.skipIf(sys.platform == "win32", "Creating symlinks may require privileges")
    def test_exec_directory_via_symlink(self):
        with tempfile.TemporaryDirectory() as tempdir, chdir(tempdir):
            os.makedirs("app/child")
            os.symlink("app/child", "link")
            self._check_exec_directory("link/..")

    def _check_exec_directory(self, name):
        Path("app/bpython_sibling.py").write_text("value = 42\n")
        Path("app/__main__.py").write_text(
            dedent("""\
            import sys
            from bpython_sibling import value
            argv = sys.argv
            path = sys.path[0]
            """)
        )
        interpreter = code.InteractiveInterpreter()
        with (
            patch.dict(sys.modules),
            patch.object(sys, "path", sys.path.copy()),
        ):
            args.exec_code(interpreter, [name, "arg"])
        directory = os.path.join(os.getcwd(), name)
        filename = os.path.join(directory, "__main__.py")
        self.assertEqual(interpreter.locals["value"], 42)
        self.assertEqual(interpreter.locals["argv"], [name, "arg"])
        self.assertEqual(interpreter.locals["path"], directory)
        self.assertEqual(interpreter.locals["__name__"], "__main__")
        self.assertEqual(interpreter.locals["__file__"], filename)
        self.assertEqual(interpreter.locals["__spec__"].origin, filename)

    def test_exec_dunder_file(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write(
                dedent("""\
                import sys
                sys.stderr.write(__file__)
                sys.stderr.flush()""")
            )
            f.flush()
            _, stderr = run_with_tty(
                [sys.executable] + ["-m", "bpython.curtsies", f.name]
            )
            self.assertEqual(stderr.strip(), f.name)

    def test_exec_nonascii_file(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write(
                dedent("""\
                # coding: utf-8
                "你好 # nonascii"
                """)
            )
            f.flush()
            _, stderr = run_with_tty(
                [sys.executable, "-m", "bpython.curtsies", f.name],
            )
            self.assertEqual(len(stderr), 0)

    def test_exec_source_encoding(self):
        for source in (
            b"#!/usr/bin/env python\n# coding: latin-1\nvalue = ord('\xe9')\n",
            b"\xef\xbb\xbfvalue = ord('\xc3\xa9')\n",
        ):
            with self.subTest(source=source), tempfile.NamedTemporaryFile() as f:
                f.write(source)
                f.flush()
                interpreter = code.InteractiveInterpreter()
                with (
                    patch.dict(sys.modules),
                    patch.object(sys, "path", sys.path.copy()),
                ):
                    args.exec_code(interpreter, [f.name])
                self.assertEqual(interpreter.locals["value"], 233)

    def test_exec_defines_names_in_main_module(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write(
                dedent("""\
                import pickle

                class Spam:
                    pass

                spam = pickle.loads(pickle.dumps(Spam()))
                """)
            )
            f.flush()
            with (
                patch.dict(sys.modules),
                patch.object(sys, "path", sys.path.copy()),
            ):
                interpreter = Interpreter()
                args.exec_code(interpreter, [f.name])
                self.assertIs(vars(sys.modules["__main__"]), interpreter.locals)
            self.assertIsInstance(
                interpreter.locals["spam"], interpreter.locals["Spam"]
            )
            self.assertEqual(interpreter.locals["__file__"], f.name)

    def test_exec_invalid_source_encoding(self):
        for source in (
            b"# coding: unknown-encoding\nvalue = 1\n",
            b"# coding: ascii\nvalue = '\xe9'\n",
        ):
            with self.subTest(source=source), tempfile.NamedTemporaryFile() as f:
                f.write(source)
                f.flush()
                interpreter = code.InteractiveInterpreter()
                with (
                    redirect_stderr(io.StringIO()) as err,
                    self.assertRaises(SystemExit) as exc,
                ):
                    args.exec_code(interpreter, [f.name])
                self.assertEqual(exc.exception.code, 1)
                self.assertIn(f.name, err.getvalue())
                self.assertNotIn("value", interpreter.locals)

    def test_exec_nonascii_file_linenums(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write(
                dedent("""\
                1/0
                """)
            )
            f.flush()
            _, stderr = run_with_tty(
                [sys.executable, "-m", "bpython.curtsies", f.name],
            )
            self.assertIn("line 1", clean_colors(stderr))


def clean_colors(s):
    return re.sub(r"\x1b[^m]*m", "", s)


class TestParse(TestCase):
    def test_quiet(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            argv = ["--config", f.name]
            self.assertFalse(args.parse(argv, ignore_stdin=True)[1].quiet)
            self.assertTrue(args.parse([*argv, "-q"], ignore_stdin=True)[1].quiet)
            f.write("[general]\nquiet = True\n")
            f.flush()
            self.assertTrue(args.parse(argv, ignore_stdin=True)[1].quiet)

    def test_version(self):
        with self.assertRaises(SystemExit):
            args.parse(["--version"])
