# Widget tests: buttons, fields, list, scrollbar
"""
			INTERACTIVE WIDGETS
			====================
Smoke coverage for `tui/widgets.py`: the shared rectangle/hit-test seam, each
widget's keys and click mapping, the disabled button rule, the
clip proxy behind `Panel` and the small-terminal fallback. Drawing is checked
against the same `chrome` seams the widgets wrap, so a restyle cannot silently
change a hit box. Pinned capabilities keep the checkout's `config.ini` out of
the assertions.

The helpers (`Widget`, `Panel`, `Clip`, `cells`, `focus_prefix`, the
small-terminal pair) moved to `tui/widgetkit.py`, so this module also pins the
re-export and the self-contained focus ground.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from support import module_isolation, repaint_errors  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

from tui import caps, chrome, mouse_clicks, palette, screen, widgets  # noqa: E402

CAP = caps.Capabilities(level="16", unicode=True, width=120, isatty=True,
						plain=False, reason="test")


class FakeStream:
	"""A stream that is a tty only when a test says so, and records bytes."""

	def __init__(self, tty=False):
		self._tty = tty
		self.data = []

	def isatty(self):
		return self._tty

	def write(self, text):
		self.data.append(text)
		return len(text)

	def flush(self):
		return None

	def clear(self):
		self.data.clear()

	def getvalue(self):
		return "".join(self.data)


def new_canvas(width=60, height=12):
	return screen.Canvas(width, height, stream=FakeStream())


def rows(canvas, x, y, width, height):
	return canvas.region(x, y, width, height)


def _drawn(widget, focused=False):
	"""`(char, colour)` per cell the widget paints, keyed by its coordinate."""
	painted = {}

	class Recorder:
		def draw_char(self, x, y, char, color=None):
			painted[(x, y)] = (char, color)

		def draw_text(self, x, y, text, color=None):
			for offset, char in enumerate(str(text)):
				self.draw_char(x + offset, y, char, color)

	widget.draw(Recorder(), focused=focused)
	return painted


class SeamTests(unittest.TestCase):
	def test_hit_test_is_the_rectangle(self):
		widget = widgets.Widget(2, 3, 5, 2, cap=CAP)
		self.assertTrue(widget.hit_test(2, 3))
		self.assertTrue(widget.hit_test(6, 4))
		self.assertFalse(widget.hit_test(7, 4))
		self.assertFalse(widget.hit_test(6, 5))
		self.assertFalse(widget.hit_test(1, 3))

	def test_cells_splits_lead_colour_from_text(self):
		colour, text = widgets.cells(palette.style("Save", fg="warn", cap=CAP))
		self.assertTrue(colour.startswith("\x1b["))
		self.assertEqual(text, "Save")
		self.assertEqual(widgets.cells("plain"), (None, "plain"))

	def test_focus_prefix_follows_visibility(self):
		self.assertIsNone(widgets.focus_prefix(False, CAP))
		self.assertIsNotNone(widgets.focus_prefix(True, CAP))
		self.assertIsNone(widgets.focus_prefix(
			True, caps.Capabilities(level="none", unicode=False, width=80,
									isatty=True, plain=False, reason="test")))


class ModuleSplitTests(unittest.TestCase):
	"""`tui/widgetkit.py` owns the helpers; `tui/widgets.py` re-exports them."""

	def test_helpers_are_the_widgetkit_objects(self):
		from tui import widgetkit  # noqa: E402  (the split is the assertion)
		for name in ("Widget", "Panel", "Clip", "cells", "small_terminal",
					 "resize_notice", "MIN_WIDTH", "MIN_HEIGHT",
					 "SMALL_TERMINAL"):
			with self.subTest(name=name):
				self.assertIs(getattr(widgets, name), getattr(widgetkit, name))

	def test_focus_prefix_moved_but_is_still_reexported(self):
		from tui import widget_focus  # noqa: E402  (the split is the assertion)
		self.assertIs(widgets.focus_prefix, widget_focus.focus_prefix)

	def test_widgets_keep_the_public_import_surface(self):
		from tui.widgets import (Clip, Panel, Widget, cells,  # noqa: F401
								 focus_prefix, resize_notice, small_terminal)
		self.assertTrue(callable(cells))
		self.assertTrue(callable(focus_prefix))
		self.assertTrue(issubclass(Panel, Widget))
		self.assertIsNotNone(Clip)

	def test_no_duplicated_ansi_table(self):
		from tui import widgetkit
		self.assertFalse(hasattr(widgetkit, "_SGR"))
		self.assertFalse(hasattr(widgets, "_SGR"))
		self.assertEqual(widgetkit.cells("\x1b[31mred\x1b[0m"), ("\x1b[31m", "red"))


class FocusGroundTests(unittest.TestCase):
	"""A focused cell must carry its own ground, never inherit one."""

	class Recorder:
		def __init__(self):
			self.cells = {}

		def draw_char(self, x, y, char, color=None):
			self.cells[(int(x), int(y))] = (char, color)

		def draw_text(self, x, y, text, color=None):
			for offset, char in enumerate(str(text)):
				self.draw_char(x + offset, y, char, color)

	def true_cap(self):
		return caps.Capabilities(level="true", unicode=True, width=120,
								 isatty=True, plain=False, reason="test")

	def test_two_focused_rows_cannot_bleed(self):
		cap = self.true_cap()
		recorder = self.Recorder()
		widgets.CheckField(0, 0, "one", cap=cap).draw(recorder, focused=True)
		widgets.CheckField(0, 1, "two", cap=cap).draw(recorder, focused=True)
		grounds = []
		for row in (0, 1):
			colours = {colour for (x, y), (char, colour)
					   in recorder.cells.items() if y == row}
			self.assertEqual(len(colours), 1)
			ground = colours.pop()
			self.assertRegex(ground, "\x1b\\[38;2;")
			self.assertRegex(ground, "\x1b\\[48;2;")
			grounds.append(ground)
		self.assertEqual(grounds[0], grounds[1])

	def test_focus_prefix_is_self_contained(self):
		cap = self.true_cap()
		prefix = widgets.focus_prefix(True, cap)
		self.assertIn("\x1b[38;2;", prefix)
		self.assertIn("\x1b[48;2;", prefix)
		self.assertEqual(widgets.focus_prefix(True, cap, fg="warn"),
						 widgets.focus_prefix(True, cap, fg="warn"))

	def test_the_focus_prefix_defaults_to_the_active_inside_ground(self):
		cap = self.true_cap()
		self.assertEqual(
			widgets.focus_prefix(True, cap),
			palette.prefix(fg="fg", bg="bg-inside-active", reverse=True,
						   cap=cap))

	def test_an_unfocused_widget_row_has_the_inside_ground(self):
		cap = self.true_cap()
		widget = widgets.Widget(0, 0, 1, cap=cap)
		self.assertEqual(widget.styled(False),
						 palette.prefix(fg="fg", bg="bg-inside", cap=cap))

	def test_a_focused_widget_row_has_the_active_inside_ground(self):
		cap = self.true_cap()
		widget = widgets.Widget(0, 0, 1, cap=cap)
		self.assertEqual(
			widget.styled(True),
			palette.prefix(fg="fg", bg="bg-inside-active", reverse=True,
						   cap=cap))

	def test_the_styled_row_keeps_the_fg_override(self):
		cap = self.true_cap()
		widget = widgets.Widget(0, 0, 1, cap=cap)
		self.assertEqual(widget.styled(False, fg="warn"),
						 palette.prefix(fg="warn", bg="bg-inside", cap=cap))


class ButtonTests(unittest.TestCase):
	def test_width_matches_the_chrome_render(self):
		button = widgets.Button(0, 0, "Save", cap=CAP)
		visible = widgets.cells(chrome.button("Save", cap=CAP))[1]
		self.assertEqual(button.width, len(visible))

	def test_enter_space_and_click_activate(self):
		fired = []
		button = widgets.Button(0, 0, "Save", on_activate=fired.append, cap=CAP)
		self.assertTrue(button.key("enter"))
		self.assertTrue(button.key("space"))
		self.assertTrue(button.click(0, 0))
		self.assertTrue(button.activated)
		self.assertEqual(fired, [button, button, button])
		self.assertFalse(button.key("q"))

	def test_disabled_button_never_activates(self):
		fired = []
		button = widgets.Button(0, 0, "Save", disabled=True,
								on_activate=fired.append, cap=CAP)
		self.assertFalse(button.key("enter"))
		self.assertFalse(button.click(0, 0))
		self.assertFalse(button.activated)
		self.assertEqual(fired, [])

	def test_disabled_draw_is_the_muted_chrome_cell(self):
		canvas = new_canvas()
		button = widgets.Button(1, 1, "Save", disabled=True, cap=CAP)
		button.draw(canvas)
		expected = widgets.cells(chrome.button("Save", disabled=True, cap=CAP))
		self.assertEqual(rows(canvas, 1, 1, button.width, 1), [expected[1]])


class TextFieldTests(unittest.TestCase):
	def test_typing_backspace_and_delete(self):
		field = widgets.TextField(0, 0, cap=CAP)
		field.key("enter")
		for token in ("a", "b", "c"):
			field.key(token)
		self.assertEqual(field.value, "abc")
		field.key("left")
		field.key("backspace")
		self.assertEqual((field.value, field.cursor), ("ac", 1))
		field.key("delete")
		self.assertEqual((field.value, field.cursor), ("a", 1))

	def test_home_end_and_space(self):
		field = widgets.TextField(0, 0, "ab", cap=CAP)
		field.begin()
		field.key("home")
		field.key("space")
		self.assertEqual(field.value, " ab")
		field.key("end")
		self.assertEqual(field.cursor, 3)
		field.key("right")
		self.assertEqual(field.cursor, 3)

	def test_enter_commits_and_esc_restores(self):
		field = widgets.TextField(0, 0, "keep", cap=CAP)
		field.key("enter")
		field.key("x")
		self.assertTrue(field.commit())
		self.assertEqual((field.value, field.editing), ("keepx", False))
		field.key("enter")
		field.key("y")
		field.key("esc")
		self.assertEqual((field.value, field.editing), ("keepx", False))

	def test_validator_rejects_then_accepts(self):
		field = widgets.TextField(0, 0, "ab", cap=CAP,
								  validator=lambda value: len(value) > 2)
		field.begin()
		field.key("enter")
		self.assertTrue(field.editing)
		self.assertEqual(field.error, "invalid")
		field.key("c")
		field.key("enter")
		self.assertFalse(field.editing)
		self.assertIsNone(field.error)

	def test_validator_message_is_shown(self):
		field = widgets.TextField(0, 0, "x", cap=CAP,
								  validator=lambda value: "too short")
		field.begin()
		field.key("enter")
		self.assertEqual(field.error, "too short")

	def test_click_edits_at_the_pointer(self):
		field = widgets.TextField(3, 2, "abcdef", width=10, cap=CAP)
		self.assertTrue(field.click(5, 2))
		self.assertTrue(field.editing)
		self.assertEqual(field.cursor, 1)
		self.assertFalse(field.click(3, 4))

	def test_draw_stays_inside_its_width(self):
		canvas = new_canvas()
		field = widgets.TextField(0, 0, "0123456789abcdef", width=6, cap=CAP)
		field.draw(canvas)
		self.assertEqual(rows(canvas, 0, 0, 6, 1), ["[0123]"])
		self.assertEqual(canvas.region(6, 0, 4, 1), ["    "])

	def test_the_brackets_edge_the_field_over_a_contrasting_ground(self):
		"""#122: the brackets mark the whole field, the interior looks inputtable."""
		cap = caps.Capabilities(level="true", unicode=True, width=120,
								isatty=True, plain=False, reason="test")
		field = widgets.TextField(0, 0, "abc", width=8, cap=cap)
		drawn = _drawn(field)
		edge = palette.prefix(fg="fg", bg="bg-inside", cap=cap)
		ground = palette.prefix(fg="fg", bg="bg-inside-active", cap=cap)
		self.assertEqual([drawn[(x, 0)] for x in (0, 7)],
						 [("[", edge), ("]", edge)])
		self.assertEqual({drawn[(x, 0)] for x in range(1, 7)},
						 {("a", ground), ("b", ground), ("c", ground),
						  (" ", ground)})
		self.assertNotEqual(edge, ground)

	def test_the_hint_is_greyed_inside_the_input_ground(self):
		cap = caps.Capabilities(level="true", unicode=True, width=120,
								isatty=True, plain=False, reason="test")
		field = widgets.TextField(0, 0, "", width=10, hint="dirs", cap=cap)
		drawn = _drawn(field)
		self.assertEqual((drawn[(0, 0)][0], drawn[(9, 0)][0]), ("[", "]"))
		hint = palette.prefix(fg="fg-muted", bg="bg-inside-active", cap=cap)
		self.assertEqual({drawn[(x, 0)][1] for x in range(1, 9)}, {hint})

	def test_the_input_look_holds_at_every_colour_level(self):
		"""#122: brackets survive truncation and degrade with the palette."""
		for level in ("true", "256", "16", "none"):
			cap = caps.Capabilities(level=level, unicode=True, width=120,
									isatty=True, plain=False, reason="test")
			# The hint is wider than the field: the brackets still bound it.
			field = widgets.TextField(0, 0, "", width=8,
									  hint="a very long hint", cap=cap)
			drawn = _drawn(field)
			self.assertEqual((drawn[(0, 0)][0], drawn[(7, 0)][0]), ("[", "]"))
			if level != "none":
				self.assertEqual(drawn[(0, 0)][1],
								 palette.prefix(fg="fg", bg="bg-inside", cap=cap))
				self.assertNotEqual(
					drawn[(0, 0)][1],
					palette.prefix(fg="fg-muted", bg="bg-inside-active", cap=cap))

	def test_the_caret_sits_on_the_typing_cell(self):
		"""#131: the blink cursor is the caret, not the field's right edge."""
		cap = caps.Capabilities(level="true", unicode=True, width=120,
								isatty=True, plain=False, reason="test")

		def caret(field):
			field.cap = cap
			field.cursor_lit = lambda now=None: True
			drawn = _drawn(field, focused=True)
			ground = palette.prefix(fg="fg", bg="bg-inside-active", cap=cap)
			lit = [x for (x, y), (char, colour) in drawn.items()
				   if field.x < x < field.x + field.width - 1
				   and colour != ground]
			self.assertEqual(len(lit), 1)
			return lit[0] - field.x - 1

		# empty field: the caret opens on the first interior cell
		empty = widgets.TextField(3, 2, "", width=8, cap=cap)
		empty.begin()
		self.assertEqual(caret(empty), 0)
		# mid-text and end-of-text (a blank cell past the last character)
		mid = widgets.TextField(0, 0, "abcdef", width=8, cap=cap)
		mid.begin()
		mid.cursor = 2
		self.assertEqual(caret(mid), 2)
		end = widgets.TextField(0, 0, "abc", width=8, cap=cap)
		end.begin()
		self.assertEqual(caret(end), 3)
		# horizontally scrolled: the visible window follows the caret only at
		# the field edges, so a long value carves out the tail once
		scrolled = widgets.TextField(0, 0, "abcdefgh", width=6, cap=cap)
		scrolled.begin()
		self.assertEqual(caret(scrolled), 3)
		offscreen = _drawn(scrolled, focused=True)
		self.assertEqual([offscreen[(x, 0)][0] for x in (1, 2, 3, 4)],
						 list("fgh "))
		# moving left inside the window keeps it put...
		scrolled.cursor = 6
		self.assertEqual(caret(scrolled), 1)
		self.assertEqual([_drawn(scrolled, focused=True)[(x, 0)][0]
						  for x in (1, 2, 3, 4)], list("fgh "))
		# ...and only leaving the window scrolls it
		scrolled.cursor = 2
		self.assertEqual(caret(scrolled), 0)
		self.assertEqual([_drawn(scrolled, focused=True)[(x, 0)][0]
						  for x in (1, 2, 3, 4)], list("cdef"))
		# narrow field: the caret stays inside the interior
		narrow = widgets.TextField(0, 0, "abcdef", width=3, cap=cap)
		narrow.begin()
		narrow.cursor = 4
		self.assertEqual(caret(narrow), 0)
		# a click maps through the same window
		clicked = widgets.TextField(0, 0, "abcdefgh", width=6, cap=cap)
		clicked.begin()
		clicked.cursor = 8
		self.assertTrue(clicked.click(1, 0))
		self.assertEqual(clicked.cursor, 5)

	def test_a_focused_editing_field_blinks_its_cursor(self):
		"""#122: the cursor is only emphasised on the lit half of the blink."""
		field = widgets.TextField(0, 0, "ab", width=6, cap=CAP)
		field.begin()
		half = widgets.TextField.BLINK_PERIOD / 2
		self.assertTrue(field.cursor_lit(0.0))
		self.assertFalse(field.cursor_lit(half))
		self.assertTrue(field.cursor_lit(half * 2))
		cap = caps.Capabilities(level="true", unicode=True, width=120,
								isatty=True, plain=False, reason="test")
		lit = widgets.TextField(0, 0, "ab", width=6, cap=cap)
		lit.begin()
		lit.cursor_lit = lambda now=None: False
		self.assertEqual(_drawn(lit, focused=True)[(3, 0)][1],
						 palette.prefix(fg="fg", bg="bg-inside-active", cap=cap))
		lit.cursor_lit = lambda now=None: True
		self.assertNotEqual(_drawn(lit, focused=True)[(3, 0)][1],
							palette.prefix(fg="fg", bg="bg-inside-active", cap=cap))


class SelectFieldTests(unittest.TestCase):
	def test_cycling_wraps_both_ways(self):
		field = widgets.SelectField(0, 0, ["soft", "light", "dark"], cap=CAP)
		self.assertEqual(field.selected(), "soft")
		self.assertEqual(field.key("right") and field.selected(), "light")
		self.assertEqual(field.key("enter") and field.selected(), "dark")
		self.assertEqual(field.key("right") and field.selected(), "soft")
		self.assertEqual(field.key("left") and field.selected(), "dark")
		self.assertFalse(field.key("q"))

	def test_click_cycles(self):
		field = widgets.SelectField(0, 0, ["a", "b"], cap=CAP)
		self.assertTrue(field.click(0, 0))
		self.assertEqual(field.selected(), "b")
		self.assertFalse(field.click(0, 2))


class CheckFieldTests(unittest.TestCase):
	def test_toggle_by_key_and_click(self):
		field = widgets.CheckField(0, 0, "zebra", cap=CAP)
		self.assertTrue(field.key("space"))
		self.assertTrue(field.value)
		self.assertTrue(field.click(0, 0))
		self.assertFalse(field.value)
		self.assertFalse(field.key("q"))

	def test_draw_marks_the_value(self):
		canvas = new_canvas()
		widgets.CheckField(0, 0, "zebra", True, cap=CAP).draw(canvas)
		self.assertEqual(rows(canvas, 0, 0, 8, 1), ["[x] zebr"])
		self.assertEqual(canvas.region(8, 0, 2, 1)[0].strip(), "a")


class ListBoxTests(unittest.TestCase):
	def rows(self, count=20, height=4):
		return widgets.ListBox(0, 0, [str(index) for index in range(count)],
							   width=4, height=height, cap=CAP)

	def test_arrows_and_paging_move_the_window(self):
		box = self.rows()
		box.key("pagedown")
		self.assertEqual((box.selected, box.offset), (4, 1))
		box.key("down")
		self.assertEqual((box.selected, box.offset), (5, 2))
		box.key("up")
		self.assertEqual((box.selected, box.offset), (4, 2))
		box.key("pageup")
		self.assertEqual((box.selected, box.offset), (0, 0))

	def test_home_end_clamp_at_the_edges(self):
		box = self.rows()
		box.key("end")
		self.assertEqual((box.selected, box.offset), (19, 16))
		box.key("down")
		self.assertEqual(box.selected, 19)
		box.key("home")
		self.assertEqual((box.selected, box.offset), (0, 0))
		self.assertFalse(box.key("q"))

	def test_click_selects_the_row_under_the_pointer(self):
		box = self.rows()
		self.assertTrue(box.click(0, 2))
		self.assertEqual(box.selected, 2)
		box.key("end")
		self.assertTrue(box.click(0, 0))
		self.assertEqual((box.selected, box.offset), (16, 16))
		self.assertFalse(box.click(0, 9))

	def test_empty_list_is_harmless(self):
		box = widgets.ListBox(0, 0, [], height=3, cap=CAP)
		self.assertEqual(box.move(2), 0)
		self.assertEqual((box.selected, box.offset), (0, 0))
		self.assertEqual(box.visible(), [])


class DoubleClickTests(unittest.TestCase):
	"""Double-click is default widget behaviour: a plain host needs no editor."""

	def test_the_default_double_click_is_a_second_click(self):
		field = widgets.TextField(2, 3, "abc", width=6, cap=CAP)
		self.assertTrue(field.double_click(4, 3))
		self.assertTrue(field.editing)
		self.assertEqual(field.cursor, 1)
		self.assertFalse(field.double_click(0, 9))

	def test_a_double_clicked_button_activates_again(self):
		fired = []
		button = widgets.Button(0, 0, "Save", on_activate=fired.append, cap=CAP)
		self.assertTrue(button.double_click(0, 0))
		self.assertTrue(button.activated)
		self.assertEqual(fired, [button])

	def test_a_disabled_button_ignores_a_double_click(self):
		button = widgets.Button(0, 0, "Save", disabled=True, cap=CAP)
		self.assertFalse(button.double_click(0, 0))
		self.assertFalse(button.activated)

	def test_a_double_clicked_list_row_selects_and_fires_the_host_hook(self):
		fired = []
		box = widgets.ListBox(0, 0, ["a", "b", "c"], width=4, height=3,
							  on_activate=fired.append, cap=CAP)
		self.assertTrue(box.double_click(0, 2))
		self.assertEqual(box.selected, 2)
		self.assertEqual(fired, [box])

	def test_a_plain_host_turns_two_presses_into_one_double(self):
		clock = [50.0]
		tracker = mouse_clicks.ClickTracker(now=lambda: clock[0])
		fired = []
		box = widgets.ListBox(0, 0, ["a", "b"], width=4, height=2,
							  on_activate=fired.append, cap=CAP)
		for _ in range(2):
			clock[0] += 0.1
			if tracker.push("press", 0, 1) == "double":
				box.double_click(0, 1)
			else:
				box.click(0, 1)
		self.assertEqual(box.selected, 1)
		self.assertEqual(fired, [box])


class ScrollBarTests(unittest.TestCase):
	def test_content_that_fits_is_all_thumb(self):
		bar = widgets.ScrollBar(0, 0, 6, total=6, cap=CAP)
		self.assertEqual(bar.geometry(), (0, 6))
		self.assertEqual(bar.offset_for(3), 0)

	def test_geometry_follows_the_offset(self):
		bar = widgets.ScrollBar(0, 0, 10, total=50, offset=0, cap=CAP)
		start, length = bar.geometry()
		self.assertEqual(length, 2)
		self.assertEqual(start, 0)
		bar.offset = 20
		self.assertGreater(bar.geometry()[0], 0)
		self.assertEqual(bar.offset_for(bar.geometry()[0]), 20)

	def test_press_grabs_the_thumb_and_drag_moves_it(self):
		bar = widgets.ScrollBar(0, 0, 10, total=50, offset=0, cap=CAP)
		self.assertEqual(bar.press(0, 0), "thumb")
		self.assertEqual(bar.drag(0, 5), 25)
		bar.release()
		self.assertEqual(bar.press(0, 9), "jump")
		self.assertGreater(bar.offset, 0)
		self.assertIsNone(bar.press(4, 0))

	def test_wheel_clamps_to_the_span(self):
		bar = widgets.ScrollBar(0, 0, 5, total=10, cap=CAP)
		self.assertEqual(bar.wheel(-3), 0)
		self.assertEqual(bar.wheel(2), 2)
		self.assertEqual(bar.wheel(20), 5)

	def test_draw_uses_the_chrome_column(self):
		canvas = new_canvas()
		bar = widgets.ScrollBar(2, 1, 4, total=4, cap=CAP)
		bar.draw(canvas)
		expected = [widgets.cells(cell)[1]
					for cell in chrome.scrollbar(4, offset=0, total=4, cap=CAP)]
		self.assertEqual(rows(canvas, 2, 1, 1, 4), expected)


class PanelTests(unittest.TestCase):
	def test_children_are_clipped_to_the_panel(self):
		canvas = new_canvas()
		panel = widgets.Panel(1, 1, 4, 2, cap=CAP)
		panel.children.append(widgets.Button(0, 0, "outside", cap=CAP))
		panel.draw(canvas)
		self.assertEqual(canvas.region(0, 0, 60, 12),
						 [" " * 60] * 12)

	def test_visible_child_is_focused_first(self):
		canvas = new_canvas()
		panel = widgets.Panel(0, 0, 20, 2, cap=CAP)
		button = widgets.Button(0, 0, "ok", cap=CAP)
		panel.children.append(button)
		panel.draw(canvas, focused=True)
		self.assertIn("ok", rows(canvas, 0, 0, button.width, 1)[0])


class SelectionRepaintTests(unittest.TestCase):
	"""A widget repaint may not leave the previously selected row dressed."""

	def test_an_up_move_repaints_the_vacated_row_as_unselected(self):
		canvas = new_canvas()
		box = widgets.ListBox(0, 0, ["alpha", "beta", "gamma"], width=8,
							  height=3, selected=2, cap=CAP)
		box.draw(canvas, focused=True)
		canvas.render()
		canvas.stream.clear()
		box.key("up")
		box.draw(canvas, focused=True)
		canvas.render(full=False)
		frame = canvas.stream.getvalue()
		self.assertEqual(repaint_errors(canvas, frame), [])
		vacated = frame.split("\033[3;1H")[1]
		self.assertNotIn("\033[7m", vacated)
		self.assertTrue(vacated.startswith(
			screen.SGR_RESET + palette.prefix(fg="fg", bg="bg-inside",
											 cap=CAP)), vacated)

	def test_a_button_drops_the_focus_style_when_the_focus_moves_away(self):
		canvas = new_canvas()
		button = widgets.Button(0, 0, "Save", cap=CAP)
		button.draw(canvas, focused=True)
		canvas.render()
		canvas.stream.clear()
		button.draw(canvas, focused=False)
		canvas.render(full=False)
		frame = canvas.stream.getvalue()
		self.assertEqual(repaint_errors(canvas, frame), [])
		self.assertNotIn("\033[7m", frame)
		self.assertIn("\033[0m", frame)


class SmallTerminalTests(unittest.TestCase):
	def test_notice_below_the_minimum(self):
		notice = widgets.resize_notice(widgets.MIN_WIDTH - 1, 10, cap=CAP)
		self.assertIn(widgets.SMALL_TERMINAL, widgets.cells(notice)[1])
		self.assertTrue(widgets.small_terminal(89, 24))
		self.assertTrue(widgets.small_terminal(None, 24))

	def test_no_notice_at_the_minimum(self):
		self.assertIsNone(widgets.resize_notice(widgets.MIN_WIDTH,
												widgets.MIN_HEIGHT, cap=CAP))
		self.assertFalse(widgets.small_terminal(120, 40))


if __name__ == "__main__":
	unittest.main()
