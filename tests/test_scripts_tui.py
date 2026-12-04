# Regression tests for the migrated script rendering
"""
			SCRIPT MIGRATION SEAMS
			======================
Pins what the Phase A migration deliberately kept as data rather than as private
ANSI strings:

	- help.INDENT_STYLES: the indentation palette is a list of palette roles
		(fg, fg-accent, fg-success, fg-warn, fg-error), so the help page follows
		the active theme at every colour level instead of pinning hexes.
	- count.RAINBOW: same idea for the old 91/33/93/92/96/94/95 cycle.
	- action.list_actions(): fixed widths and its own `..` truncation survive,
		while a pipe gets the library's plain TAB-separated records.
	- list.py with NO_COLOR: colour off is not a pipe - a tty keeps the box and
		loses only the escapes.
	- No migrated script still carries a private escape sequence or its own
		`Colors` class: that is the gate this migration has to keep closed.
	- The launcher (`program/views_tui.py`): rows, key handling, the
		`[tui] history` data shape, ASCII-caps drawing and the actions reload
		after an edit (`LauncherViewTest`, `LauncherReloadTest`).
	- `ThemedOutputTest`: every in-scope script that prints output calls at
		least one shared page-chrome/table helper (`tui.header`, `tui.panel`,
		`tui.rule`, `tui.status`, `tui.field`, `tui.fill`, `tui.menu`, or the
		table/section/key-values helpers) instead of printing bare headings.
		The gate is strict: `PENDING_THEMING` is empty after the c1-c5 groups
		merged, and the only exemptions are `SCREEN_RENDERERS` (full-screen
		engines that paint their own frame) and `DELEGATES` (`theme.py`, whose
		page is `tui/__main__.py`) - both explicit tuples, each checked to
		really be what it claims.

Run with:
	python -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import ast
import os
import re
import shutil
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))

import tui  # noqa: E402  (import after sys.path setup)
from program import tui_stream  # noqa: E402  (the streaming pane under test)
from scripts.keygen import __main__ as keygen  # noqa: E402  (picker marker)
from support import clean_env, module_isolation, replay  # noqa: E402  (test helper, not production)

setUpModule, tearDownModule = module_isolation()


def cap16():
	return tui.Capabilities(level="16", unicode=True, width=None,
							isatty=True, plain=False, reason="test")


def is_tui_call(node, name):
	"""True for a `tui.<name>(...)` / `tui.chrome.<name>(...)` call node."""
	if not isinstance(node, ast.Call):
		return False
	func = node.func
	if not isinstance(func, ast.Attribute) or func.attr != name:
		return False
	owner = func.value
	if isinstance(owner, ast.Name):
		return owner.id == "tui"
	return (isinstance(owner, ast.Attribute) and owner.attr == "chrome"
			and isinstance(owner.value, ast.Name) and owner.value.id == "tui")


class FakeTty:
	"""A tty-able stdout: writes are captured, no file descriptor."""

	def __init__(self, tty=True, encoding="utf-8"):
		self._buffer = io.StringIO()
		self._tty = tty
		self.encoding = encoding

	def write(self, text):
		return self._buffer.write(text)

	def flush(self):
		pass

	def isatty(self):
		return self._tty

	def getvalue(self):
		return self._buffer.getvalue()


class NoPrivateAnsiTest(unittest.TestCase):
	"""The gate: migrated scripts only style through tui."""

	# Phase A scripts plus every Phase B script (seven crunch groups). Adding a
	# script here is the price of moving it onto tui/: the gate below is what
	# keeps a private escape sequence from creeping back in.
	MIGRATED = (
				"program/__main__.py", "program/views_list.py",
				"program/views_help.py", "program/views_tui.py",
				"program/tui_args.py", "program/tui_browse.py",
				"program/tui_options.py", "program/tui_stream.py",
				"program/tui_paint.py",
				"scripts/action/__main__.py", "scripts/count/__main__.py",
				"scripts/oc/__main__.py", "scripts/oc_volta/__main__.py",
				"scripts/sanitize/__main__.py",
				"scripts/screensaver/__main__.py",
				# B1 interactive
				"scripts/keygen/__main__.py", "scripts/fakeserver/__main__.py",
				# B2 jsonl
				"scripts/jsonl_monitor/__main__.py",
				# B3 curses
				"scripts/mdreader/__main__.py",
				# B4 video
				"scripts/videofade/__main__.py",
				"scripts/videoframes/__main__.py",
				"scripts/videojoin/__main__.py",
				"scripts/videoloop/__main__.py",
				"scripts/videomux/__main__.py",
				"scripts/videotweak/__main__.py",
				# B5 media
				"scripts/image_resizer/__main__.py",
				"scripts/audiosplit/__main__.py",
				"scripts/image_generator/__main__.py",
				"scripts/ts_setup/__main__.py", "scripts/webp/__main__.py",
				# B6 system/net
				"scripts/netconfig/__main__.py", "scripts/gitpush/__main__.py",
				"scripts/ts_export/__main__.py",
				"scripts/venvreplicator/__main__.py",
				# B7 file tools
				"scripts/renamer/__main__.py", "scripts/alias/__main__.py",
				"scripts/newfile/__main__.py", "scripts/getaudio/__main__.py",
				"scripts/exifcopy/__main__.py", "scripts/timecopy/__main__.py",
				"scripts/randomsorter/__main__.py",
				"scripts/shutdown/__main__.py",
				"scripts/installdeps/__main__.py",
				# B8 speech/reader
				"scripts/readerbox/__main__.py",
				# B9 service dashboard
				"scripts/services/__main__.py",
				# the theme command (delegates to tui.__main__)
				"scripts/theme/__main__.py")

	def test_migrated_scripts_have_no_private_ansi(self):
		for name in self.MIGRATED:
			source = (REPO / name).read_text(encoding="utf-8")
			self.assertNotIn("\\033", source,
							 "{} still hardcodes an escape sequence".format(name))
			self.assertNotIn("class Colors", source,
							 "{} still has a private Colors class".format(name))


class ThemedOutputTest(unittest.TestCase):
	"""Every in-scope script renders through the shared page chrome.

	The rule is one line: a script that prints output must call a shared
	chrome/table helper, so headings, rules, status lines and key/value blocks
	look like the rest of the collection instead of being hand-printed. A
	private escape sequence is `NoPrivateAnsiTest`; a bare `print("Title")` is
	what this one catches.

	Strict since the phase-C close-out: `PENDING_THEMING` is empty and the only
	exemptions left are `SCREEN_RENDERERS` (full-screen engines) and
	`DELEGATES` (an entrypoint whose page lives in `tui/__main__.py`).
	"""

	HELPERS = ("header", "panel", "rule", "status", "field", "fill",
			   "banner", "section", "print_table", "key_values",
			   "render_table", "menu")

	# `tui.<helper>` (or `tui.chrome.<helper>`) and the `from tui import ...`
	# spelling both count: the call, not the import style, is what matters.
	CALL = re.compile(r"\btui\.(?:chrome\.)?(?:{})\b".format("|".join(HELPERS)))
	IMPORT = re.compile(r"from\s+tui(?:\.chrome)?\s+import\s+[^\n]*\b(?:{})\b"
						.format("|".join(HELPERS)))

	# Closed at phase-C close-out: the c1-c5 groups are merged and every
	# in-scope script now calls a shared helper, so this is empty on purpose.
	# It stays as the one place a temporarily unthemed script may be named;
	# adding a name here is a visible diff and needs a reason.
	PENDING_THEMING = ()

	# Entrypoints that only delegate. `theme.py` imports and calls
	# `tui.__main__.main`, so its page is rendered in `tui/__main__.py` - a
	# package module, not a root script - and the file-level regex below cannot
	# see it. This is one explicit tuple rather than a silent skip: a test
	# checks each name really is that delegate, so the exemption cannot be
	# reused for a script that grows its own output.
	DELEGATES = ("scripts/theme/__main__.py",)

	# Entrypoints that only hand off to the program layer. `list.py` keeps the
	# documented `python list.py` verify command alive; `scripts/list` and
	# `scripts/help` are the dispatch targets for those two views.
	ENTRYPOINTS = ("list.py", "scripts/list/__main__.py",
				   "scripts/help/__main__.py")

	# Program plumbing, not a command page: no user-facing output of its own.
	PROGRAM_INTERNALS = ("program/__init__.py", "program/dispatch.py",
						 "program/tui_state.py", "program/__main__.py",
						 "program/stream.py", "program/stream_options.py",
						 "program/tui_stream.py")

	# Full-screen engines: they own the whole screen (curses, the alternate
	# screen or the plugin canvas) and paint their frame from the palette, so
	# the inline page helper is the wrong seam. mdreader is pinned instead by
	# tests/test_mdreader.py::test_chrome_pairs_are_palette_roles.
	SCREEN_RENDERERS = ("scripts/fakeserver/__main__.py",
						"scripts/jsonl_monitor/__main__.py",
						"scripts/mdreader/__main__.py",
						"scripts/readerbox/__main__.py",
						"scripts/screensaver/__main__.py")

	def uses_chrome(self, name):
		source = (REPO / name).read_text(encoding="utf-8")
		return bool(self.CALL.search(source) or self.IMPORT.search(source))

	def test_migrated_covers_every_script(self):
		# The gate is only honest if the list it walks is the whole set: a new
		# command that is missing from MIGRATED would escape both checks. The
		# layout is program/*.py plus scripts/<name>/__main__.py plus the thin
		# root entrypoints.
		found = {path.relative_to(REPO).as_posix()
				 for path in REPO.glob("program/*.py")}
		found |= {path.relative_to(REPO).as_posix()
				  for path in REPO.glob("scripts/*/__main__.py")}
		found |= {name for name in self.ENTRYPOINTS if (REPO / name).is_file()}
		found |= {name for name in self.PROGRAM_INTERNALS
				  if (REPO / name).is_file()}
		tracked = (set(NoPrivateAnsiTest.MIGRATED) | set(self.ENTRYPOINTS)
				   | set(self.PROGRAM_INTERNALS))
		self.assertEqual(found - tracked, set(),
						 "new scripts must be added to MIGRATED (and themed)")

	def test_skip_lists_stay_inside_migrated(self):
		migrated = set(NoPrivateAnsiTest.MIGRATED)
		self.assertEqual(set(self.PENDING_THEMING) - migrated, set(),
						 "PENDING_THEMING names a script MIGRATED does not walk")
		self.assertEqual(set(self.SCREEN_RENDERERS) - migrated, set(),
						 "SCREEN_RENDERERS names a script MIGRATED does not walk")
		self.assertEqual(set(self.DELEGATES) - migrated, set(),
						 "DELEGATES names a script MIGRATED does not walk")
		search = (set(self.PENDING_THEMING), set(self.SCREEN_RENDERERS),
				  set(self.DELEGATES))
		for index, first in enumerate(search):
			for second in search[index + 1:]:
				self.assertEqual(first & second, set(),
								 "a script is exempt twice")

	def test_entrypoints_only_hand_off_to_the_program_layer(self):
		for name in self.ENTRYPOINTS:
			source = (REPO / name).read_text(encoding="utf-8")
			self.assertIn("from program.", source,
						  "{} is exempted as an entrypoint but no longer "
						  "delegates to the program layer".format(name))

	def test_delegates_are_really_pure_delegates(self):
		# The exemption says "the page is in tui/__main__, not here". If one of
		# these ever grows its own rendering, it has to pass the chrome gate
		# instead of sliding through on a stale tuple entry.
		for name in self.DELEGATES:
			source = (REPO / name).read_text(encoding="utf-8")
			self.assertIn("from tui.__main__ import", source,
						  "{} is exempted as a delegate but no longer "
						  "delegates to tui/__main__".format(name))

	def test_in_scope_scripts_use_shared_chrome(self):
		unthemed = [
			name for name in NoPrivateAnsiTest.MIGRATED
			if name not in self.PENDING_THEMING
			and name not in self.SCREEN_RENDERERS
			and name not in self.DELEGATES
			and name not in self.PROGRAM_INTERNALS
			and not self.uses_chrome(name)
		]
		self.assertEqual(
			unthemed, [],
			"these scripts print without a shared chrome helper "
			"(tui.header/panel/rule/status/field/fill/menu or the table "
			"helpers): {}".format(", ".join(unthemed)))


class NoNestedSectionTest(unittest.TestCase):
	"""A section inside a panel doubles the heading.

	A `tui.panel` already frames its rows, so a `tui.section` in that slot
	paints a second heading band inside the box; the page helper there is
	`tui.style(..., fg="header-fg", bold=True)`.
	"""

	def test_no_script_puts_a_section_inside_a_panel(self):
		offenders = []
		for name in NoPrivateAnsiTest.MIGRATED:
			tree = ast.parse((REPO / name).read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if not is_tui_call(node, "panel"):
					continue
				for arg in node.args:
					for inner in ast.walk(arg):
						if is_tui_call(inner, "section"):
							offenders.append("{}:{}".format(name, inner.lineno))
		self.assertEqual(offenders, [],
						 "tui.section nested inside tui.panel: {}".format(
							 ", ".join(offenders)))


class ActionInitAnsiTest(unittest.TestCase):
	"""action.main() must enable ANSI before it resolves capabilities.

	A Windows console without VT processing prints literal ESC[...m codes, so the
	console bootstrap has to run once before the first detect() call. The shared
	recorder pins both the count and the order.
	"""

	def test_main_inits_ansi_once_before_first_detect(self):
		from scripts.action import __main__ as action_module
		events = []
		real_detect = tui.detect

		def record_init_ansi():
			events.append("init_ansi")

		def record_detect(*args, **kwargs):
			events.append("detect")
			return real_detect(*args, **kwargs)

		with mock.patch.dict(os.environ, clean_env(), clear=True), \
				mock.patch.object(sys, "argv", ["action.py"]), \
				mock.patch.object(action_module, "load_actions", return_value={}), \
				mock.patch.object(action_module, "list_actions"), \
				mock.patch.object(tui, "init_ansi", side_effect=record_init_ansi), \
				mock.patch.object(tui, "detect", side_effect=record_detect):
			action_module.main()

		self.assertEqual(events.count("init_ansi"), 1,
						 "main() did not call tui.init_ansi() exactly once")
		self.assertIn("detect", events, "main() never resolved capabilities")
		self.assertLess(events.index("init_ansi"), events.index("detect"),
						"tui.init_ansi() must run before the first tui.detect()")


class ScreensaverMenuTest(unittest.TestCase):
	"""The menu decodes keys through tui.keys; a real terminal smoke is owed."""

	class Stream:
		def __init__(self, tty=True):
			self._buffer = io.StringIO()
			self._tty = tty

		def write(self, text):
			return self._buffer.write(text)

		def flush(self):
			pass

		def isatty(self):
			return self._tty

		def getvalue(self):
			return self._buffer.getvalue()

	def setUp(self):
		from scripts.screensaver import __main__ as module
		self.screensaver = module

	def test_step_wraps_up_and_down(self):
		self.assertEqual(self.screensaver.menu_step(3, 0, "up"), ("move", 2))
		self.assertEqual(self.screensaver.menu_step(3, 2, "down"), ("move", 0))
		self.assertEqual(self.screensaver.menu_step(3, 1, "up"), ("move", 0))

	def test_step_enter_selects_and_escape_exits(self):
		self.assertEqual(self.screensaver.menu_step(3, 1, "enter"),
						 ("select", 1))
		for key in ("esc", "ctrl-c"):
			self.assertEqual(self.screensaver.menu_step(3, 1, key),
							 ("exit", 1))

	def test_step_unknown_key_redraws_in_place(self):
		self.assertEqual(self.screensaver.menu_step(3, 1, "x"), ("move", 1))
		self.assertEqual(self.screensaver.menu_step(3, 1, None), ("move", 1))

	def test_step_digit_selects_the_row_it_labels(self):
		self.assertEqual(self.screensaver.menu_step(3, 0, "2"), ("select", 1))
		self.assertEqual(self.screensaver.menu_step(3, 2, "1"), ("select", 0))
		self.assertEqual(self.screensaver.menu_step(3, 0, "3"), ("select", 2))

	def test_step_out_of_range_digit_redraws_in_place(self):
		self.assertEqual(self.screensaver.menu_step(3, 1, "4"), ("move", 1))
		self.assertEqual(self.screensaver.menu_step(3, 1, "0"), ("move", 1))

	def test_select_returns_the_file_through_the_decoded_keys(self):
		stream = self.Stream()
		keys = iter(["down", "enter"])
		with mock.patch.object(sys, "stdout", stream), \
				mock.patch.object(tui.keys, "read_key",
								  side_effect=lambda *a, **k: next(keys, None)), \
				mock.patch.object(tui.keys, "raw_mode",
								  return_value=contextlib.nullcontext()):
			chosen = self.screensaver.get_menu_selection(
				["alpha.screensaver", "beta.screensaver"])
		self.assertTrue(chosen.endswith("beta.screensaver"), chosen)
		self.assertIn(tui.screen.CURSOR_HIDE, stream.getvalue())
		self.assertIn(tui.screen.ALT_SCREEN_ON, stream.getvalue())

	def test_escape_leaves_with_status_zero_and_restores_the_cursor(self):
		stream = self.Stream()
		with mock.patch.object(sys, "stdout", stream), \
				mock.patch.object(tui.keys, "read_key", return_value="esc"), \
				mock.patch.object(tui.keys, "raw_mode",
								  return_value=contextlib.nullcontext()):
			with self.assertRaises(SystemExit) as caught:
				self.screensaver.get_menu_selection(["alpha.screensaver"])
		self.assertEqual(caught.exception.code, 0)
		out = stream.getvalue()
		self.assertIn(tui.screen.CURSOR_SHOW, out)
		self.assertIn(tui.screen.ALT_SCREEN_OFF, out)


class FakeStreamSession:
	"""A recorded pty session: chunks out, writes/resizes in, no real child."""

	def __init__(self, scrollback=2000):
		self.scrollback = scrollback
		self.chunks = []
		self.written = []
		self.sizes = []
		self.closed = False
		self.status = "idle"
		self.error = None
		self.screen = None

	def start(self, argv, columns=80, lines=24, cwd=None, env=None):
		from tui import vtscreen
		self.argv = argv
		self.screen = vtscreen.VTScreen(columns, lines, scrollback=self.scrollback)
		self.sizes.append((columns, lines))
		self.status = "running"
		return True

	@property
	def alive(self):
		return self.status == "running"

	def feed(self):
		total = 0
		while self.chunks:
			chunk = self.chunks.pop(0)
			self.screen.feed(chunk)
			total += len(chunk)
		return total

	def write(self, data):
		self.written.append(data)

	def resize(self, columns, lines):
		self.sizes.append((columns, lines))
		if self.screen is not None:
			self.screen.resize(columns, lines)

	def kill_tree(self, wait=False):
		self.status = "killed"

	def close(self, blocking=False):
		self.closed = True


class LauncherViewTest(unittest.TestCase):
	"""The fullscreen launcher's pure seams: rows, keys, history and ASCII.

	ScreensaverMenuTest is the precedent for a fullscreen menu; here `draw()`
	gets a fake screen and `handle()` gets key tokens, so no live tty is owed.
	config.ini is redirected to a temp file through the `tui.config` seam.
	"""

	RECORDS = (
		{"id": "count", "name": "COUNT", "size": 0, "description": "Count"},
		{"id": "alias", "name": "ALIAS", "size": 0, "description": "Aliases"},
	)
	ACTIONS = {"clear": {"command": "cls", "description": "Clear the screen"}}

	class Screen:
		def __init__(self, width=80, height=24):
			self._buffer = io.StringIO()
			self._size = (width, height)

		def size(self):
			return self._size

		def write(self, text):
			return self._buffer.write(text)

		def flush(self):
			pass

		def getvalue(self):
			return self._buffer.getvalue()

	def setUp(self):
		from program import views_tui
		self.views = views_tui
		self.folder = tempfile.mkdtemp()
		self.previous = tui.config.CONFIG_FILE
		tui.config.CONFIG_FILE = os.path.join(self.folder, "config.ini")
		self.addCleanup(setattr, tui.config, "CONFIG_FILE", self.previous)
		self.addCleanup(shutil.rmtree, self.folder, True)

	def state(self):
		return {"items": self.views.build_items(self.RECORDS, self.ACTIONS),
				"focus": 0, "offset": 0, "mode": "browse", "option": 0,
				"history": [], "history_focus": 0, "help": False,
				"help_scroll": 0, "saved": None}

	def cap(self):
		return tui.Capabilities(level="16", unicode=True, width=80,
							   isatty=True, plain=False, reason="test")

	def test_lists_scroll_inside_their_panels_while_navigate_stays_pinned(self):
		state = self.state()
		records = tuple(
			{"id": "s{}".format(index), "name": "S{}".format(index),
			 "size": 0, "description": "Script"}
			for index in range(40))
		actions = {"a{}".format(index): {"command": "echo",
										 "description": "Action"}
				   for index in range(12)}
		state["items"] = self.views.build_items(records, actions)
		cases = ((39, "> S39"), (51, "> a11"), (54, "> EXIT"))
		for focus, label in cases:
			state["focus"] = focus
			for height in (24, 20, 14):
				screen = self.Screen(80, height)
				self.views.draw(screen, state, self.cap())
				out = screen.getvalue()
				self.assertIn(label, out, (focus, height))
				self.assertIn("NAVIGATE", out, (focus, height))
				self.assertIn("ACTIONS", out, (focus, height))
				self.assertIn("SCRIPTS", out, (focus, height))

	def test_masthead_has_no_divider_and_panels_take_the_row(self):
		"""#135: the panels start under the title band and keep the footer."""
		state = self.state()
		label = state["items"][0]["label"]
		for height in (24, 20, 14):
			screen = self.Screen(80, height)
			self.views.draw(screen, state, self.cap())
			rows = {}
			for (x, y), (char, _style) in replay(screen.getvalue()).items():
				rows.setdefault(y, {})[x] = char

			def line(y):
				return "".join(rows[y].get(x, " ") for x in range(80))

			below_masthead = line(1)
			self.assertIn("SCRIPTS", below_masthead, height)
			self.assertIn(label, below_masthead, height)
			self.assertIn("ARROWS", line(height - 1), height)
			self.assertEqual(state["right_height"], height - 2, height)

	def test_movement_wraps_and_enter_opens_then_runs(self):
		state = self.state()
		self.views.handle(state, "up")
		self.assertEqual(state["items"][state["focus"]]["kind"], "exit")
		self.views.handle(state, "down")
		self.assertEqual(state["items"][state["focus"]]["id"], "count")
		self.assertIsNone(self.views.handle(state, "enter"))
		self.assertEqual(state["mode"], "args")
		self.assertEqual(state["pane"], "right")
		self.views.handle(state, "esc")
		self.assertEqual(state["pane"], "left")
		self.views.handle(state, "down")
		self.views.handle(state, "down")
		self.assertEqual(self.views.handle(state, "space"),
						 ("run", "action", "clear", []))
		self.assertEqual(self.views.handle(state, "esc"), "quit")

	def test_argless_selection_hints_immediate_enter_and_runs(self):
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "bare", "label": "BARE", "description": "",
			"path": "", "doc": "", "usage": [], "args": []})
		state["focus"] = 0
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		self.assertIn("ENTER runs immediately", screen.getvalue())
		self.assertEqual(self.views.handle(state, "enter"),
						 ("run", "script", "bare", []))
		self.assertEqual(state["mode"], "browse")
		self.assertIsNone(state["args"])

	def test_script_with_args_still_opens_the_args_screen(self):
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": ["file"]})
		state["focus"] = 0
		browse = self.Screen()
		self.views.draw(browse, state, self.cap())
		self.assertNotIn("ENTER runs immediately", browse.getvalue())
		self.assertIsNone(self.views.handle(state, "enter"))
		self.assertEqual(state["mode"], "args")
		self.assertEqual(state["pane"], "right")
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		self.assertIn("Run", screen.getvalue())

	def test_args_screen_passes_checks_and_field_values_as_argv(self):
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": ["--verbose", "file"]})
		state["focus"] = 0
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		rows = state["args"]["rows"]
		rows[0]["check"].toggle()
		# A positional is textfield-only: its value is always in play.
		rows[1]["field"].value = "a b"
		state["args"]["focus"] = len(rows)  # the Run button row
		self.assertEqual(self.views.handle(state, "enter"),
						 ("run", "script", "tool", ["--verbose", "a", "b"]))

	def test_args_screen_survives_an_unbalanced_quote(self):
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": ["file"]})
		state["focus"] = 0
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		rows = state["args"]["rows"]
		rows[0]["field"].value = '"a b'
		state["args"]["focus"] = len(rows)
		self.assertEqual(self.views.handle(state, "enter"),
						 ("run", "script", "tool", ['"a', "b"]))

	def test_args_screen_keeps_windows_path_backslashes(self):
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": ["file"]})
		state["focus"] = 0
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		rows = state["args"]["rows"]
		rows[0]["field"].value = "D:\\Videos\\clip.mp4"
		state["args"]["focus"] = len(rows)
		self.assertEqual(self.views.handle(state, "enter"),
						 ("run", "script", "tool", ["D:\\Videos\\clip.mp4"]))

	def test_an_action_card_is_name_description_and_command_only(self):
		"""#107: a macro is read-only: no USAGE block, no scraped arg rows."""
		actions = {"deploy": {"command": "run --target prod [dir]",
							  "description": "Deploy the build"}}
		items = self.views.build_items(self.RECORDS, actions)
		index = len(self.RECORDS)
		state = {"items": items, "focus": index, "offset": 0,
				 "mode": "browse"}
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		text = tui.strip_ansi(screen.getvalue())
		self.assertEqual(items[index]["label"], "deploy")
		self.assertEqual(items[index]["args"], [])
		self.assertIn("Deploy the build", text)
		self.assertIn("run --target prod [dir]", text)
		self.assertNotIn("USAGE", text)
		self.assertNotIn("ARGUMENTS", text)
		self.assertNotIn("ENTER runs immediately", text)
		self.assertEqual(self.views.handle(state, "enter"),
						 ("run", "action", "deploy", []))

	def test_newfile_args_come_from_its_argparse_definitions(self):
		"""#80: real flags and hints, not the docstring usage tokens."""
		records = ({"id": "newfile", "name": "NEWFILE", "size": 0,
					"description": ""},)
		item = self.views.build_items(records, {})[0]
		specs = self.views._item_args(item)
		self.assertEqual([spec["name"] for spec in specs],
						 ["-d/--dirs", "-sd/--subdir", "-f/--files"])
		self.assertEqual([spec["flag"] for spec in specs],
						 ["-d", "-sd", "-f"])
		self.assertFalse(any(spec["boolean"] for spec in specs))
		self.assertEqual([spec["hint"] for spec in specs],
						 ["dirs...", "subdirs...", "files..."])

	def test_boolean_and_value_arguments_are_split_from_argparse(self):
		"""#80: store_true flags are boolean, value flags carry a hint."""
		records = ({"id": "count", "name": "COUNT", "size": 0,
					"description": ""},)
		item = self.views.build_items(records, {})[0]
		specs = {spec["dest"]: spec for spec in self.views._item_args(item)}
		self.assertTrue(specs["raw"]["boolean"])
		self.assertTrue(specs["all"]["boolean"])
		self.assertFalse(specs["dirs"]["boolean"])
		self.assertEqual(specs["dirs"]["hint"], "dirs")

	def test_empty_value_field_draws_its_hint(self):
		"""#80: an empty value field is visible as [hint] even unfocused."""
		spec = {"name": "-d/--dirs", "flag": "-d", "dest": "dirs",
				"boolean": False, "hint": "dirs...", "multi": True}
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": [spec]})
		state["focus"] = 0
		self.views.handle(state, "enter")
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		self.assertIn("[dirs...", tui.strip_ansi(screen.getvalue()))

	def test_empty_field_greys_its_default_and_never_emits_it(self):
		"""#82: a default is visible in the field but absent from the argv."""
		spec = {"name": "-d/--dirs", "flag": "-d", "dest": "dirs",
				"boolean": False, "hint": "dirs", "multi": True, "default": "."}
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": [spec]})
		state["focus"] = 0
		self.views.handle(state, "enter")
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		self.assertIn("[dirs=.", tui.strip_ansi(screen.getvalue()))
		rows = state["args"]["rows"]
		rows[0]["check"].toggle()
		self.assertEqual(self.views._args_argv(state["args"]), ["-d"])

	def test_typing_checks_and_edits_then_up_leaves_the_field(self):
		"""#80: typing on a row enables it and edits; up/down leave the field."""
		spec = {"name": "-d/--dirs", "flag": "-d", "dest": "dirs",
				"boolean": False, "hint": "dirs...", "multi": True}
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL", "description": "",
			"path": "", "doc": "", "usage": [], "args": [spec]})
		state["focus"] = 0
		self.views.handle(state, "enter")
		self.views.handle(state, "p")
		row = state["args"]["rows"][0]
		self.assertTrue(row["check"].value)
		self.assertTrue(state["args"]["editing"])
		self.assertEqual(row["field"].value, "p")
		self.views.handle(state, "a")
		self.assertEqual(row["field"].value, "pa")
		self.views.handle(state, "down")
		self.assertFalse(state["args"]["editing"])
		self.assertEqual(state["args"]["focus"], 1)
		self.assertEqual(self.views._args_argv(state["args"]), ["-d", "pa"])

	def test_edit_returns_the_focused_file(self):
		state = self.state()
		result = self.views.handle(state, "e")
		self.assertEqual(result[0], "edit")
		self.assertTrue(result[1].endswith("__main__.py"), result[1])

	def test_history_wheel_scrolls_the_pane_and_arrows_move_the_selection(self):
		state = self.state()
		state["mode"] = "history"
		state["pane"] = "right"
		state["history"] = ["script:a", "script:b", "script:c"]
		self.assertIsNone(self.views.handle(state, "mouse:wheel-down:40:5"))
		self.assertEqual(state["history_focus"], 0, "the wheel never selects")
		self.assertEqual(state["history_scroll"], 1, "the wheel scrolls the pane")
		self.assertIsNone(self.views.handle(state, "down"))
		self.assertEqual(state["history_focus"], 1)
		self.views.handle(state, "up")
		self.assertEqual(state["history_focus"], 0)

	def test_history_keyboard_movement_resumes_follow_after_the_wheel(self):
		state = self.state()
		state["mode"] = "history"
		state["pane"] = "right"
		state["history"] = ["script:s{}".format(index)
							for index in range(40)]
		self.views.draw(self.Screen(80, 14), state, self.cap())
		for _ in range(20):
			self.views.handle(state, "mouse:wheel-down:40:6")
		self.assertGreater(state["history_scroll"], 1,
						   "the wheel scrolled away")
		self.views.handle(state, "down")
		screen = self.Screen(80, 14)
		self.views.draw(screen, state, self.cap())
		self.assertIn("> catro-scripts s1", screen.getvalue(),
					  "the moved selection must scroll back into view")

	def test_wheel_over_a_list_scrolls_its_frame_without_activating(self):
		state = self.state()
		records = tuple(
			{"id": "s{}".format(index), "name": "S{}".format(index),
			 "size": 0, "description": "Script"}
			for index in range(40))
		state["items"] = self.views.build_items(records, {})
		self.views.draw(self.Screen(80, 14), state, self.cap())
		top, bottom, interior, count = state["left_frames"]["SCRIPTS"]
		self.assertLess(interior, count, "the frame must overflow to scroll")
		row = top + 1
		self.assertIsNone(self.views.handle(
			state, "mouse:wheel-down:2:{}".format(row)))
		self.assertEqual(state["focus"], 0, "the wheel must not move the focus")
		self.assertEqual(state["scroll"]["SCRIPTS"], 1)
		self.views.handle(state, "mouse:wheel-up:2:{}".format(row))
		self.assertEqual(state["scroll"]["SCRIPTS"], 0)
		for _ in range(count):
			self.views.handle(state, "mouse:wheel-down:2:{}".format(row))
		self.assertEqual(state["scroll"]["SCRIPTS"], count - interior,
						 "the frame clamps at the last page")

	def test_history_is_newest_first_deduplicated_and_capped(self):
		for index in range(self.views.HISTORY_LIMIT + 2):
			self.views.remember("script", "s{}".format(index))
		self.views.remember("action", "last")
		self.views.remember("script", "s0")
		entries = self.views.history()
		self.assertEqual(entries[0], "script:s0")
		self.assertEqual(len(entries), self.views.HISTORY_LIMIT)
		self.assertEqual(len(entries), len(set(entries)))

	def test_ascii_capabilities_draw_without_unicode(self):
		cap = tui.Capabilities(level="16", unicode=False, width=80,
							   isatty=True, plain=False, reason="test")
		screen = self.Screen()
		self.views.draw(screen, self.state(), cap)
		text = screen.getvalue()
		self.assertIn("|", text, "ASCII caps lost the column separator")
		self.assertEqual([char for char in text if ord(char) > 127], [])

	def test_failed_option_save_is_surfaced(self):
		cap = tui.Capabilities(level="16", unicode=True, width=80,
							   isatty=True, plain=False, reason="test")
		state = self.state()
		state["focus"] = [item["kind"] for item in state["items"]].index(
			"options")
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		for _ in range(state["options"]["rows"].index(
				state["options"]["rows"][-1])):  # walk down to the buttons row
			self.views.handle(state, "down")
		tui.config.CONFIG_FILE = self.folder  # a directory: writes raise OSError
		self.views.handle(state, "enter")
		screen = self.Screen()
		self.views.draw(screen, state, cap)
		self.assertIs(state["saved"], False)
		self.assertIn("[warn]", screen.getvalue())

	def test_options_pane_shows_exactly_eight_controls_one_per_row(self):
		state = self.state()
		state["focus"] = [item["kind"] for item in state["items"]].index(
			"options")
		self.views.handle(state, "enter")
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		rows = state["options"]["rows"]
		self.assertEqual(len(rows), 8)
		text = tui.text.strip_ansi(screen.getvalue())
		lines = text.splitlines()
		labels = ["Theme", "Inline scripts: use embedded terminal",
				  "TUI scripts: use embedded terminal", "Scrollback lines:",
				  "Print command history on close", "Preferred editor:",
				  "Save history"]
		hits = []
		for label in labels:
			found = [index for index, line in enumerate(lines) if label in line]
			self.assertTrue(found, "missing control: " + label)
			hits.append(found[0])
		self.assertEqual(len(set(hits)), len(labels),
						 "controls must each own a row")
		self.assertIn("<script filename>", lines[hits[5]])
		buttons = [index for index, line in enumerate(lines)
				   if "Close" in line and "Revert" in line
				   and "[info]" not in line]
		self.assertEqual(len(buttons), 1, "Close/Revert must share a row")
		self.assertNotIn(buttons[0], hits)
		self.assertNotIn("Cancel", [line for line in lines
								   if "Close" in line or "Revert" in line])

	def test_options_close_saves_and_revert_reloads_from_disk(self):
		state = self.state()
		state["focus"] = [item["kind"] for item in state["items"]].index(
			"options")
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		rows = state["options"]["rows"]
		rows[1]["widget"].toggle()          # inline terminal
		rows[5]["widget"].value = "nano -w"  # editor command
		rows[6]["limit"].value = "42"        # max entries
		state["options"]["focus"] = 7        # the buttons row: Close selected
		self.views.handle(state, "enter")
		self.assertIs(state["saved"], True)
		self.assertEqual(state["pane"], "left")
		self.assertEqual(tui.config.get("tui", "inline_terminal"), "1")
		self.assertEqual(tui.config.get("tui", "editor"), "nano -w")
		self.assertEqual(tui.config.get("tui", "history_limit"), "42")
		self.views.handle(state, "enter")    # reopen the options pane
		self.views.draw(self.Screen(), state, self.cap())
		state["options"]["rows"][5]["widget"].value = "draft"
		state["options"]["focus"] = 7
		self.views.handle(state, "right")    # Revert
		self.views.handle(state, "enter")
		self.assertIsNone(state["options"])
		self.views.draw(self.Screen(), state, self.cap())
		reloaded = state["options"]["rows"]
		self.assertEqual(reloaded[5]["widget"].value, "nano -w",
						 "Revert must reload the saved editor command")
		self.assertEqual(reloaded[6]["limit"].value, "42")

	def test_options_revert_button_reloads_and_close_saves(self):
		state = self.state()
		state["focus"] = [item["kind"] for item in state["items"]].index(
			"options")
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		state["options"]["rows"][5]["widget"].value = "vim"
		state["options"]["focus"] = 7
		self.views.handle(state, "right")   # Revert
		self.views.handle(state, "enter")
		self.views.draw(self.Screen(), state, self.cap())
		self.assertEqual(state["options"]["rows"][5]["widget"].value, "")
		self.views.handle(state, "right")   # select Revert
		self.views.handle(state, "enter")   # restore last-saved again
		self.views.draw(self.Screen(), state, self.cap())
		state["options"]["rows"][5]["widget"].value = "vim"
		state["options"]["focus"] = 7       # Close
		self.views.handle(state, "enter")   # Close saves
		self.assertEqual(state["pane"], "left")
		self.assertIsNone(state["options"])
		self.assertEqual(tui.config.get("tui", "editor"), "vim")

	def test_embedded_terminal_option_streams_the_child_in_the_pane(self):
		# #112 stage C: an embedded run is streamed, never captured into text.
		tui.config.set("tui", "inline_terminal", "1")
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "bare", "label": "BARE", "description": "",
			"path": "", "doc": "", "usage": [], "args": [],
			"terminal": "inline"})
		state["focus"] = 0
		session = FakeStreamSession()
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=["child"]):
			self.assertTrue(self.views._stream_run(
				state, ("run", "script", "bare", [])))
		self.assertEqual(state["mode"], "stream")
		self.assertEqual(state["pane"], "right")
		session.chunks.append(
			b"\x1b[31mfirst\x1b[0m\r\nsecond\r\n")
		screen = self.Screen()
		self.views.draw(screen, state, self.cap())
		text = tui.strip_ansi(screen.getvalue())
		self.assertIn("first", text)
		self.assertIn("second", text)
		self.assertNotIn("[31m", text)
		session.status = "exited"
		self.assertIsNone(self.views.handle(state, "esc"))
		self.assertEqual(state["mode"], "browse")
		self.assertIsNone(state["stream"])

	def test_stream_pane_scrolls_history_with_arrows_pages_and_home_end(self):
		# #111 keys now drive the streaming pane's retained history after exit.
		tui.config.set("tui", "inline_terminal", "1")
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "bare", "label": "BARE", "description": "",
			"path": "", "doc": "", "usage": [], "args": [],
			"terminal": "inline"})
		state["focus"] = 0
		session = FakeStreamSession()
		session.chunks.append("\r\n".join(
			"row-{}".format(index) for index in range(100)).encode())
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=["child"]):
			self.assertTrue(self.views._stream_run(
				state, ("run", "script", "bare", [])))
		self.views.draw(self.Screen(), state, self.cap())
		session.status = "exited"
		self.views.draw(self.Screen(), state, self.cap())
		info = state["stream"]
		page = info["page"]
		tail = session.screen.total - page
		self.assertIsNone(info["scroll"])
		canvas = state["canvas"]
		self.assertIn("row-99", "\n".join(
			canvas.region(0, 0, canvas.width, canvas.height)))
		self.views.handle(state, "up")
		self.assertEqual(state["stream"]["scroll"], tail - 1)
		self.views.handle(state, "pageup")
		self.assertEqual(state["stream"]["scroll"], tail - 1 - page)
		self.views.handle(state, "home")
		self.assertEqual(state["stream"]["scroll"], 0)
		self.views.draw(self.Screen(), state, self.cap())
		canvas = state["canvas"]
		text = "\n".join(canvas.region(0, 0, canvas.width, canvas.height))
		self.assertIn("row-0 ", text + " ")
		self.assertNotIn("row-99", text)
		self.views.handle(state, "end")
		self.assertIsNone(state["stream"]["scroll"])
		self.views.handle(state, "down")
		self.assertIsNone(state["stream"]["scroll"])
		self.assertEqual(state["mode"], "stream")

	def test_end_key_clamps_help_scroll_so_up_moves(self):
		cap = tui.Capabilities(level="16", unicode=True, width=80,
							   isatty=True, plain=False, reason="test")
		state = self.state()
		self.views.handle(state, "h")
		self.views.handle(state, "end")
		self.views.draw(self.Screen(), state, cap)
		bottom = state["help_scroll"]
		self.assertLess(bottom, 10 ** 6, "end must leave a clamped scroll")
		self.views.handle(state, "up")
		self.assertEqual(state["help_scroll"], max(0, bottom - 1))

	def _click(self, x, y, button=0):
		"""The `mouse:...` token a real terminal produces for one press."""
		event = tui.mouse.decode(
			"\x1b[<{};{};{}M".format(button, x + 1, y + 1))
		return tui.mouse.token(event)

	def _row_y(self, state, owner):
		"""The screen row of the left-column click target for `owner`."""
		return next(y for y, hit in state["left_hits"].items() if hit == owner)

	def test_right_click_selects_the_row_like_arrow_keys_and_never_opens(self):
		state = self.state()
		self.views.draw(self.Screen(), state, self.cap())
		target = next(index for index, item in enumerate(state["items"])
					  if item["kind"] == "script")
		self.assertIsNone(self.views.handle(
			state, self._click(2, self._row_y(state, target), button=2)))
		self.assertEqual(state["focus"], target)
		self.assertEqual(state["pane"], "left")
		self.assertEqual(state["mode"], "browse")
		clicked = self.Screen()
		self.views.draw(clicked, state, self.cap())
		arrowed = self.state()
		arrowed["focus"] = target
		expected = self.Screen()
		self.views.draw(expected, arrowed, self.cap())
		self.assertEqual(clicked.getvalue(), expected.getvalue(),
						 "the right-click preview must match arrow selection")

	def test_right_click_never_runs_an_action(self):
		state = self.state()
		self.views.draw(self.Screen(), state, self.cap())
		target = next(index for index, item in enumerate(state["items"])
					  if item["kind"] == "action")
		result = self.views.handle(
			state, self._click(2, self._row_y(state, target), button=2))
		self.assertIsNone(result, "a right click must never start a run")
		self.assertEqual(state["mode"], "browse")
		self.assertEqual(state["pane"], "left")
		self.assertEqual(state["focus"], target)

	def test_left_click_still_opens_args_and_runs_actions(self):
		state = self.state()
		state["items"].insert(0, {
			"kind": "script", "id": "tool", "label": "TOOL",
			"description": "", "path": "", "doc": "", "usage": [],
			"args": ["file"]})
		state["focus"] = 0
		self.views.draw(self.Screen(), state, self.cap())
		self.assertIsNone(self.views.handle(
			state, self._click(2, self._row_y(state, 0))))
		self.assertEqual(state["mode"], "args")
		self.assertEqual(state["pane"], "right")

		state = self.state()
		self.views.draw(self.Screen(), state, self.cap())
		action = next(index for index, item in enumerate(state["items"])
					  if item["kind"] == "action")
		self.assertEqual(
			self.views.handle(
				state, self._click(2, self._row_y(state, action))),
			("run", "action", "clear", []))

	def test_a_kill_signal_leaves_a_clean_terminal(self):
		"""#142: Ctrl-Break/SIGTERM unwinds like Ctrl-C and restores the tty."""
		class TTY(io.StringIO):
			def isatty(self):
				return True

			def fileno(self):
				return 1

		stream = TTY()

		def kill(*args, **kwargs):
			signal.raise_signal(getattr(signal, "SIGBREAK", signal.SIGTERM))

		with mock.patch.object(sys, "stdout", stream), \
				mock.patch.object(tui.keys, "read_key", kill):
			self.assertIsNone(self.views.fullscreen([], {}, self.cap()))
		out = stream.getvalue()
		for code in (tui.screen.ALT_SCREEN_OFF, tui.screen.CURSOR_SHOW,
					 tui.screen.SGR_RESET, tui.mouse.DISABLE):
			self.assertIn(code, out)


class LauncherReloadTest(unittest.TestCase):
	"""An edit can change actions.json, so the loop reloads it."""

	def test_returning_from_edit_reloads_the_actions(self):
		from program import __main__ as launcher
		cap = tui.Capabilities(level="16", unicode=True, width=80,
							   isatty=True, plain=False, reason="test")
		with mock.patch.object(launcher.tui, "init_ansi"), \
				mock.patch.object(launcher.tui, "detect", return_value=cap), \
				mock.patch.object(launcher.scan, "script_records",
								  return_value=[]), \
				mock.patch.object(launcher.action, "load_actions",
								  return_value={}) as loads, \
				mock.patch.object(launcher.views_tui, "fullscreen",
								  side_effect=[("edit", "file.py"),
											   ("run", "script", "count", [])]), \
				mock.patch.object(launcher.views_tui, "edit_file"), \
				mock.patch.object(launcher.dispatch, "run",
								  return_value=0) as run:
			launcher.main([])
		self.assertEqual(loads.call_count, 2,
						 "actions must be reloaded after an edit")
		run.assert_called_once_with("count", [])


class KeygenMarkerTests(unittest.TestCase):
	"""The picker pointer must survive a legacy codepage.

	`cap.unicode` only proves the box glyphs encode. cp437/cp850 draw boxes but
	cannot take U+25B6, so the old unconditional marker raised
	`UnicodeEncodeError` inside the picker; the ASCII `>` is the fallback.
	"""

	def cap(self, unicode=True):
		return mock.Mock(unicode=unicode, plain=False, level="256")

	def test_utf8_stream_keeps_the_pointer(self):
		stream = mock.Mock(encoding="utf-8")
		self.assertEqual(keygen.marker_for(stream, self.cap()), "\u25b6")

	def test_legacy_codepage_falls_back_to_ascii(self):
		stream = mock.Mock(encoding="cp437")
		self.assertEqual(keygen.marker_for(stream, self.cap()), ">")

	def test_no_unicode_capability_falls_back_to_ascii(self):
		stream = mock.Mock(encoding="utf-8")
		self.assertEqual(keygen.marker_for(stream, self.cap(unicode=False)), ">")

	def test_unknown_encoding_falls_back_to_ascii(self):
		stream = mock.Mock(encoding="no-such-codec")
		self.assertEqual(keygen.marker_for(stream, self.cap()), ">")

	def test_stream_without_an_encoding_falls_back_to_ascii(self):
		stream = mock.Mock(spec=["write"])
		self.assertEqual(keygen.marker_for(stream, self.cap()), ">")


if __name__ == "__main__":
	unittest.main()
