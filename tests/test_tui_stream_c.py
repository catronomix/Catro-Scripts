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
from program import stream, tui_options, tui_stream  # noqa: E402
from tui import config, vtscreen, vtinput  # noqa: E402
from tui.canvas import Canvas  # noqa: E402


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
		self.text = []

	def size(self):
		return self._size

	def write(self, text):
		self.text.append(text)

	def flush(self):
		pass


def _cap():
	return tui.Capabilities(level="16", unicode=True, width=100,
						   isatty=True, plain=False, reason="test")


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
		self.assertEqual(session.sizes[0], (58, 17))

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

	def test_paint_feeds_and_propagates_pane_resizes(self):
		self.session.chunks.append(b"hello")
		_draw(self.state)
		self.assertEqual(self.session.sizes[-1], (66, 21))
		_draw(self.state)
		self.assertEqual(self.session.sizes[-1], (66, 21))
		self.assertEqual(len(self.session.sizes), 2)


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


if __name__ == "__main__":
	unittest.main()
