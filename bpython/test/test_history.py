import tempfile
import unittest
from pathlib import Path

from bpython.config import getpreferredencoding
from bpython.history import History


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.history = History(f"#{x}" for x in range(1000))

    def test_is_at_start(self):
        self.history.first()

        self.assertNotEqual(self.history.index, 0)
        self.assertTrue(self.history.is_at_end)
        self.history.forward()
        self.assertFalse(self.history.is_at_end)

    def test_is_at_end(self):
        self.history.reset()

        self.assertEqual(self.history.index, 0)
        self.assertTrue(self.history.is_at_start)
        self.assertFalse(self.history.is_at_end)

    def test_first(self):
        self.history.first()

        self.assertFalse(self.history.is_at_start)
        self.assertTrue(self.history.is_at_end)

    def test_back(self):
        self.assertEqual(self.history.back(), "#999")
        self.assertNotEqual(self.history.back(), "#999")
        self.assertEqual(self.history.back(), "#997")
        for x in range(997):
            self.history.back()
        self.assertEqual(self.history.back(), "#0")

    def test_forward(self):
        self.history.first()

        self.assertEqual(self.history.forward(), "#1")
        self.assertNotEqual(self.history.forward(), "#1")
        self.assertEqual(self.history.forward(), "#3")
        #  1000 == entries   4 == len(range(1, 3) ===> '#1000' (so +1)
        for x in range(1000 - 4 - 1):
            self.history.forward()
        self.assertEqual(self.history.forward(), "#999")

    def test_append(self):
        self.history.append('print "foo\n"\n')
        self.history.append("\n")

        self.assertEqual(self.history.back(), 'print "foo\n"')

    def test_enter(self):
        self.history.enter("#lastnumber!")

        self.assertEqual(self.history.back(), "#lastnumber!")
        self.assertEqual(self.history.forward(), "#lastnumber!")

    def test_enter_2(self):
        self.history.enter("#50")

        self.assertEqual(self.history.back(), "#509")
        self.assertEqual(self.history.back(), "#508")
        self.assertEqual(self.history.forward(), "#509")

    def test_reset(self):
        self.history.enter("#lastnumber!")
        self.history.reset()

        self.assertEqual(self.history.back(), "#999")
        self.assertEqual(self.history.forward(), "")


class TestHistoryFileAccess(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.filename = Path(self.tempdir.name) / "history_temp_file"
        self.encoding = getpreferredencoding()

        with open(self.filename, "w", encoding=self.encoding, errors="ignore") as f:
            f.write(b"#1\n#2\n".decode())

    def test_load(self):
        history = History()

        history.load(self.filename, self.encoding)
        self.assertEqual(history.entries, ["#1", "#2"])

    def test_append_reload_and_write(self):
        history = History()

        history.append_reload_and_write("#3", self.filename, self.encoding)
        self.assertEqual(history.entries, ["#1", "#2", "#3"])

        history.append_reload_and_write("#4", self.filename, self.encoding)
        self.assertEqual(history.entries, ["#1", "#2", "#3", "#4"])

    def test_save(self):
        history = History()
        for line in ("#1", "#2", "#3", "#4"):
            history.append_to(history.entries, line)

        # save only last 2 lines
        history.save(self.filename, self.encoding, lines=2)

        # load again from the file
        history = History()
        history.load(self.filename, self.encoding)

        self.assertEqual(history.entries, ["#3", "#4"])

    def tearDown(self):
        self.tempdir = None


class TestHistoryForwardIncludeCurrent(unittest.TestCase):
    def setUp(self):
        self.history = History(entries=["alpha", "beta"])
        self.history.enter("zzz")
        self.assertEqual(self.history.back(start=False), "beta")
        self.assertEqual(self.history.back(start=False), "alpha")

    def test_forward_partial_search_include_current(self):
        self.assertEqual(
            self.history.forward(search=True, target="bet", include_current=True),
            "beta",
        )

    def test_forward_prefix_search_include_current(self):
        # The current entry itself matches, so the index must not move.
        self.assertEqual(
            self.history.forward(target="alp", include_current=True), "alpha"
        )
        self.assertEqual(self.history.index, 2)

    def test_forward_search_includes_newest_entry(self):
        for search in (False, True):
            for entries in (["beta"], ["alpha", "beta"]):
                with self.subTest(search=search, entries=entries):
                    history = History(entries)
                    history.enter("draft")
                    history.back(start=False)
                    self.assertEqual(
                        history.forward(
                            search=search, target="bet", include_current=True
                        ),
                        "beta",
                    )
                    self.assertEqual(history.index, 1)
                    self.assertEqual(
                        history.forward(search=search, target="bet"), "draft"
                    )
                    self.assertEqual(history.index, 0)

    def test_forward_search_newest_miss_restores_draft(self):
        history = History(["beta"])
        history.enter("draft")
        history.back(start=False)
        self.assertEqual(
            history.forward(target="missing", include_current=True), "draft"
        )
        self.assertEqual(history.index, 0)

    def test_forward_search_default_unchanged(self):
        self.assertEqual(self.history.forward(search=True, target="bet"), "beta")


class TestHistoryForwardSearchCost(unittest.TestCase):
    def test_forward_search_does_not_rebuild_full_history_for_each_entry(self):
        class CountingEntries(list):
            def __init__(self, entries):
                super().__init__(entries)
                self.reversals = 0

            def __reversed__(self):
                self.reversals += 1
                return super().__reversed__()

        for search in (False, True):
            for include_current in (False, True):
                for match in (False, True):
                    with self.subTest(
                        search=search, include_current=include_current, match=match
                    ):
                        latest = "new needle" if search else "needle new"
                        history = History(
                            ["oldest"]
                            + [f"ordinary {i}" for i in range(100)]
                            + [latest]
                        )
                        history.enter("draft")
                        history.first()
                        entries = CountingEntries(history.entries)
                        history.entries = entries
                        target = "needle" if match else "missing"
                        self.assertEqual(
                            history.forward(
                                search=search,
                                target=target,
                                include_current=include_current,
                            ),
                            latest if match else "draft",
                        )
                        # A scan may take a single snapshot, but must not
                        # recreate the reversed history for every candidate.
                        self.assertLessEqual(entries.reversals, 1)
                        self.assertEqual(history.index, 1 if match else 0)
                        self.assertEqual(history.saved_line, "draft")
