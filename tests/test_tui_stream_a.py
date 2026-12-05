# PTY transport seam and pyte screen adapter (stage A)
"""
		EMBEDDED TERMINAL, STAGE A
		===========================
The pane stack is split in two seams: `tui.conpty` owns the child on a
pseudo-terminal, `tui.vtscreen` owns the cell model and the blit into a host
`Canvas`. These tests use a fake transport that replays recorded bytes, so no
live pty handle is ever created; the adapter is then checked against canned VT
output, including the alternate buffer pyte does not implement (issue #112).
"""

import builtins
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from support import module_isolation  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

from tui import conpty  # noqa: E402
from tui import vtscreen  # noqa: E402
from tui.canvas import Canvas  # noqa: E402


class FakeStream(io.StringIO):
	def isatty(self):
		return True

	def fileno(self):
		raise io.UnsupportedOperation("fake stream has no file descriptor")


class FakePty:
	"""Recorded transport: replayed chunks out, written bytes/resizes in."""

	def __init__(self, chunks=()):
		self.chunks = list(chunks)
		self.written = []
		self.sizes = []
		self.closed = False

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


def canvas(columns, lines):
	return Canvas(columns, lines, stream=FakeStream())


def drain(term, screen):
	while True:
		chunk = term.pump()
		if not chunk:
			return
		screen.feed(chunk)


class TransportTests(unittest.TestCase):
	def test_a_missing_wheel_surfaces_as_one_transport_error(self):
		real_import = builtins.__import__

		def guarded(name, *args, **kwargs):
			if name == "winpty":
				raise ImportError("simulated missing wheel")
			return real_import(name, *args, **kwargs)

		with mock.patch.object(conpty, "_WINDOWS", True), \
				mock.patch("builtins.__import__", guarded):
			with self.assertRaises(conpty.TransportError):
				conpty.spawn(["catro-scripts", "help"])

	def test_a_string_command_is_split_not_iterated(self):
		with mock.patch.object(conpty, "_WINDOWS", True), \
				mock.patch.object(conpty, "_spawn_winpty") as started:
			conpty.spawn("catro-scripts help")
		self.assertEqual(started.call_args[0][0], ["catro-scripts", "help"])

	def test_a_winpty_write_after_exit_is_false_not_an_exception(self):
		for error in (EOFError("Pty is closed"), OSError("bad fd")):
			process = mock.Mock()
			process.write.side_effect = error
			handle = conpty._WinPty(process)
			self.assertFalse(handle.write(b"q"), type(error).__name__)


class InertImportTests(unittest.TestCase):
	def test_importing_tui_loads_neither_optional_wheel(self):
		code = ("import sys, tui\n"
				"loaded = sorted({'pyte', 'winpty'} & set(sys.modules))\n"
				"assert not loaded, loaded\n")
		done = subprocess.run([sys.executable, "-c", code], cwd=str(REPO),
							  capture_output=True, text=True)
		self.assertEqual(done.returncode, 0, done.stderr)


class VTScreenTests(unittest.TestCase):
	def test_a_canned_transcript_blits_into_the_canvas_region(self):
		screen = vtscreen.VTScreen(20, 4)
		screen.feed(b"\x1b[32mboot\x1b[0m\r\nok 100%\r"
					b"progress 10%\rprogress 100%")
		target = canvas(20, 4)
		screen.blit(target)
		self.assertEqual(target.region(0, 0, 20, 4), [
			"boot                ",
			"progress 100%       ",
			"                    ",
			"                    ",
		])
		self.assertEqual(target.region(1, 0, 2, 1), ["oo"])
		self.assertEqual(target._colors[0][0], "\033[32m")

	def test_blit_is_clipped_to_the_target_region(self):
		screen = vtscreen.VTScreen(10, 3)
		screen.feed(b"abcdefghij\r\nklm")
		target = canvas(6, 2)
		screen.blit(target, x=4, y=1)
		self.assertEqual(target.region(0, 0, 6, 2), [
			"      ",
			"    ab",
		])

	def test_a_dirty_row_blit_repaints_only_that_row(self):
		screen = vtscreen.VTScreen(6, 2)
		screen.feed(b"aaaaaa\r\nbbbbbb")
		target = canvas(6, 2)
		screen.blit(target)
		# The first frame consumed every row, so a stale dirty set would make
		# the `only` argument indistinguishable from a full repaint. Clear it
		# and scribble over the row the child will not touch: a blit that
		# ignores `only` repaints that row from pyte, while a dirty-only blit
		# leaves the scribble in place.
		screen.screen.dirty.clear()
		for column in range(6):
			target.draw_char(column, 0, "Z")
		screen.feed(b"\r\x1b[2Kcccccc")
		screen.blit(target, only=set(screen.screen.dirty))
		self.assertEqual(target.region(0, 0, 6, 2), ["ZZZZZZ", "cccccc"])
		self.assertEqual(screen.total, len(screen.lines()))

	def test_truecolor_and_reverse_map_to_the_canvas_sgr(self):
		screen = vtscreen.VTScreen(12, 2)
		screen.feed(b"\x1b[38;5;196mX\x1b[0m \x1b[7mR\x1b[0m")
		target = canvas(12, 2)
		screen.blit(target)
		self.assertEqual(target._colors[0][0], "\033[38;2;255;0;0m")
		self.assertEqual(target._colors[0][1], None)
		self.assertEqual(target._colors[0][2], "\033[7m")

	def test_truecolor_cells_degrade_to_256_and_16_on_request(self):
		screen = vtscreen.VTScreen(4, 1)
		screen.feed(b"\x1b[38;5;196mX\x1b[0m")
		for level, expected in (("256", "\033[38;5;9m"), ("16", "\033[91m")):
			with self.subTest(level=level):
				target = canvas(4, 1)
				screen.blit(target, level=level)
				self.assertEqual(target._colors[0][0], expected)
		plain = canvas(4, 1)
		screen.blit(plain, level="none")
		self.assertIsNone(plain._colors[0][0])

	def test_mouse_reporting_and_sgr_encoding_are_read_from_the_child_modes(self):
		screen = vtscreen.VTScreen(10, 2)
		self.assertFalse(screen.mouse_reporting)
		screen.feed(b"\x1b[?1000h\x1b[?1006h")
		self.assertTrue(screen.mouse_reporting)
		self.assertTrue(screen.mouse_sgr)
		screen.feed(b"\x1b[?1006l")
		self.assertTrue(screen.mouse_reporting)
		self.assertFalse(screen.mouse_sgr)
		screen.feed(b"\x1b[?1000l")
		self.assertFalse(screen.mouse_reporting)

	def test_the_alternate_buffer_swaps_and_restores(self):
		screen = vtscreen.VTScreen(10, 2)
		screen.feed(b"main")
		screen.feed(b"\x1b[?1049h\x1b[2J\x1b[Halt")
		self.assertTrue(screen.alt)
		alt = canvas(10, 2)
		screen.blit(alt)
		self.assertEqual(alt.region(0, 0, 10, 1), ["alt       "])
		screen.feed(b"\x1b[?1049l")
		self.assertFalse(screen.alt)
		restored = canvas(10, 2)
		screen.blit(restored)
		self.assertEqual(restored.region(0, 0, 10, 1), ["main      "])

	def test_scrollback_keeps_the_newest_lines_within_the_cap(self):
		screen = vtscreen.VTScreen(10, 2, scrollback=5)
		screen.feed("\r\n".join("line{}".format(at) for at in range(10)).encode())
		top = ["".join(cell.data for cell in line.values()).rstrip()
			   for line in screen.screen.history.top]
		self.assertEqual(top[-1], "line7")
		self.assertLessEqual(len(top), 5)
		self.assertNotIn("line0", top)

	def test_a_split_utf8_glyph_survives_the_chunk_boundary(self):
		screen = vtscreen.VTScreen(4, 1)
		screen.feed(b"\xc3")
		screen.feed(b"\xa9")
		target = canvas(4, 1)
		screen.blit(target)
		self.assertEqual(target.region(0, 0, 4, 1), ["\u00e9   "])

	def test_recorded_transport_bytes_reach_the_screen(self):
		term = FakePty([b"hel", b"lo"])
		screen = vtscreen.VTScreen(8, 1)
		drain(term, screen)
		target = canvas(8, 1)
		screen.blit(target)
		self.assertEqual(target.region(0, 0, 8, 1), ["hello   "])
		term.write(b"q")
		term.resize(100, 30)
		term.close()
		self.assertEqual(term.written, [b"q"])
		self.assertEqual(term.sizes, [(100, 30)])
		self.assertTrue(term.closed)


if __name__ == "__main__":
	unittest.main()
