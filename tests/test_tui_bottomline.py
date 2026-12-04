# Bottom info line seam: state -> help mapping and one painted row per frame
"""
			BOTTOM LINE SEAM
			================
#134: every pane delegates its last row to `tui.bottomline`. The assertions read
the mapping through the seam itself, never a copied literal, and the frame
tests count the seam's text once so a pane that paints its own hint row fails.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import module_isolation  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

import tui  # noqa: E402
from program import stream, tui_paint, tui_stream  # noqa: E402

TRUE = tui.Capabilities(level="true", unicode=True, width=100,
						isatty=True, plain=False, reason="test")


class FakeScreen:
	def __init__(self, width=100, height=30):
		self._size = (width, height)
		self.text = []

	def size(self):
		return self._size

	def write(self, text):
		self.text.append(text)

	def flush(self):
		pass

	def frame(self):
		return tui.strip_ansi("".join(self.text))


class FakeSession:
	def __init__(self, status="running"):
		self.status = status
		self.screen = None
		self.error = None

	@property
	def alive(self):
		return self.status == "running"

	def feed(self):
		return 0

	def resize(self, columns, lines):
		pass

	def close(self, blocking=False):
		pass


def _item():
	return {"kind": "script", "id": "demo", "label": "demo",
			"description": "A demo script.", "path": "", "doc": "",
			"usage": [], "args": [], "terminal": "inline"}


def _state(**overrides):
	state = {"items": [_item()], "focus": 0, "mode": "browse",
			 "pane": "left", "history": [], "history_focus": 0, "help": False,
			 "help_scroll": 0, "saved": None, "args": None, "options": None,
			 "stream": None}
	state.update(overrides)
	return state


SAMPLE = (
	({"mode": "browse", "pane": "left"}, "left"),
	({"mode": "browse", "pane": "right"}, "right"),
	({"mode": "browse", "pane": "right", "help": True}, "help"),
	({"mode": "history", "pane": "right"}, "history"),
	({"mode": "options", "pane": "right"}, "options"),
	({"mode": "args", "pane": "right"}, "args"),
	({"mode": "args", "pane": "right", "args": {"editing": True}},
	 "args_edit"),
)


class MappingTest(unittest.TestCase):
	"""Each launcher state names one context, and the seam owns its text."""

	def test_every_state_maps_to_its_context(self):
		for overrides, expected in SAMPLE:
			state = _state(**overrides)
			self.assertEqual(tui_paint._bottom_context(state),
							 (expected, None), overrides)

	def test_every_context_has_text_and_the_states_differ(self):
		text = {context: tui.bottomline.help_text(context)
				for context in tui.bottomline.TEXTS}
		for context, line in text.items():
			self.assertTrue(line.strip(), context)
		for context in ("left", "right", "help", "history", "options",
						"args", "args_edit", "stream", "stream_exited"):
			same = [other for other, line in text.items()
					if other != context and line == text[context]]
			self.assertEqual(same, [], "shares the seam line: " + context)

	def test_an_unknown_context_falls_back_to_the_default(self):
		self.assertEqual(tui.bottomline.help_text("no-such-pane"),
						 tui.bottomline.help_text("left"))

	def test_the_console_states_pick_their_context(self):
		self.assertEqual(
			tui_paint._bottom_context(
				_state(mode="stream",
					   stream={"session": FakeSession("running")})),
			("stream", None))
		self.assertEqual(
			tui_paint._bottom_context(
				_state(mode="stream",
					   stream={"session": FakeSession(stream.EXITED)})),
			("stream_exited", stream.EXITED))
		self.assertEqual(
			tui_paint._bottom_context(
				_state(mode="stream",
					   stream={"session": FakeSession(stream.START_FAILED)})),
			("stream_failed", None))

	def test_the_exit_line_names_the_status_it_was_given(self):
		for status in (stream.EXITED, stream.KILLED):
			line = tui.bottomline.help_text("stream_exited", status=status)
			self.assertTrue(line.startswith(status.upper()), line)
		self.assertNotEqual(
			tui.bottomline.help_text("stream_exited", status=stream.EXITED),
			tui.bottomline.help_text("stream_exited", status=stream.KILLED))


class PaintTest(unittest.TestCase):
	"""The seam paints the last row; the launcher panes never do it themselves."""

	def test_paint_covers_the_last_row_with_the_seam_text(self):
		canvas = tui.Canvas(40, 3)
		tui.bottomline.paint(canvas, "right", 40, TRUE)
		self.assertEqual(canvas.region(0, 2, 40, 1)[0].strip(),
						 tui.truncate(tui.bottomline.help_text("right"), 40))
		self.assertEqual("".join(canvas.region(0, 0, 40, 2)).strip(), "")

	def test_a_frame_paints_the_seam_text_once(self):
		for overrides, context in SAMPLE[:6]:
			screen = FakeScreen()
			tui_paint.draw(screen, _state(**overrides), TRUE)
			line = tui.bottomline.help_text(context)
			self.assertEqual(screen.frame().count(line), 1,
							 "{}: {!r}".format(context, line))

	def test_the_stream_pane_leaves_the_whole_interior_to_the_child(self):
		self.assertEqual(tui_stream._child_size(80, 24), (78, 22))
		screen = FakeScreen()
		state = _state(mode="stream",
					   stream={"session": FakeSession("running"), "id": "demo",
							   "scroll": None, "page": 1, "size": None})
		tui_paint.draw(screen, state, TRUE)
		text = screen.frame()
		self.assertIn(tui.bottomline.help_text("stream"), text)
		self.assertNotIn(tui.bottomline.help_text(
			"stream_exited", status=stream.EXITED), text)


if __name__ == "__main__":
	unittest.main()
