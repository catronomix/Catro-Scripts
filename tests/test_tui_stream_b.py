# Stream controller, VT input encoder and scrollback option (stage B)
"""
		EMBEDDED TERMINAL, STAGE B
		===========================
Stage B sits on the stage-A seams: `program.stream.Session` pumps a transport on
a background thread and feeds a `VTScreen`, `tui.vtinput` maps key tokens to
child bytes (with the two local kill chords), and `program.stream_options`
persists the scrollback cap. A fake transport and a fake taskkill runner keep
the tests off a live pty and off the real process tree (issue #112).
"""

import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from support import module_isolation  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

import tui  # noqa: E402
from tui import config  # noqa: E402
from tui import conpty, vtinput  # noqa: E402
from tui.canvas import Canvas  # noqa: E402
from program import stream, stream_options  # noqa: E402


class FakePty:
	"""Recorded transport: replayed chunks out, written bytes/resizes in."""

	def __init__(self, chunks=(), pid=4242):
		self.chunks = list(chunks)
		self.written = []
		self.sizes = []
		self.closed = False
		self.pid = pid

	def pump(self, size=65536):
		return self.chunks.pop(0) if self.chunks else b""

	def write(self, data):
		self.written.append(data)

	def resize(self, columns, lines):
		self.sizes.append((columns, lines))

	def close(self, force=False):
		self.closed = True

	def alive(self):
		return not self.closed


def wait_for(predicate, timeout=2.0):
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return predicate()


def blitted(screen, columns, lines):
	"""The visible grid as one string per row, painted into a scratch Canvas."""
	target = Canvas(columns, lines, stream=_Stream())
	screen.blit(target)
	return target.region(0, 0, columns, lines)[0]


class EncoderTests(unittest.TestCase):
	def test_cursor_and_function_keys_map_to_vt_bytes(self):
		expected = {
			"up": b"\x1b[A", "down": b"\x1b[B", "right": b"\x1b[C",
			"left": b"\x1b[D", "home": b"\x1b[H", "end": b"\x1b[F",
			"pageup": b"\x1b[5~", "pagedown": b"\x1b[6~", "f1": b"\x1bOP",
			"f12": b"\x1b[24~",
		}
		for token, data in expected.items():
			self.assertEqual(vtinput.encode(token), data, token)

	def test_printables_enter_backspace_and_ctrl_bytes(self):
		self.assertEqual(vtinput.encode("a"), b"a")
		self.assertEqual(vtinput.encode("\u00e9"), "\u00e9".encode())
		self.assertEqual(vtinput.encode("enter"), b"\r")
		self.assertEqual(vtinput.encode("backspace"), b"\x7f")
		self.assertEqual(vtinput.encode("ctrl-c"), b"\x03")
		self.assertEqual(vtinput.encode("ctrl-a"), b"\x01")
		self.assertEqual(vtinput.encode("ctrl-z"), b"\x1a")

	def test_both_kill_chords_are_local_and_never_bytes(self):
		for token in ("pause", "ctrl-q"):
			self.assertIs(vtinput.encode(token), vtinput.KILL, token)
		self.assertNotIsInstance(vtinput.KILL, bytes)
		self.assertEqual(vtinput.encode("mouse:down:1:1"), b"")


class SessionTests(unittest.TestCase):
	def test_live_output_reaches_the_screen_and_empty_reads_are_not_eof(self):
		term = FakePty([b"hel", b"lo"])
		session = stream.Session(spawn=lambda *a, **k: term)
		self.assertTrue(session.start(["child"], 8, 1))
		self.assertEqual(session.status, stream.RUNNING)
		deadline = time.monotonic() + 2.0
		text = ""
		while time.monotonic() < deadline:
			session.feed()
			text = blitted(session.screen, 8, 1)
			if text == "hello   ":
				break
			time.sleep(0.01)
		self.assertEqual(text, "hello   ")
		# Chunks exhausted but the child is alive: pywinpty's empty read is not EOF.
		time.sleep(0.05)
		self.assertEqual(session.status, stream.RUNNING)
		term.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.EXITED))

	def test_pending_tracks_output_the_draw_thread_has_not_fed(self):
		term = FakePty([b"hi"])
		session = stream.Session(spawn=lambda *a, **k: term)
		self.assertFalse(session.pending)
		self.assertTrue(session.start(["child"], 8, 1))
		self.assertTrue(wait_for(lambda: session.pending))
		session.feed()
		self.assertFalse(session.pending)
		term.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.EXITED))

	def test_a_start_failure_exposes_status_and_message(self):
		def broken(*args, **kwargs):
			raise conpty.TransportError("no pty here")
		session = stream.Session(spawn=broken)
		self.assertFalse(session.start(["child"]))
		self.assertEqual(session.status, stream.START_FAILED)
		self.assertIn("no pty", session.error)

	def test_exit_without_output_is_reported_as_a_failed_start(self):
		term = FakePty([])
		session = stream.Session(spawn=lambda *a, **k: term)
		session.start(["missing"], 8, 1)
		term.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.START_FAILED))
		self.assertIn("without producing output", session.error)

	def test_write_and_resize_are_forwarded_only_while_running(self):
		term = FakePty([b"x"])
		session = stream.Session(spawn=lambda *a, **k: term)
		session.start(["child"], 8, 1)
		self.assertTrue(session.write(b"q"))
		self.assertTrue(session.resize(100, 30))
		self.assertEqual(term.written, [b"q"])
		self.assertEqual(term.sizes, [(100, 30)])
		term.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.EXITED))
		self.assertFalse(session.write(b"q"))

	def test_a_write_that_loses_the_child_race_returns_false_instead_of_raising(self):
		class Vanishing(FakePty):
			def write(self, data):
				raise EOFError("Pty is closed")

		term = Vanishing([b"x"])
		session = stream.Session(spawn=lambda *a, **k: term)
		session.start(["child"], 8, 1)
		self.assertFalse(session.write(b"q"))
		self.assertEqual(session.status, stream.EXITED)
		self.assertFalse(session.write(b"held key"))

	def test_write_rejects_non_bytes_instead_of_stringifying_the_sentinel(self):
		term = FakePty([b"x"])
		session = stream.Session(spawn=lambda *a, **k: term)
		session.start(["child"], 8, 1)
		with self.assertRaises(TypeError):
			session.write(vtinput.KILL)
		with self.assertRaises(TypeError):
			session.write("q")
		self.assertEqual(term.written, [])

	def test_a_restart_starts_from_a_clean_queue_error_and_thread(self):
		def broken(*args, **kwargs):
			raise conpty.TransportError("boom")
		session = stream.Session(spawn=broken)
		self.assertFalse(session.start(["one"]))
		self.assertIn("boom", session.error)

		first = FakePty([b"OLD"])
		session._spawn = lambda *a, **k: first
		self.assertTrue(session.start(["two"], 3, 1))
		self.assertIsNone(session.error)
		first.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.EXITED))

		second = FakePty([])
		session._spawn = lambda *a, **k: second
		self.assertTrue(session.start(["three"], 3, 1))
		self.assertEqual(session.feed(), 0)
		self.assertEqual(blitted(session.screen, 3, 1), "   ")
		self.assertEqual(session.status, stream.RUNNING)
		second.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.START_FAILED))

	def test_a_failed_restart_does_not_keep_the_old_screen_or_transport(self):
		first = FakePty([b"OLD"])
		session = stream.Session(spawn=lambda *a, **k: first)
		self.assertTrue(session.start(["one"], 8, 1))
		first.closed = True
		self.assertTrue(wait_for(lambda: session.status == stream.EXITED))
		old_screen = session.screen

		def broken(*args, **kwargs):
			raise conpty.TransportError("boom")
		session._spawn = broken
		self.assertFalse(session.start(["two"], 8, 1))
		self.assertIsNone(session.screen)
		self.assertIsNone(session._term)
		self.assertTrue(first.closed)
		self.assertIsNot(session.screen, old_screen)

	def test_the_queue_drops_the_oldest_chunk_instead_of_growing(self):
		session = stream.Session(spawn=lambda *a, **k: FakePty(), queue_max=2)
		session._enqueue(b"a")
		session._enqueue(b"b")
		session._enqueue(b"c")
		self.assertEqual(session.poll(), b"b")
		self.assertEqual(session.poll(), b"c")
		self.assertIsNone(session.poll())
		self.assertEqual(session.dropped, 1)

	def test_close_returns_before_the_transport_finishes_closing(self):
		class SlowClose(FakePty):
			def close(self, force=False):
				time.sleep(0.3)
				super().close(force)

		term = SlowClose([b"x"])
		session = stream.Session(spawn=lambda *a, **k: term)
		session.start(["child"], 8, 1)
		started = time.monotonic()
		session.close()
		elapsed = time.monotonic() - started
		self.assertLess(elapsed, 0.2)
		self.assertTrue(wait_for(lambda: session._closer is not None
								 and not session._closer.is_alive()))
		self.assertTrue(term.closed)

	def test_kill_tree_escalates_taskkill_to_force_and_closes(self):
		term = FakePty([b"running"])
		commands = []

		def runner(command, **kwargs):
			commands.append(command)
			if "/F" in command:
				term.closed = True
		session = stream.Session(spawn=lambda *a, **k: term, runner=runner,
								 grace=0.02)
		session.start(["child"], 8, 1)
		session.kill_tree(wait=True)
		self.assertEqual(commands, [
			["taskkill", "/PID", "4242", "/T"],
			["taskkill", "/PID", "4242", "/T", "/F"],
		])
		self.assertEqual(session.status, stream.KILLED)
		self.assertTrue(term.closed)


class ScrollbackOptionTests(unittest.TestCase):
	def setUp(self):
		self.folder = tempfile.TemporaryDirectory()
		self.addCleanup(self.folder.cleanup)
		self.file = Path(self.folder.name) / "config.ini"
		self.previous = config.CONFIG_FILE
		config.CONFIG_FILE = self.file
		self.addCleanup(setattr, config, "CONFIG_FILE", self.previous)

	def test_the_default_is_two_thousand_lines(self):
		self.assertEqual(stream_options.scrollback(), 2000)
		self.assertEqual(stream_options.ScrollbackControl().value, 2000)

	def test_editing_and_save_persists_then_revert_reloads(self):
		control = stream_options.ScrollbackControl()
		for token in ("5", "0", "0", "0"):
			control.key(token)
		control.key("enter")          # commit the draft
		self.assertTrue(control.save())
		self.assertEqual(config.get("tui", "scrollback"), "5000")
		self.assertEqual(stream_options.scrollback(), 5000)

		control.field.value = "7777"
		control.revert()
		self.assertEqual(control.value, 5000)
		self.assertEqual(config.get("tui", "scrollback"), "5000")
		# The cancel target moved with the revert: a later Esc restores 5000,
		# not the stale draft editing began from.
		self.assertEqual(control.field._original, "5000")

	def test_an_out_of_range_value_is_not_saved(self):
		control = stream_options.ScrollbackControl()
		control.field.begin()
		control.field.value = "9"
		self.assertFalse(control.save())
		self.assertFalse(self.file.exists())

	def test_a_direct_save_without_editing_still_validates(self):
		# commit() returns True for a field that was never being edited, so
		# save() used to persist "9"/"abc" straight to config.ini.
		for value in ("9", "abc"):
			control = stream_options.ScrollbackControl(value=value)
			self.assertFalse(control.save(), value)
		self.assertFalse(self.file.exists())

	def test_the_control_is_a_label_and_field_without_buttons(self):
		control = stream_options.ScrollbackControl(value=4000)
		self.assertFalse(hasattr(control, "buttons"))
		self.assertEqual(control.field.value, "4000")


class _Stream:
	def isatty(self):
		return True

	def fileno(self):
		raise OSError("fake stream has no descriptor")

	def write(self, text):
		return len(text)

	def flush(self):
		pass


if __name__ == "__main__":
	unittest.main()
