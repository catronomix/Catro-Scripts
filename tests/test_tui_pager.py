# Pager tests
"""
			PAGED OUTPUT
			=============
`page()` must dump everything unchanged off a tty and page in place on one. The
key read is a *blocking* read: a polling select would return None immediately,
advance the offset and flash every page past the reader. These tests drive the
real read path over a pipe and record what `select()` was asked for, with a fake
select that blocks until the feeder writes (so the test stays portable: real
select() cannot wait on a pipe on Windows).

The raw-mode lifecycle is unit-tested with a recording context manager and fake
key tokens; a real POSIX terminal smoke (actual cbreak settings restored) is
still owed and cannot run on this Windows host.
"""

import contextlib
import io
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from tui import canvas, keys, pager  # noqa: E402  (import after sys.path setup)


class FakeStream:
	"""Text stream with a tty flag and no file descriptor."""

	def __init__(self, tty=True):
		self._buffer = io.StringIO()
		self._tty = tty
		self.encoding = "utf-8"

	def write(self, text):
		return self._buffer.write(text)

	def flush(self):
		pass

	def getvalue(self):
		return self._buffer.getvalue()

	def isatty(self):
		return self._tty

	def fileno(self):
		raise io.UnsupportedOperation("no descriptor")


class PipeStream:
	"""stdin replacement that reads bytes from a real pipe descriptor."""

	def __init__(self, fd):
		self._fd = fd
		self.encoding = "utf-8"

	def read(self, size=1):
		return os.read(self._fd, size).decode("utf-8")

	def isatty(self):
		return True

	def fileno(self):
		return self._fd


class PagerTests(unittest.TestCase):
	def feed(self, chars, delay=0.05):
		"""Write `chars` to a pipe, one at a time, and signal readiness."""
		read_fd, write_fd = os.pipe()
		ready = threading.Event()

		def writer():
			for char in chars:
				time.sleep(delay)
				os.write(write_fd, char.encode("utf-8"))
				ready.set()

		thread = threading.Thread(target=writer)
		thread.start()
		return read_fd, write_fd, ready, thread

	def run_page(self, lines, chars, page_size=2):
		read_fd, write_fd, ready, thread = self.feed(chars)
		stream = FakeStream(tty=True)
		timeouts = []
		posix = mock.Mock(name="os")
		posix.name = "posix"
		# `read_key` now takes bytes from the descriptor itself (a buffered
		# text read used to hide a whole cursor sequence from select()), so the
		# pretend `os` has to keep a working read().
		posix.read = os.read

		def fake_select(readers, writers, errors, timeout):
			timeouts.append(timeout)
			if timeout is not None:
				return ([], [], [])
			# A blocking read: wait for the feeder, like select() would.
			ready.wait(5.0)
			ready.clear()
			return (list(readers), [], [])

		try:
			with mock.patch("select.select", fake_select), \
					mock.patch.object(keys, "os", posix), \
					mock.patch.object(keys, "raw_mode", contextlib.nullcontext), \
					mock.patch.object(sys, "stdin", PipeStream(read_fd)):
				pager.page(lines, page_size=page_size, stream=stream)
		finally:
			thread.join(5.0)
			os.close(read_fd)
			os.close(write_fd)
		return stream.getvalue(), timeouts

	def test_non_tty_prints_every_line_unchanged(self):
		stream = FakeStream(tty=False)
		pager.page(["one", "two", "three"], page_size=1, stream=stream)
		self.assertEqual(stream.getvalue(), "one\ntwo\nthree\n")
		self.assertNotIn("\033", stream.getvalue())

	def test_blocking_mode_can_read_every_page(self):
		"""Two spaces then q: all three pages show and idle reads block."""
		lines = ["line-{}".format(index) for index in range(6)]
		out, timeouts = self.run_page(lines, (" ", " ", "q"))
		for line in lines:
			self.assertIn(line, out, "page never showed {!r}".format(line))
		self.assertTrue(timeouts, "the reader never reached select()")
		# The next page waits with select(None); only the backlog check that
		# follows a delivered key may poll with 0, so an idle pager still
		# blocks instead of spinning and flashing every page.
		self.assertIsNone(timeouts[0], "the first read must block")
		for previous, timeout in zip(timeouts, timeouts[1:]):
			if timeout == 0:
				self.assertIsNone(previous, "polled while idle")

	def test_exit_key_stops_early(self):
		lines = ["line-{}".format(index) for index in range(10)]
		out, _ = self.run_page(lines, ("q",))
		self.assertIn("line-0\n", out)
		self.assertNotIn("line-8", out)

	def test_eof_exits_instead_of_raising(self):
		"""A None first key (EOF/non-tty stdin) must exit, not IndexError."""
		read_fd, write_fd = os.pipe()
		os.close(write_fd)  # EOF: the next read returns b"" and read_key None.
		stream = FakeStream(tty=True)
		posix = mock.Mock(name="os")
		posix.name = "posix"
		posix.read = os.read

		def fake_select(readers, writers, errors, timeout):
			return (list(readers), [], [])

		try:
			with mock.patch("select.select", fake_select), \
					mock.patch.object(keys, "os", posix), \
					mock.patch.object(keys, "raw_mode", contextlib.nullcontext), \
					mock.patch.object(sys, "stdin", PipeStream(read_fd)):
				pager.page(["a", "b", "c"], page_size=2, stream=stream)
		finally:
			os.close(read_fd)
		out = stream.getvalue()
		self.assertIn("a\n", out)
		self.assertNotIn("c", out)


class RawModeLifecycleTests(unittest.TestCase):
	"""The interactive loop owns raw mode and always hands the terminal back."""

	def run_with_tokens(self, tokens, lines=None, page_size=2):
		events = []

		class RecordingRawMode:
			def __enter__(self):
				events.append("enter")

			def __exit__(self, *exc_info):
				events.append("exit")
				return False

		def reader(*_args, **kwargs):
			# A real `read_key(timeout=0)` never blocks and reports None when
			# nothing arrived since the last frame; only the blocking call
			# takes the next scripted token, so each one lands in its own frame.
			if kwargs.get("timeout") == 0:
				return None
			return tokens.pop(0) if tokens else None

		stream = FakeStream(tty=True)
		with mock.patch.object(keys, "raw_mode", RecordingRawMode), \
				mock.patch.object(keys, "read_key", reader):
			pager.page(lines or ["a", "b", "c"], page_size=page_size,
					   stream=stream)
		return stream.getvalue(), events

	def test_page_enters_raw_mode_and_restores_it(self):
		out, events = self.run_with_tokens(["q"])
		self.assertEqual(events, ["enter", "exit"])
		self.assertIn("a\n", out)

	def test_key_tokens_move_a_page_forward_and_back(self):
		lines = ["line-{}".format(index) for index in range(5)]
		out, events = self.run_with_tokens(["pagedown", "pageup", "q"],
										   lines=lines)
		self.assertEqual(events, ["enter", "exit"])
		# Forward reached the second page, back returned to the first.
		self.assertIn("line-2\n", out)
		self.assertEqual(out.count("line-0\n"), 2, "pageup did not go back")
		self.assertEqual(out.count("line-2\n"), 1, "pagedown did not advance")

	def test_the_page_size_follows_the_canvas_terminal_size_seam(self):
		lines = ["line-{}".format(index) for index in range(4)]
		stream = FakeStream(tty=True)
		with mock.patch.object(canvas, "terminal_size",
							   lambda stream=None: (10, 3)), \
				mock.patch.object(keys, "raw_mode", contextlib.nullcontext), \
				mock.patch.object(keys, "read_key", lambda *_a, **_k: "q"):
			pager.page(lines, stream=stream)
		out = stream.getvalue()
		self.assertIn("line-1", out)
		self.assertNotIn("line-2", out)  # 3 lines - 1 prompt = a 2-line page

	def test_raw_mode_is_restored_when_a_read_fails(self):
		events = []

		class RecordingRawMode:
			def __enter__(self):
				events.append("enter")

			def __exit__(self, *exc_info):
				events.append("exit")
				return False

		with mock.patch.object(keys, "raw_mode", RecordingRawMode), \
				mock.patch.object(keys, "read_key",
								  mock.Mock(side_effect=RuntimeError("gone"))):
			with self.assertRaises(RuntimeError):
				pager.page(["a", "b"], page_size=2, stream=FakeStream(tty=True))
		self.assertEqual(events, ["enter", "exit"], "raw mode was not restored")


if __name__ == "__main__":
	unittest.main()
