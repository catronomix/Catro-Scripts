# Key decoding and raw-mode tests
"""
		KEYBOARD TOKENS AND RAW MODE
		=============================
Token decoding is pure (`decode_key`), escape handling is driven with a pretend
stream, and termios is replaced by a fake module so the restore path can be
checked without a terminal. A child process proves `import tui` never pulls in
termios/msvcrt/curses.
"""

import io
import os
import queue
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from tui import keys  # noqa: E402  (import after sys.path setup)


class FakeStream:
	"""Text stream with optional content and an optional file descriptor."""

	def __init__(self, text="", tty=True, fd=None):
		self._buffer = io.StringIO(text)
		self._tty = tty
		self._fd = fd

	def read(self, size=1):
		return self._buffer.read(size)

	def isatty(self):
		return self._tty

	def fileno(self):
		if self._fd is None:
			raise io.UnsupportedOperation("no descriptor")
		return self._fd


class DecodeTests(unittest.TestCase):
	def test_cursor_and_function_keys(self):
		cases = {
			"\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left",
			"\x1bOA": "up", "\x1bOB": "down", "\x1b[H": "home", "\x1b[F": "end",
			"\x1b[1~": "home", "\x1b[4~": "end", "\x1b[5~": "pageup",
			"\x1b[6~": "pagedown", "\x1b[3~": "delete",
		}
		for raw, token in cases.items():
			with self.subTest(raw=raw):
				self.assertEqual(keys.decode_key(raw), token)

	def test_simple_tokens(self):
		cases = {"\r": "enter", "\n": "enter", "\t": "tab", " ": "space",
				 "\x7f": "backspace", "\x08": "backspace", "\x1b": "esc"}
		for raw, token in cases.items():
			with self.subTest(raw=raw):
				self.assertEqual(keys.decode_key(raw), token)

	def test_control_keys(self):
		self.assertEqual(keys.decode_key("\x01"), "ctrl-a")
		self.assertEqual(keys.decode_key("\x03"), "ctrl-c")
		self.assertEqual(keys.decode_key("\x1a"), "ctrl-z")

	def test_printable_characters_pass_through(self):
		self.assertEqual(keys.decode_key("q"), "q")
		self.assertEqual(keys.decode_key("\u00e9"), "\u00e9")

	def test_empty_input_is_none(self):
		self.assertIsNone(keys.decode_key(""))


class EscapeSequenceTests(unittest.TestCase):
	def read(self, text, timeout=None):
		return keys._read_key_stream(FakeStream(text), timeout)

	def test_arrow_key_is_one_token(self):
		self.assertEqual(self.read("\x1b[A"), "up")

	def test_bare_escape_is_esc(self):
		self.assertEqual(self.read("\x1b"), "esc")

	def test_pageup_with_digits_is_one_token(self):
		self.assertEqual(self.read("\x1b[5~rest"), "pageup")

	def test_unknown_sequence_is_esc(self):
		self.assertEqual(self.read("\x1b[99z"), "esc")

	def test_ordinary_key_is_decoded(self):
		self.assertEqual(self.read("x"), "x")

	def test_eof_is_none(self):
		self.assertIsNone(self.read(""))

	def test_timeout_returns_none(self):
		read_fd, write_fd = os.pipe()
		try:
			stream = FakeStream(fd=read_fd)
			self.assertIsNone(self.read_with_stream(stream, 0.01))
		finally:
			os.close(read_fd)
			os.close(write_fd)

	def test_blocking_read_passes_none_to_select(self):
		# None means "wait forever" to select(); 0 would poll and make a
		# blocking read return immediately (the pager flashes each page).
		read_fd, write_fd = os.pipe()
		seen = []
		try:
			stream = FakeStream(fd=read_fd)

			def fake_select(readers, writers, errors, timeout):
				seen.append(timeout)
				return ([], [], [])

			with mock.patch("select.select", fake_select):
				self.assertFalse(keys._wait(stream, None))
			self.assertEqual(seen, [None])
		finally:
			os.close(read_fd)
			os.close(write_fd)

	def read_with_stream(self, stream, timeout):
		return keys._read_key_stream(stream, timeout)


@unittest.skipIf(os.name == "nt",
				 "select() only accepts sockets on Windows; pipes are POSIX")
class BufferedDescriptorTests(unittest.TestCase):
	"""A cursor sequence that arrives in one flush must stay one token.

	Regression: the first read used the text layer, which prefetches, while the
	readiness check looks at the descriptor. The whole `ESC [ 6 ~` ended up in
	the text buffer, the descriptor looked empty, and a real terminal decoded
	pagedown as a bare ESC - so the pager closed on the first key press.
	"""

	def test_pagedown_in_one_flush_is_one_token(self):
		read_fd, write_fd = os.pipe()
		try:
			os.write(write_fd, b"\x1b[6~")
			stream = io.TextIOWrapper(
				io.BufferedReader(io.FileIO(read_fd, "rb", closefd=False)))
			self.assertEqual(keys._read_key_stream(stream, 0.5), "pagedown")
		finally:
			os.close(read_fd)
			os.close(write_fd)

	def test_a_printable_key_still_decodes(self):
		read_fd, write_fd = os.pipe()
		try:
			os.write(write_fd, b"q")
			stream = io.TextIOWrapper(
				io.BufferedReader(io.FileIO(read_fd, "rb", closefd=False)))
			self.assertEqual(keys._read_key_stream(stream, 0.5), "q")
		finally:
			os.close(read_fd)
			os.close(write_fd)


class RawModeTests(unittest.TestCase):
	class FakeTermios:
		TCSADRAIN = "drain"

		def __init__(self):
			self.settings = object()
			self.restored = None

		def tcgetattr(self, fd):
			self.settings = ("saved", fd)
			return self.settings

		def tcsetattr(self, fd, when, settings):
			self.restored = (fd, when, settings)

	class FakeTty:
		def __init__(self):
			self.calls = []

		def setcbreak(self, fd):
			self.calls.append(fd)

	def run_raw(self, body):
		fake_termios, fake_tty = self.FakeTermios(), self.FakeTty()
		stream = FakeStream(tty=True, fd=7)
		with mock.patch.dict(sys.modules, {"termios": fake_termios, "tty": fake_tty}), \
				mock.patch.object(keys, "os", SimpleNamespace(name="posix")):
			body(keys.raw_mode(stream))
		return fake_termios, fake_tty

	def test_cbreak_is_set_and_restored(self):
		fake_termios, fake_tty = self.run_raw(self._enter)
		self.assertEqual(fake_tty.calls, [7])
		self.assertEqual(fake_termios.restored, (7, "drain", ("saved", 7)))

	def test_restore_happens_on_exception(self):
		fake_termios, _ = self.run_raw(self._raise)
		self.assertEqual(fake_termios.restored, (7, "drain", ("saved", 7)))

	def _enter(self, manager):
		with manager:
			pass

	def _raise(self, manager):
		with self.assertRaises(RuntimeError):
			with manager:
				raise RuntimeError("boom")

	def test_off_a_tty_nothing_changes(self):
		stream = FakeStream(tty=False)
		with mock.patch.dict(sys.modules, {"termios": None, "tty": None}):
			with keys.raw_mode(stream) as entered:
				self.assertIs(entered, stream)


class KeyReaderTests(unittest.TestCase):
	def test_queue_and_wait(self):
		feed = queue.Queue()

		def fake_reader():
			try:
				return feed.get(timeout=0.05)
			except queue.Empty:
				return None

		reader = keys.KeyReader(reader=fake_reader).start()
		try:
			feed.put("up")
			feed.put("down")
			self.assertEqual(reader.wait(2.0), "up")
			self.assertEqual(reader.poll(), "down")
			self.assertIsNone(reader.poll())
			self.assertIsNone(reader.wait(0.05))
		finally:
			reader.stop()

	def test_stop_is_idempotent(self):
		reader = keys.KeyReader(reader=lambda: None)
		reader.start()
		reader.stop()
		reader.stop()


class DrainTests(unittest.TestCase):
	def drain(self, tokens, first=None, **kwargs):
		pending = list(tokens)
		return keys.drain(lambda: pending.pop(0) if pending else None,
						  first, **kwargs)

	def test_a_single_tap_moves_exactly_one(self):
		self.assertEqual(self.drain(["down"]), ["down"])

	def test_a_burst_of_repeats_collapses_to_the_latest_step_per_axis(self):
		drained = self.drain(["down"] * 12)
		self.assertEqual(drained, ["down"])

	def test_alternating_axes_are_not_collapsed(self):
		drained = self.drain(["down", "left", "down", "left"])
		self.assertEqual(set(drained), {"down", "left"})

	def test_non_movement_tokens_survive_in_order(self):
		drained = self.drain(["down", "enter", "down"])
		self.assertEqual(drained, ["enter", "down"])

	def test_pointer_motion_collapses_to_the_latest_position(self):
		drained = self.drain(["mouse:move:1:1", "mouse:move:2:2",
							  "mouse:move:3:3"])
		self.assertEqual(drained, ["mouse:move:3:3"])
		# A click is not motion, so it keeps its place next to the last move.
		drained = self.drain(["mouse:move:1:1", "mouse:press:1:1",
							  "mouse:move:2:2"])
		self.assertEqual(drained, ["mouse:press:1:1", "mouse:move:2:2"])

	def test_a_reader_that_never_empties_is_bounded(self):
		self.assertEqual(len(keys.drain(lambda: "x", max_reads=3)), 3)

	def test_a_ten_second_hold_clears_in_one_batch(self):
		# ~300 console repeats are what a ten-second hold queued on this host;
		# a page-turn key is not a movement token, so its group must be declared
		# or the whole burst replays one per frame after the key is released.
		groups = {"pagedown": "page", "space": "page"}
		drained = self.drain(["pagedown"] * 310, groups=groups)
		self.assertEqual(drained, ["pagedown"])
		self.assertEqual(self.drain(["space"], groups=groups), ["space"])


class WindowsKeyTests(unittest.TestCase):
	"""The Windows path, driven by a fake `msvcrt` in `sys.modules`."""

	class FakeMsvcrt:
		"""Only the two calls `_read_key_windows` makes, fed from a byte list."""

		def __init__(self, *bytes_):
			self._bytes = list(bytes_)

		def kbhit(self):
			return bool(self._bytes)

		def getch(self):
			return self._bytes.pop(0)

	def read(self, *bytes_, timeout=0.2):
		with mock.patch.dict(sys.modules,
							 {"msvcrt": self.FakeMsvcrt(*bytes_)}), \
				mock.patch.object(keys, "os", SimpleNamespace(name="nt")):
			return keys.read_key(timeout=timeout)

	def test_windows_vt_arrows_decode_as_up(self):
		# Once ENABLE_VIRTUAL_TERMINAL_INPUT is on, the console sends the
		# escape sequence, not the old 0x00/0xe0 scan code; decoding it byte
		# by byte used to yield esc, then "[", then "A".
		self.assertEqual(self.read(b"\x1b", b"[", b"A"), "up")

	def test_windows_two_byte_arrows_still_decode(self):
		self.assertEqual(self.read(b"\x00", b"H"), "up")
		self.assertEqual(self.read(b"\xe0", b"P"), "down")

	def test_windows_pause_scan_code_is_a_token(self):
		# Pause used to fall through the table and be dropped, so the force-exit
		# chord could never be pressed. It is the same scan code with or without
		# Ctrl; Ctrl-Break is a console control event and never arrives here.
		self.assertEqual(self.read(b"\x00", b"E"), "pause")

	def test_windows_pause_under_vt_input_is_the_sub_byte(self):
		# With ENABLE_VIRTUAL_TERMINAL_INPUT the console's key table emits Pause
		# as SUB (0x1a); decoding it as ctrl-z forwarded it to the child, so the
		# chord never fired while streaming (#144).
		with mock.patch.object(keys.mouse, "_windows_input", ("handle", 0)):
			self.assertEqual(self.read(b"\x1a"), "pause")

	def test_windows_ctrl_z_stays_ctrl_z_without_vt_input(self):
		with mock.patch.object(keys.mouse, "_windows_input", None):
			self.assertEqual(self.read(b"\x1a"), "ctrl-z")

	def test_windows_vt_digits_reach_the_same_table(self):
		self.assertEqual(self.read(b"\x1b", b"[", b"6", b"~"), "pagedown")

	def test_windows_lone_escape_stays_esc(self):
		self.assertEqual(self.read(b"\x1b"), "esc")

	def test_unmapped_special_is_dropped_not_none(self):
		# An unmapped scan code used to return None, which the pager read as
		# EOF and left. It must be swallowed so the next real key arrives.
		self.assertEqual(self.read(b"\x00", b"!", b"\xe0", b"P"), "down")

	def test_unmapped_special_times_out_as_none(self):
		self.assertIsNone(self.read(b"\x00", b"!", timeout=0.01))


class ImportSafetyTests(unittest.TestCase):
	def test_no_platform_module_is_imported(self):
		code = ("import sys, tui; from tui import keys; "
				"print('termios' in sys.modules, 'msvcrt' in sys.modules, "
				"'curses' in sys.modules, 'tty' in sys.modules)")
		with tempfile.TemporaryDirectory() as td:
			env = dict(os.environ, PYTHONPYCACHEPREFIX=td)
			proc = subprocess.run([sys.executable, "-c", code], cwd=str(REPO), env=env,
								  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
								  stderr=subprocess.PIPE, timeout=60)
		self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
		self.assertEqual(proc.stdout.decode("utf-8").strip(), "False False False False")


if __name__ == "__main__":
	unittest.main()
