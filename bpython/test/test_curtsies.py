import unittest
from collections import namedtuple
from unittest.mock import Mock

import curtsies.events

from bpython.curtsies import FullCurtsiesRepl, combined_events
from bpython.curtsiesfrontend.events import RefreshRequestEvent

ScheduledEvent = namedtuple("ScheduledEvent", ["when", "event"])


class TestResizeDuringRender(unittest.TestCase):
    def setUp(self):
        repl = self.repl = object.__new__(FullCurtsiesRepl)
        repl.height, repl.width = 24, 80
        repl.scroll_offset = 0
        repl.window = Mock()
        repl.window.get_term_hw.return_value = (30, 90)
        repl.window.get_cursor_vertical_diff.return_value = 1

        def render(array, cursor_pos):
            repl.sigwinch_handler(0, None)
            repl.sigwinch_handler(0, None)
            repl.window.get_cursor_vertical_diff.assert_not_called()
            return 3

        repl.window.render_to_terminal.side_effect = render
        repl.paint = Mock(return_value=([], (0, 0)))

    def test_defer_cursor_query(self):
        repl = self.repl
        repl.process_event_and_paint(None)

        repl.window.get_cursor_vertical_diff.assert_called_once_with()
        self.assertEqual((repl.height, repl.width), (30, 90))
        self.assertEqual(repl.scroll_offset, 2)

    def test_resize_during_exit_preserves_system_exit(self):
        repl = self.repl
        exit_request = SystemExit(19)
        repl.process_event = Mock(side_effect=exit_request)

        with self.assertRaises(SystemExit) as raised:
            repl.process_event_and_paint("x")

        self.assertIs(raised.exception, exit_request)
        repl.window.get_cursor_vertical_diff.assert_called_once_with()
        self.assertEqual(repl.scroll_offset, 2)

    def test_resize_is_immediate_after_failed_render(self):
        repl = self.repl

        def fail(array, cursor_pos):
            repl.sigwinch_handler(0, None)
            repl.window.get_cursor_vertical_diff.assert_not_called()
            raise OSError

        repl.scroll_offset = 4
        repl.window.render_to_terminal.side_effect = fail
        with self.assertRaises(OSError):
            repl.process_event_and_paint(None)
        repl.window.get_cursor_vertical_diff.assert_not_called()

        repl.sigwinch_handler(0, None)
        repl.window.get_cursor_vertical_diff.assert_called_once_with()
        self.assertEqual((repl.height, repl.width), (30, 90))
        self.assertEqual(repl.scroll_offset, 3)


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


if __name__ == "__main__":
    unittest.main()
