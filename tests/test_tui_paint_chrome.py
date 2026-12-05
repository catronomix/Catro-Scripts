# Launcher chrome regressions: title, focus band, footer and themed blit
"""
			LAUNCHER CHROME
			===============
Pins the four chrome fixes for the polish batch (#125-#128) as behaviour, not
bytes:

	- #125: the masthead carries the current working directory and the
		script/action counter line is gone.
	- #126: the focused box title swaps its frame roles (fg<->bg) against the
		unfocused title, through the palette keys only.
	- #127: the footer fits the launcher's minimum width; the full key map is
		the module docstring's contract.
	- #128: a cell keeps the whole SGR run it sits in (fg *and* bg), and the
		launcher/help sources carry no hardcoded colour.

The blit assertions compare against `tui.prefix()` for the same palette roles,
never against a hex or a copied escape; the frame assertions replay the emitted
frame through `support.replay`, so they read the effective terminal state.
"""

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import module_isolation  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

import tui  # noqa: E402
from program import tui_paint  # noqa: E402
from tui.canvas import Canvas  # noqa: E402
from support import cell_style, replay  # noqa: E402

TRUE = tui.Capabilities(level="true", unicode=True, width=100,
						isatty=True, plain=False, reason="test")

# Modules that paint a launcher page surface. Every colour there must arrive
# through the palette, so a six-digit hex in the source is a defect (#128).
COLOUR_SOURCES = (
	"program/views_help.py",
	"program/tui_paint.py",
	"program/tui_browse.py",
	"program/tui_args.py",
	"program/tui_options.py",
	"tui/chrome.py",
	"tui/chrome_panels.py",
	"tui/chrome_controls.py",
)
HEX = re.compile(r"#[0-9a-fA-F]{6}\b")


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
		return "".join(self.text)


def _state():
	item = {"kind": "script", "id": "demo", "label": "demo",
			"description": "A demo script.", "path": "", "doc": "demo",
			"usage": [], "args": [], "terminal": "inline"}
	return {"items": [item,
					  {"kind": "exit", "id": "exit", "label": "Exit",
					   "description": "", "path": "", "doc": "",
					   "usage": [], "args": []}],
			"focus": 0, "mode": "browse", "pane": "left"}


class TitleTest(unittest.TestCase):
	"""#125: the title band shows the CWD, the undertitle is gone."""

	def test_title_carries_the_cwd_and_no_counter_line(self):
		screen = FakeScreen()
		state = _state()
		with mock.patch.object(tui_paint.os, "getcwd",
							   return_value="C:/work/demo-cwd"):
			tui_paint.draw(screen, state, TRUE)
		text = screen.frame()
		self.assertIn("C:/work/demo-cwd", text)
		self.assertNotIn("scripts,", text)
		self.assertNotIn("focus:", text)


class FocusedTitleTest(unittest.TestCase):
	"""#126: the focused title swaps the frame roles against the idle title."""

	def _prefix(self, fg, bg):
		return tui.prefix(fg=fg, bg=bg, bold=True, cap=TRUE, theme="soft")

	def test_idle_title_is_frame_fg_on_frame_bg(self):
		out = tui.panel("Info", ["body"], width=16, cap=TRUE, theme="soft",
						active=False)
		self.assertIn(self._prefix("border-fg", "border-bg"), out)

	def test_focused_title_swaps_frame_fg_and_bg(self):
		out = tui.panel("Info", ["body"], width=16, cap=TRUE, theme="soft",
						active=True)
		self.assertIn(self._prefix("border-bg-active", "border-fg-active"), out)

	def test_the_swap_survives_the_16_colour_level(self):
		cap = tui.Capabilities(level="16", unicode=True, width=100,
							   isatty=True, plain=False, reason="test")
		idle = tui.panel("Info", ["body"], width=16, cap=cap, theme="soft",
						 active=False)
		focused = tui.panel("Info", ["body"], width=16, cap=cap, theme="soft",
							active=True)
		self.assertIn("\x1b[", idle)
		self.assertNotEqual(idle.splitlines()[0], focused.splitlines()[0])


class FooterTest(unittest.TestCase):
	"""#127/#134: the condensed line comes from the one bottom-line seam."""

	def test_footer_fits_the_minimum_width(self):
		self.assertLessEqual(len(tui.bottomline.help_text("left")),
							 tui_paint.MIN_WIDTH)

	def test_full_key_map_lives_in_the_seam_docstring(self):
		doc = tui.bottomline.__doc__ or ""
		for token in ("PgUp/PgDn", "ENTER/SPACE", "TAB"):
			self.assertIn(token, doc)


class FrameMemoTest(unittest.TestCase):
	"""#150/#152: one paint resolves the theme selection once, not per style."""

	def test_a_frame_resolves_the_selection_once_not_per_styled_run(self):
		"""A frame reads the theme files per distinct read, never per cell.

		Without a frame memo every `style`/`prefix` call re-read the selection,
		so one launcher frame stat-ed `theme.ini` and `config.ini` about a
		hundred times (#150). The three reads that remain are the frame's
		selection, its properties and its look - they do not grow with the
		number of styled runs.
		"""
		from tui import theme_engine
		with mock.patch.object(theme_engine, "selection",
							   wraps=theme_engine.selection) as selection:
			tui_paint.draw(FakeScreen(), _state(), TRUE)
		self.assertLessEqual(selection.call_count, 3)


class CursorParkTest(unittest.TestCase):
	"""#139: a frame must never leave the hardware cursor in the corner.
	A full frame's last cell is the terminal's bottom-right wrap cell, so the
	cursor lands exactly there between frames. A host that reveals the hidden
	cursor then blinks a stray one in the corner; every frame hides it again and
	parks it at home, which this replays through the shipped VT parser.
	"""

	def test_a_frame_hides_and_homes_the_hardware_cursor(self):
		from tui.vtscreen import VTScreen
		screen = FakeScreen()
		tui_paint.draw(screen, _state(), TRUE)
		vt = VTScreen(100, 30)
		vt.feed(screen.frame())
		self.assertIsNone(vt.cursor)


class BlitTest(unittest.TestCase):
	"""#128: a cell carries the whole SGR run, not just its last code."""

	def test_launcher_cells_never_fall_back_to_terminal_defaults(self):
		screen = FakeScreen()
		tui_paint.draw(screen, _state(), TRUE)
		for (x, y), (char, state) in replay(screen.frame()).items():
			if char == " ":
				continue
			self.assertIsNotNone(
				state[0], "cell {},{} has no fg: {!r}".format(x, y, char))
			self.assertIsNotNone(
				state[1], "cell {},{} has no bg: {!r}".format(x, y, char))

	def test_the_effective_style_matches_the_palette_roles(self):
		canvas = Canvas(4, 1, stream=FakeScreen(4, 1))
		styled = tui.style("T", fg="header-fg", bg="header-bg", cap=TRUE,
						   theme="soft")
		tui_paint._blit(canvas, 0, 0, styled)
		self.assertEqual(cell_style(canvas._colors[0][0]),
						 cell_style(tui.prefix(fg="header-fg", bg="header-bg",
											   cap=TRUE, theme="soft")))

	def test_no_launcher_colour_source_hardcodes_a_hex(self):
		offenders = []
		for name in COLOUR_SOURCES:
			source = (REPO / name).read_text(encoding="utf-8")
			offenders.extend("{}:{}".format(name, match.group(0))
							 for match in HEX.finditer(source))
		self.assertEqual(offenders, [], "hardcoded colours: "
						 + ", ".join(offenders))


if __name__ == "__main__":
	unittest.main()
