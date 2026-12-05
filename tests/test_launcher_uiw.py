# Launcher menu paging, mouse draft commit, narrow fields and button LEFT
"""
			LAUNCHER UI REGRESSIONS
			======================
Issue #146: PgUp/PgDn page the focused left menu and stop at its ends.
Issue #147: a mouse click outside a live field commits a valid draft and
moves the focus; an invalid draft stays open (only ESC cancels).
Issue #148: a narrow pane shortens a text field instead of painting its row
over the frame border, so the closing bracket stays on screen.
Issue #149: LEFT from the right options button selects the left button
instead of leaving the pane.

These call the launcher's pure seams; no terminal is opened.
"""

import sys
import tempfile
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
from program import tui_browse, tui_options, views_tui  # noqa: E402
from tui import config  # noqa: E402


def _cap():
	return tui.Capabilities(level="16", unicode=True, width=100,
						   isatty=True, plain=False, reason="test")


def _item():
	return {"kind": "script", "id": "demo", "label": "demo",
			"description": "", "path": "", "doc": "", "usage": [],
			"args": [], "terminal": "inline"}


def _drawn(widget):
	"""Characters the widget paints, keyed by coordinate."""
	painted = {}

	class Recorder:
		def draw_char(self, x, y, char, color=None):
			painted[(x, y)] = char

		def draw_text(self, x, y, text, color=None):
			for offset, char in enumerate(str(text)):
				self.draw_char(x + offset, y, char, color)

	widget.draw(Recorder(), focused=False)
	return painted


class _OptionsCase(unittest.TestCase):
	"""A temporary config so the pane's controls read and write nothing real."""

	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		self.previous = config.CONFIG_FILE
		config.CONFIG_FILE = Path(self.folder.name) / "config.ini"
		self.addCleanup(setattr, config, "CONFIG_FILE", self.previous)

	def options_state(self, width=60):
		state = {"items": [_item()], "focus": 0, "mode": "options",
				 "pane": "right", "right_width": width, "options": None,
				 "saved": None, "cap": _cap()}
		options = tui_options._options_rows(state, width, _cap())
		state["options"] = options
		body = tui_options._options_rows_body(state, width, _cap())
		return state, options, body

	@staticmethod
	def place(widget, x, y):
		widget.x, widget.y = x, y


class MenuPageKeyTests(unittest.TestCase):
	"""#146: PgUp/PgDn move by a page and clamp at the list ends."""

	def state(self, count=12, focus=2, page=5):
		items = [dict(_item(), id="s%d" % index, label="s%d" % index)
				 for index in range(count)]
		return {"items": items, "focus": focus, "mode": "browse",
				"pane": "left", "args": None,
				"scroll_follow": {"SCRIPTS": False}, "left_page": page}

	def test_pagedown_pages_then_clamps_at_the_last_item(self):
		state = self.state()
		tui_browse._browse_key(state, "pagedown")
		self.assertEqual(state["focus"], 7)
		self.assertEqual(state["scroll_follow"], {},
						 "a page move must resume the scroll chase")
		tui_browse._browse_key(state, "pagedown")
		self.assertEqual(state["focus"], 11, "a page past the end is clamped")
		tui_browse._browse_key(state, "pagedown")
		self.assertEqual(state["focus"], 11)

	def test_pageup_clamps_at_the_first_item(self):
		state = self.state(focus=3)
		tui_browse._browse_key(state, "pageup")
		self.assertEqual(state["focus"], 0)
		tui_browse._browse_key(state, "pageup")
		self.assertEqual(state["focus"], 0)


class NarrowFieldTests(_OptionsCase):
	"""#148: the field clamps to the frame and keeps its closing bracket."""

	def test_the_editor_field_stays_inside_the_border(self):
		for width in (31, 39, 52, 80):
			with self.subTest(width=width):
				state, options, body = self.options_state(width)
				editor = next(row for row in options["rows"]
							  if row["kind"] == "text")
				line = next(tui.strip_ansi(row["line"]) for row in body
							if "Preferred editor" in tui.strip_ansi(
								row["line"]))
				self.assertLessEqual(len(line), width - 3,
									 "the row paints over the frame border")
				field = editor["widget"]
				self.assertGreaterEqual(field.width, 2)
				drawn = _drawn(field)
				self.assertEqual(drawn[(field.x + field.width - 1, field.y)],
								 "]")

	def test_the_scrollback_field_stays_inside_the_border(self):
		for width in (27, 31, 39, 52):
			with self.subTest(width=width):
				state, options, body = self.options_state(width)
				row = next(entry for entry in options["rows"]
						   if entry["kind"] == "scrollback")
				body_row = next(entry for entry in body
								if entry["control"] is row)
				widget, indent = body_row["widgets"][0]
				self.assertLessEqual(indent + widget.width, width - 2)


class MouseCommitTests(_OptionsCase):
	"""#147: a click outside the live field commits a valid draft."""

	def test_a_valid_draft_commits_and_the_click_moves_focus(self):
		state, options, _body = self.options_state()
		editor = next(row for row in options["rows"]
					  if row["kind"] == "text")
		check = next(row for row in options["rows"]
					 if row["kind"] == "check")
		field = editor["widget"]
		field.begin()
		field.value, field.cursor = "nano -w", len("nano -w")
		options["editing"] = True
		options["focus"] = options["rows"].index(editor)
		self.place(field, 10, 5)
		self.place(check["widget"], 30, 2)
		state["right_widgets"] = [(field, {"control": editor}),
								  (check["widget"], {"control": check})]

		views_tui._mouse(state, ("press", 31, 2, ()))
		self.assertFalse(options["editing"])
		self.assertFalse(field.editing)
		self.assertEqual(field.value, "nano -w")
		self.assertEqual(options["focus"], options["rows"].index(check))
		self.assertEqual(state["pane"], "right")

	def test_an_invalid_draft_stays_open_and_holds_the_focus(self):
		state, options, _body = self.options_state()
		row = next(entry for entry in options["rows"]
				   if entry["kind"] == "history")
		check = next(entry for entry in options["rows"]
					 if entry["kind"] == "check")
		limit = row["limit"]
		options["focus"] = options["rows"].index(row)
		options["editing"] = True
		limit.begin()
		limit.value, limit.cursor = "", 0
		self.place(limit, 10, 6)
		self.place(check["widget"], 30, 2)
		state["right_widgets"] = [(limit, {"control": row}),
								  (check["widget"], {"control": check})]

		views_tui._mouse(state, ("press", 31, 2, ()))
		self.assertTrue(options["editing"])
		self.assertTrue(limit.editing)
		self.assertEqual(options["focus"], options["rows"].index(row))


class ArgsMouseCommitTests(unittest.TestCase):
	"""#147: the args pane's live draft commits on a click outside it too."""

	def test_a_valid_args_draft_commits_and_the_click_moves_focus(self):
		cap = _cap()
		field = tui.TextField(0, 0, "", width=20, cap=cap)
		check = tui.CheckField(0, 0, "verbose", False, cap=cap)
		row = {"name": "src", "field": field, "check": None}
		flag = {"name": "verbose", "field": None, "check": check}
		panel = {"rows": [row, flag], "editing": True, "focus": 0}
		state = {"items": [_item()], "focus": 0, "mode": "args",
				 "pane": "right", "right_width": 60, "args": panel,
				 "left_width": 0}
		field.begin()
		field.value, field.cursor = "notes.txt", len("notes.txt")
		field.x, field.y = 10, 5
		check.x, check.y = 30, 2
		state["right_widgets"] = [(field, {"control": row}),
								  (check, {"control": flag})]

		views_tui._mouse(state, ("press", 31, 2, ()))
		self.assertFalse(panel["editing"])
		self.assertFalse(field.editing)
		self.assertEqual(field.value, "notes.txt")
		self.assertEqual(panel["focus"], 1)
		self.assertEqual(state["pane"], "right")


class OptionsButtonLeftTests(_OptionsCase):
	"""#149: LEFT walks back through the button row before leaving."""

	def test_left_from_the_right_button_selects_the_left_button(self):
		state, options, _body = self.options_state()
		actions = options["rows"][-1]
		self.assertEqual(actions["kind"], "buttons")
		options["focus"] = options["rows"].index(actions)
		actions["selected"] = 0
		tui_options._options_key(state, "right")
		self.assertEqual(actions["selected"], 1)

		tui_options._options_key(state, "left")
		self.assertEqual(actions["selected"], 0)
		self.assertEqual(state["pane"], "right",
						 "LEFT from the right button must not leave the pane")

		tui_options._options_key(state, "left")
		self.assertEqual(state["pane"], "left",
						 "LEFT from the leading button still leaves the pane")


if __name__ == "__main__":
	unittest.main()
