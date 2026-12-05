# Launcher wiring for the always-stream pty pane (stage C)
"""
		EMBEDDED TERMINAL, STAGE C
		===========================
The launcher's streaming pane: `program.tui_stream` decides when a run is
embedded, starts one fresh `program.stream.Session`, forwards keys with the
kill chords checked first, and paints the pane from the `VTScreen`. These units
use a recorded session and a fake screen, so no real pty or tty is needed;
`paint()` still runs the real frame path (`tui.panel` + `Canvas`).

Covered here: mode transitions, chord precedence, no capture path, the
start-failure exit-to-shell button, resize propagation and the scrollback
control mounted in the options pane.
"""

import re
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

from support import module_isolation  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

import tui  # noqa: E402
from program import stream, tui_options, tui_paint, tui_stream, views_tui  # noqa: E402
from tui import config, vtscreen, vtinput  # noqa: E402
from tui.canvas import Canvas  # noqa: E402
from program.tui_state import HISTORY_LIMIT  # noqa: E402


class RecordedSession:
	"""The `Session` surface the pane uses, backed by a real VTScreen."""

	def __init__(self, scrollback=2000, fail=None):
		self.scrollback = scrollback
		self.fail = fail
		self.chunks = []
		self.written = []
		self.sizes = []
		self.kills = 0
		self.closed = False
		self.status = stream.IDLE
		self.error = None
		self.screen = None

	def start(self, argv, columns=80, lines=24, cwd=None, env=None):
		self.argv = argv
		if self.fail:
			self.status = stream.START_FAILED
			self.error = self.fail
			return False
		self.screen = vtscreen.VTScreen(columns, lines, scrollback=self.scrollback)
		self.sizes.append((columns, lines))
		self.status = stream.RUNNING
		return True

	@property
	def alive(self):
		return self.status == stream.RUNNING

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
		self.kills += 1
		self.status = stream.KILLED

	def close(self, blocking=False):
		self.closed = True


class FakeScreen:
	def __init__(self, width=100, height=30):
		self._size = (width, height)
		self._seen = self._size
		self.text = []

	def size(self):
		return self._size

	def poll_resize(self):
		changed = self._size != self._seen
		self._seen = self._size
		return changed

	def write(self, text):
		self.text.append(text)

	def flush(self):
		pass


def _cap():
	return tui.Capabilities(level="16", unicode=True, width=100,
						   isatty=True, plain=False, reason="test")


_ANSI = re.compile("\x1b\\[[0-9;]*m")


def _plain(text):
	return _ANSI.sub("", text)


def _state(item_id="child"):
	return {"items": [{"kind": "script", "id": item_id, "label": item_id,
					   "description": "", "path": "", "doc": "", "usage": [],
					   "args": [], "terminal": "inline"}],
			"focus": 0, "mode": "browse", "pane": "left", "history": [],
			"history_focus": 0, "help": False, "help_scroll": 0,
			"saved": None, "args": None, "options": None, "stream": None}


def _draw(state, screen=None):
	canvas = Canvas(100, 30, stream=screen or FakeScreen())
	tui_stream.paint(canvas, state, 30, 2, 68, 24, _cap(),
					 _blit_for(canvas))
	return canvas


def _blit_for(canvas):
	"""A minimal styled-string blit, matching tui_paint._blit's contract."""
	from program.tui_paint import _blit
	return lambda c, x, y, text, limit=None: _blit(c, x, y, text, limit)


class StreamRunTests(unittest.TestCase):
	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		self.previous = config.CONFIG_FILE
		config.CONFIG_FILE = Path(self.folder.name) / "config.ini"
		self.addCleanup(setattr, config, "CONFIG_FILE", self.previous)
		config.set("tui", "inline_terminal", "1")

	def start(self, argv=("child",), session=None):
		session = session or RecordedSession()
		state = _state()
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=list(argv)):
			self.assertTrue(tui_stream._stream_run(
				state, ("run", "script", "child", [])))
		return state, session

	def test_an_embedded_run_opens_the_stream_pane_without_capture(self):
		session = RecordedSession()
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=["child"]):
			state = _state()
			self.assertTrue(tui_stream._stream_run(
				state, ("run", "script", "child", [])))
		self.assertFalse(hasattr(tui_stream.dispatch, "capture"))
		self.assertEqual(state["mode"], "stream")
		self.assertEqual(state["pane"], "right")
		self.assertIs(state["stream"]["session"], session)
		self.assertEqual(session.sizes[0], (58, 18))

	def test_a_disabled_toggle_keeps_the_shell_run_path(self):
		config.set("tui", "inline_terminal", "0")
		state = _state()
		with mock.patch.object(tui_stream.stream, "Session") as factory:
			self.assertFalse(tui_stream._stream_run(
				state, ("run", "script", "child", [])))
		factory.assert_not_called()
		self.assertEqual(state["mode"], "browse")

	def test_a_start_failure_offers_the_exit_to_shell_button(self):
		session = RecordedSession(fail="could not start a pseudo-terminal")
		state = _state()
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=["child"]):
			tui_stream._stream_run(state, ("run", "script", "child", []))
		canvas = _draw(state)
		text = "\n".join(canvas.region(0, 0, canvas.width, canvas.height))
		self.assertIn("could not start a pseudo-terminal", text)
		self.assertIn("Run in shell", text)
		self.assertEqual(tui_stream._stream_key(state, "enter"),
						 ("shell-run", "script", "child", []))
		self.assertIsNone(state["stream"])
		self.assertEqual(state["mode"], "browse")

	def test_an_unknown_command_is_a_start_failure_without_a_pty(self):
		state = _state()
		with mock.patch.object(tui_stream.stream, "Session") as factory, \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=None):
			self.assertTrue(tui_stream._stream_run(
				state, ("run", "script", "child", [])))
		factory.return_value.start.assert_not_called()
		self.assertEqual(state["stream"]["session"].status,
						 stream.START_FAILED)
		self.assertIn("not found", state["stream"]["session"].error)


class StreamKeyTests(unittest.TestCase):
	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		self.previous = config.CONFIG_FILE
		config.CONFIG_FILE = Path(self.folder.name) / "config.ini"
		self.addCleanup(setattr, config, "CONFIG_FILE", self.previous)
		session = RecordedSession()
		self.session = session
		state = _state()
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=["child"]):
			config.set("tui", "inline_terminal", "1")
			tui_stream._stream_run(state, ("run", "script", "child", []))
		self.state = state

	def test_kill_chords_kill_first_and_are_never_forwarded(self):
		for token in ("pause", "ctrl-q"):
			self.session.status = stream.RUNNING
			before = self.session.kills
			tui_stream._stream_key(self.state, token)
			self.assertEqual(self.session.kills, before + 1)
			self.assertEqual(self.session.written, [])
			self.assertEqual(self.session.status, stream.KILLED)

	def test_ordinary_keys_are_forwarded_as_vt_bytes(self):
		tui_stream._stream_key(self.state, "a")
		tui_stream._stream_key(self.state, "up")
		tui_stream._stream_key(self.state, "ctrl-c")
		tui_stream._stream_key(self.state, "esc")
		self.assertEqual(self.session.written,
						 [b"a", b"\x1b[A", b"\x03", b"\x1b"])

	def test_child_exit_moves_to_the_scrollable_review_then_back(self):
		self.session.chunks.append("\r\n".join(
			"line-{}".format(index) for index in range(60)).encode())
		_draw(self.state)
		self.session.status = stream.EXITED
		tui_stream._stream_key(self.state, "up")
		self.assertEqual(self.state["mode"], "stream")
		self.assertIsNotNone(self.state["stream"]["scroll"])
		self.assertIsNone(tui_stream._stream_key(self.state, "esc"))
		self.assertEqual(self.state["mode"], "browse")
		self.assertIsNone(self.state["stream"])
		self.assertTrue(self.session.closed)

	def test_enter_and_space_are_inert_after_the_child_exits(self):
		self.session.status = stream.EXITED
		self.assertIsNone(views_tui.handle(self.state, "enter"))
		self.assertIsNone(views_tui.handle(self.state, "space"))
		self.assertEqual(self.state["mode"], "stream")
		self.assertIsNotNone(self.state["stream"])
		self.assertIsNone(views_tui.handle(self.state, "left"))
		self.assertEqual(self.state["mode"], "browse")
		self.assertIsNone(self.state["stream"])

	def test_held_enter_across_the_exit_never_runs_the_item_twice(self):
		# A held ENTER is one repeat burst: it started the run, the child
		# exited during it, and the rest must be dropped at the exit - never
		# fed back into the browse pane, where ENTER would run the item again.
		self.session.status = stream.EXITED
		outcomes = [views_tui.handle(self.state, "enter") for _ in range(6)]
		self.assertEqual([outcome for outcome in outcomes if outcome is not None], [])
		self.assertEqual(self.state["mode"], "stream")
		self.assertIsNotNone(self.state["stream"])

	def test_the_exit_transition_drains_the_buffered_keys_once(self):
		self.session.status = stream.EXITED
		with mock.patch.object(tui.keys, "drain", return_value=[]) as drained:
			tui_stream._stream_key(self.state, "enter")
			tui_stream._stream_key(self.state, "space")
			tui_stream._stream_key(self.state, "up")
			self.assertEqual(drained.call_count, 1)
			tui_stream._stream_key(self.state, "esc")
		self.assertEqual(self.state["mode"], "browse")

	def test_a_console_break_kills_a_live_child_and_is_claimed(self):
		self.assertTrue(tui_stream.on_break(self.state))
		self.assertEqual(self.session.kills, 1)
		self.assertEqual(self.session.status, stream.KILLED)
		self.assertFalse(tui_stream.on_break(self.state))

	def test_a_console_break_without_a_session_is_unclaimed(self):
		self.assertFalse(tui_stream.on_break({"stream": None}))
		self.assertFalse(tui_stream.on_break({}))

	def test_paint_feeds_and_propagates_pane_resizes(self):
		self.session.chunks.append(b"hello")
		_draw(self.state)
		self.assertEqual(self.session.sizes[-1], (66, 22))
		_draw(self.state)
		self.assertEqual(self.session.sizes[-1], (66, 22))
		self.assertEqual(len(self.session.sizes), 2)


class MousePaneTests(unittest.TestCase):
	"""#116: only an opted-in child gets mouse input, in panel coordinates."""

	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		previous = config.CONFIG_FILE
		config.CONFIG_FILE = Path(self.folder.name) / "config.ini"
		self.addCleanup(setattr, config, "CONFIG_FILE", previous)
		config.set("tui", "inline_terminal", "1")
		session = RecordedSession()
		state = _state()
		with mock.patch.object(tui_stream.stream, "Session",
							   return_value=session), \
				mock.patch.object(tui_stream.dispatch, "command",
								  return_value=["child"]):
			tui_stream._stream_run(state, ("run", "script", "child", []))
		self.session = session
		self.state = state

	def enable_reporting(self):
		self.session.chunks.append(b"\x1b[?1000h\x1b[?1006h")
		_draw(self.state)

	def test_a_mouse_event_inside_the_grid_reaches_the_child(self):
		self.enable_reporting()
		self.assertTrue(tui_stream._stream_mouse(
			self.state, ("press", 32, 4, ())))
		self.assertEqual(self.session.written, [b"\x1b[<0;2;2M"])
		self.assertTrue(tui_stream._stream_mouse(
			self.state, ("wheel-up", 40, 6, ())))
		self.assertEqual(self.session.written[-1], b"\x1b[<64;10;4M")

	def test_a_child_that_did_not_opt_in_and_the_outside_stay_chrome(self):
		_draw(self.state)
		self.assertFalse(tui_stream._stream_mouse(
			self.state, ("press", 32, 4, ())))
		self.enable_reporting()
		self.assertFalse(tui_stream._stream_mouse(
			self.state, ("press", 5, 4, ())))
		self.assertFalse(tui_stream._stream_mouse(
			self.state, ("press", 32, 29, ())))
		self.assertEqual(self.session.written, [])

	def test_a_click_outside_the_grid_never_moves_the_selection(self):
		# #137: a press on the menu while a session runs must not focus or
		# activate another row - that would abandon the stream mid-run.
		self.enable_reporting()
		self.state["items"].append(dict(self.state["items"][0], id="other",
										label="other"))
		self.state["left_hits"] = {5: 1}
		self.state["left_width"] = 30
		self.assertIsNone(views_tui.handle(self.state, "mouse:press:5:5"))
		self.assertEqual(self.state["focus"], 0)
		self.assertEqual(self.state["mode"], "stream")

	def test_a_wheel_notch_outside_the_grid_never_scrolls_the_menu(self):
		self.enable_reporting()
		self.state["left_width"] = 30
		self.state["left_frames"] = {"Scripts": (0, 10, 5, 20)}
		self.assertIsNone(views_tui.handle(self.state, "mouse:wheel-down:3:4"))
		self.assertEqual(self.state.get("scroll", {}), {})
		self.assertEqual(self.state["focus"], 0)
		self.assertEqual(self.state["mode"], "stream")

	def test_a_wheel_notch_after_exit_scrolls_the_finished_console(self):
		# #137: review scrolling must survive the stream mode that stays on
		# after the child exits.
		self.session.chunks.append(
			b"".join(b"line %d\r\n" % index for index in range(40)))
		_draw(self.state)
		self.session.status = stream.EXITED
		info = self.state["stream"]
		last = self.session.screen.total - info["page"]
		self.assertGreater(last, 0)
		self.assertIsNone(info["scroll"])
		self.assertIsNone(views_tui.handle(self.state, "mouse:wheel-up:40:5"))
		self.assertEqual(info["scroll"], last - 1)
		self.assertEqual(self.state["mode"], "stream")

	def test_enter_while_streaming_is_forwarded_and_starts_no_run(self):
		self.assertIsNone(views_tui.handle(self.state, "enter"))
		self.assertEqual(self.session.written, [b"\r"])
		self.assertEqual(self.state["mode"], "stream")


class LauncherPolishTests(unittest.TestCase):
	"""#117 hover, #118 held marker and #119 resize on the launcher frame."""

	def test_a_hovered_row_carries_the_shaded_ground(self):
		cap = _cap()
		state = _state()
		state["items"].append(dict(state["items"][0], id="other",
								   label="other"))
		state["focus"] = 1
		entries = tui_paint._entries(state["items"])[0][1]
		normal, _ = tui_paint._section_rows(state, entries, 24, cap, True)
		state["hover"] = 0
		hovered, _ = tui_paint._section_rows(state, entries, 24, cap, True)
		self.assertNotEqual(normal[0], hovered[0])
		self.assertIn(tui.palette.prefix(bg="bg-stripe", fg="fg", cap=cap),
					  hovered[0])
		self.assertIn("  child", _plain(hovered[0]))
		self.assertIn("> other", _plain(hovered[1]))

	def test_hover_shades_the_row_without_moving_the_marker_or_focus(self):
		state = _state()
		state["focus"] = 0
		state["left_width"] = 20
		state["left_hits"] = {4: 0}
		views_tui._mouse(state, ("move", 3, 4, ()))
		self.assertEqual(state["hover"], 0)
		self.assertEqual(state["focus"], 0)
		views_tui._mouse(state, ("move", 40, 4, ()))
		self.assertIsNone(state["hover"])
		self.assertEqual(state["focus"], 0)

	def test_wheel_scrolls_without_activating(self):
		state = _state()
		state["items"].append(dict(state["items"][0], id="other",
								   label="other"))
		state["left_width"] = 20
		result = views_tui.handle(state, "mouse:wheel-down:3:4")
		self.assertIsNone(result)
		self.assertEqual(state["mode"], "browse")
		self.assertEqual(state["pane"], "left")
		self.assertEqual(state["focus"], 0, "the wheel never selects a row")

	def test_the_held_marker_is_double_only_while_the_right_pane_owns_focus(self):
		cap = _cap()
		state = _state()
		entries = tui_paint._entries(state["items"])[0][1]
		left, _ = tui_paint._section_rows(state, entries, 24, cap, True)
		right, _ = tui_paint._section_rows(state, entries, 24, cap, False)
		self.assertIn("> ", _plain(left[0]))
		self.assertNotIn(">>", _plain(left[0]))
		self.assertIn(">>", _plain(right[0]))

	def test_a_resize_drops_the_live_grid_and_reissues_the_child_resize(self):
		state = _state()
		state["canvas"] = object()
		state["stream"] = {"session": None, "size": (66, 21)}
		screen = FakeScreen(100, 30)
		self.assertFalse(views_tui._resize(state, screen))
		screen._size = (120, 40)
		self.assertTrue(views_tui._resize(state, screen))
		self.assertIsNone(state["canvas"])
		self.assertIsNone(state["stream"]["size"])


def _canvas_text(state):
	canvas = state["canvas"]
	return "\n".join("".join(row) for row in canvas._buffer)


class StreamPanePersistenceTests(unittest.TestCase):
	"""#151: a reused live canvas keeps what the child and the frame painted."""

	def _stream_state(self, session):
		state = _state()
		state["mode"] = "stream"
		state["pane"] = "right"
		state["stream"] = {
			"session": session, "choice": ("run", "script", "child", []),
			"id": "child", "scroll": None, "page": 24, "size": None,
			"dirty": True, "status": None, "painted": None, "cursor": None,
			"frame_key": None, "exit_seen": False}
		return state

	def test_a_frame_with_no_dirty_rows_keeps_the_grid_and_the_frame(self):
		session = RecordedSession()
		session.screen = vtscreen.VTScreen(60, 10)
		session.status = stream.RUNNING
		state = self._stream_state(session)
		screen = FakeScreen(100, 30)
		session.chunks = [b"alpha\r\nbeta\r\n"]
		tui_paint.draw(screen, state, _cap())
		# The child ends: the status changes, but pyte has no new dirty row,
		# so this frame has nothing to blit. It must keep the rows the canvas
		# already holds, and the pane frame painted on the previous frame.
		session.status = stream.EXITED
		session.chunks = []
		tui_paint.draw(screen, state, _cap())
		text = _canvas_text(state)
		for token in ("alpha", "beta", "TERMINAL: child"):
			self.assertIn(token, text)


class StreamDueTests(unittest.TestCase):
	"""due() gates the repaint: an idle pane costs the loop no frame (#143)."""

	def test_an_unchanged_live_pane_is_not_due(self):
		session = mock.Mock(status=stream.RUNNING, pending=False)
		state = {"canvas": object(),
				 "stream": {"dirty": False, "status": stream.RUNNING}}
		self.assertFalse(tui_stream.due(state, session))

	def test_each_change_makes_the_frame_due(self):
		for label, info, canvas, status, pending in (
				("dirty", {"dirty": True}, object(), stream.RUNNING, False),
				("new canvas", {}, None, stream.RUNNING, False),
				("status", {}, object(), stream.EXITED, False),
				("queued output", {}, object(), stream.RUNNING, True)):
			with self.subTest(label):
				state = {"canvas": canvas, "stream": dict(
					{"dirty": False, "status": stream.RUNNING}, **info)}
				session = mock.Mock(status=status, pending=pending)
				self.assertTrue(tui_stream.due(state, session))


class ScrollbackMountTests(unittest.TestCase):
	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		self.previous = config.CONFIG_FILE
		config.CONFIG_FILE = Path(self.folder.name) / "config.ini"
		self.addCleanup(setattr, config, "CONFIG_FILE", self.previous)

	def test_the_options_pane_mounts_the_scrollback_control(self):
		state = {"options": None, "saved": None, "pane": "right",
				 "mode": "options", "right_width": 60, "cap": _cap()}
		rows = tui_options._options_rows(state, 60, _cap())["rows"]
		row = [entry for entry in rows if entry["kind"] == "scrollback"]
		self.assertEqual(len(row), 1)
		self.assertEqual(row[0]["control"].value, 2000)

	def test_saving_the_mounted_control_persists_the_cap(self):
		state = {"options": None, "saved": None, "pane": "right",
				 "mode": "options", "right_width": 60, "cap": _cap()}
		options = tui_options._options_rows(state, 60, _cap())
		state["options"] = options
		row = [entry for entry in options["rows"]
			   if entry["kind"] == "scrollback"][0]
		row["control"].field.begin()
		row["control"].field.value = "5000"
		self.assertTrue(tui_options._options_save(state))
		self.assertEqual(config.get("tui", "scrollback"), "5000")
		self.assertIs(state["saved"], True)

	def test_close_and_revert_only_no_ghost_buttons_and_close_saves(self):
		state = {"options": None, "saved": None, "pane": "right",
				 "mode": "options", "right_width": 60, "cap": _cap()}
		options = tui_options._options_rows(state, 60, _cap())
		state["options"] = options
		body = tui_options._options_rows_body(state, 60, _cap())
		scrollback = options["rows"][3]
		# The scrollback row carries exactly one widget (its field): no second
		# Save/Revert pair can render or swallow a click.
		row = body[3]
		self.assertEqual(len(row["widgets"]), 1)
		self.assertIs(row["widgets"][0][0], scrollback["control"].field)
		actions = options["rows"][-1]
		self.assertEqual([label for label, _ in actions["buttons"]],
						 ["close", "revert"])
		# LEFT on Theme cycles backwards and stays in the pane.
		theme = options["rows"][0]["widget"]
		before = theme.selected()
		tui_options._options_key(state, "left")
		self.assertNotEqual(theme.selected(), before)
		self.assertEqual(state["pane"], "right")
		# LEFT on the scrollback field leaves the pane (never edits).
		options["focus"] = 3
		tui_options._options_key(state, "left")
		self.assertEqual(state["pane"], "left")
		# ESC is a close: it persists and leaves the pane.
		state["pane"] = "right"
		options = tui_options._options_rows(state, 60, _cap())
		state["options"] = options
		options["rows"][4]["widget"].value = True
		tui_options._options_key(state, "esc")
		self.assertEqual(config.get("tui", "print_history"), "1")
		self.assertEqual(state["pane"], "left")


class OptionsEditingTests(unittest.TestCase):
	"""Draft handling in the options pane's value fields (#123, #124)."""

	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		self.previous = config.CONFIG_FILE
		config.CONFIG_FILE = Path(self.folder.name) / "config.ini"
		self.addCleanup(setattr, config, "CONFIG_FILE", self.previous)

	def _history_row(self, state):
		options = state["options"]
		row = [entry for entry in options["rows"]
			   if entry["kind"] == "history"][0]
		options["focus"] = options["rows"].index(row)
		row["selected"] = 1
		return row

	def _state(self):
		state = {"options": None, "saved": None, "pane": "right",
				 "mode": "options", "right_width": 60, "cap": _cap()}
		tui_options._options_rows(state, 60, _cap())
		return state

	def test_type_to_edit_opens_the_limit_field_so_esc_cancels_the_draft(self):
		state = self._state()
		row = self._history_row(state)
		limit = row["limit"]
		tui_options._options_key(state, "x")
		# Typing opened the field: the pane tracks the draft and blinks.
		self.assertTrue(state["options"]["editing"])
		self.assertTrue(limit.editing)
		tui_options._options_key(state, "esc")
		# ESC cancelled the draft in place; it did not save it or close.
		self.assertFalse(state["options"]["editing"])
		self.assertEqual(limit.value, str(HISTORY_LIMIT))
		self.assertEqual(state["pane"], "right")
		# A second ESC is the close, persisting the restored valid value.
		tui_options._options_key(state, "esc")
		self.assertEqual(config.get("tui", "history_limit"),
						 str(HISTORY_LIMIT))
		self.assertEqual(state["pane"], "left")

	def test_tab_on_an_invalid_draft_keeps_the_field_and_focus(self):
		state = self._state()
		row = self._history_row(state)
		limit = row["limit"]
		focus = state["options"]["focus"]
		tui_options._options_key(state, "enter")
		tui_options._options_key(state, "x")
		self.assertTrue(state["options"]["editing"])
		tui_options._options_key(state, "tab")
		# The rejected draft kept the field open and the focus put.
		self.assertTrue(state["options"]["editing"])
		self.assertEqual(state["options"]["focus"], focus)
		self.assertIsNotNone(limit.error)
		tui_options._options_key(state, "backspace")
		tui_options._options_key(state, "tab")
		# A committed draft releases the field and moves the focus.
		self.assertFalse(state["options"]["editing"])
		self.assertEqual(state["options"]["focus"],
						 (focus + 1) % len(state["options"]["rows"]))


if __name__ == "__main__":
	unittest.main()
