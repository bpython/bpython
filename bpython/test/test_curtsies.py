import unittest
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import curtsies.events

from bpython.config import Config
from bpython.curtsies import FullCurtsiesRepl, combined_events
from bpython.curtsiesfrontend.events import RefreshRequestEvent
from bpython.test import TEST_CONFIG

ScheduledEvent = namedtuple("ScheduledEvent", ["when", "event"])


class EventGenerator:
    def __init__(self, initial_events=(), scheduled_events=()):
        self._events = []
        self._current_tick = 0
        for e in initial_events:
            self.schedule_event(e, 0)
        for e, w in scheduled_events:
            self.schedule_event(e, w)

    def schedule_event(self, event, when):
        self._events.append(ScheduledEvent(when, event))
        self._events.sort()

    def send(self, timeout=None):
        if timeout not in [None, 0]:
            raise ValueError(f"timeout value {timeout!r} not supported")
        if not self._events:
            return None
        if self._events[0].when <= self._current_tick:
            return self._events.pop(0).event

        if timeout == 0:
            return None
        elif timeout is None:
            e = self._events.pop(0)
            self._current_tick = e.when
            return e.event
        else:
            raise ValueError(f"timeout value {timeout!r} not supported")

    def tick(self, dt=1):
        self._current_tick += dt
        return self._current_tick


class TestCurtsiesPasteDetection(unittest.TestCase):
    def test_paste_threshold(self):
        eg = EventGenerator(list("abc"))
        cb = combined_events(eg, paste_threshold=3)
        e = next(cb)
        self.assertIsInstance(e, curtsies.events.PasteEvent)
        self.assertEqual(e.events, list("abc"))
        self.assertEqual(next(cb), None)

        eg = EventGenerator(list("abc"))
        cb = combined_events(eg, paste_threshold=4)
        self.assertEqual(next(cb), "a")
        self.assertEqual(next(cb), "b")
        self.assertEqual(next(cb), "c")
        self.assertEqual(next(cb), None)

    def test_event_caused_by_key_comes_before_next_key(self):
        """Code paused for a refresh must be resumed first (#748)"""
        eg = EventGenerator(["a", "b"])
        cb = combined_events(eg, paste_threshold=3)
        self.assertEqual(next(cb), "a")
        refresh = RefreshRequestEvent()
        eg.schedule_event(refresh, 0)
        self.assertIs(next(cb), refresh)
        # "c" is read ahead, but must also wait for what "b" causes
        eg.schedule_event("c", 0)
        self.assertEqual(next(cb), "b")
        refresh = RefreshRequestEvent()
        eg.schedule_event(refresh, 0)
        self.assertIs(next(cb), refresh)
        self.assertEqual(next(cb), "c")
        self.assertEqual(next(cb), None)

    def test_set_timeout(self):
        eg = EventGenerator("a", zip("bcdefg", [1, 2, 3, 3, 3, 4]))
        eg.schedule_event(curtsies.events.SigIntEvent(), 5)
        eg.schedule_event("h", 6)
        cb = combined_events(eg, paste_threshold=3)
        self.assertEqual(next(cb), "a")
        self.assertEqual(cb.send(0), None)
        self.assertEqual(next(cb), "b")
        self.assertEqual(cb.send(0), None)
        eg.tick()
        self.assertEqual(cb.send(0), "c")
        self.assertEqual(cb.send(0), None)
        eg.tick()
        self.assertIsInstance(cb.send(0), curtsies.events.PasteEvent)
        self.assertEqual(cb.send(0), None)
        self.assertEqual(cb.send(None), "g")
        self.assertEqual(cb.send(0), None)
        eg.tick(1)
        self.assertIsInstance(cb.send(0), curtsies.events.SigIntEvent)
        self.assertEqual(cb.send(0), None)
        self.assertEqual(cb.send(None), "h")
        self.assertEqual(cb.send(None), None)


class TestCurtsiesThreadOutput(unittest.TestCase):
    def test_background_output_is_displayed_in_write_order(self):
        pending_events = []
        with (
            mock.patch("bpython.curtsies.curtsies.input.Input") as input_class,
            mock.patch("bpython.curtsies.curtsies.window.CursorAwareWindow") as window,
        ):
            input_class.return_value.original_stty = None
            input_class.return_value.threadsafe_event_trigger.side_effect = (
                lambda event: lambda: pending_events.append(event())
            )
            window.return_value.render_to_terminal.return_value = 0
            repl = FullCurtsiesRepl(Config(TEST_CONFIG))
        repl.height, repl.width = 8, 40

        def write_background():
            repl.stdout.write("first\n")
            repl.stderr.write("second\n")

        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(write_background).result(timeout=5)
            self.assertEqual(len(pending_events), 1)
            self.assertEqual(repl.all_logical_lines, [])

            repl.stdout.write("third\n")
            self.assertEqual(
                [line for line, _ in repl.all_logical_lines],
                ["first", "second", "third"],
            )
            repl.process_event_and_paint(pending_events.pop())

            executor.submit(repl.stdout.write, "fourth\n").result(timeout=5)
            repl.process_event_and_paint(pending_events.pop())
            self.assertEqual(
                [line for line, _ in repl.all_logical_lines],
                ["first", "second", "third", "fourth"],
            )


if __name__ == "__main__":
    unittest.main()
