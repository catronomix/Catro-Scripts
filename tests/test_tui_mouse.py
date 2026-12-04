# Mouse reporting tests: SGR decoding, enable/disable, key tokens
"""
			MOUSE INPUT
			============
`tui/mouse.py` decoded and reported over a fake tty: every event kind and
modifier, the mode bytes written by `enable()`/`disable()` (and the guarantee
that a non-tty stream stays silent), `token()` round-trips and the `mouse:...`
tokens `tui.keys` emits. A child process proves the module imports no platform
layer on its own.
"""

import io
import os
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

from tui import keys, mouse, mouse_clicks  # noqa: E402  (import after sys.path)


class FakeStream:
	"""Capturing stream that is a tty only when a test says so."""

	def __init__(self, text="", tty=True):
		self._buffer = io.StringIO(text)
		self._tty = tty
		self.written = io.StringIO()

	def read(self, size=1):
		return self._buffer.read(size)

	def isatty(self):
		return self._tty

	def write(self, text):
		return self.written.write(text)

	def flush(self):
		return None


def sgr(code, x=1, y=1, final="M"):
	return "\x1b[<{};{};{}{}".format(code, x, y, final)


class BrokenStream:
	"""A tty whose writes fail, for the failed-enable path."""

	def __init__(self):
		self.written = io.StringIO()

	def isatty(self):
		return True

	def write(self, text):
		raise OSError("no tty after all")

	def flush(self):
		return None


class DecodeTests(unittest.TestCase):
	def test_press_and_release(self):
		self.assertEqual(mouse.decode(sgr(0, 3, 7)), ("press", 2, 6, ()))
		self.assertEqual(mouse.decode(sgr(0, 3, 7, "m")), ("release", 2, 6, ()))

	def test_wheel_directions(self):
		kinds = [mouse.decode(sgr(64 + index))[0] for index in range(4)]
		self.assertEqual(kinds, ["wheel-up", "wheel-down",
								 "wheel-left", "wheel-right"])

	def test_drag_and_bare_motion(self):
		self.assertEqual(mouse.decode(sgr(32, 5, 2))[0], "drag")
		self.assertEqual(mouse.decode(sgr(35, 5, 2))[0], "move")

	def test_the_right_button_is_its_own_selection_only_kind(self):
		event = mouse.decode(sgr(2, 3, 7))
		self.assertEqual(event, ("press-right", 2, 6, ()))
		self.assertEqual(mouse.token(event), "mouse:press-right:2:6")
		self.assertEqual(mouse.parse_token(mouse.token(event)), event)
		self.assertEqual(mouse.decode(mouse.encode(event)), event)

	def test_modifiers_are_named(self):
		self.assertEqual(mouse.decode(sgr(4))[3], ("shift",))
		self.assertEqual(mouse.decode(sgr(8))[3], ("alt",))
		self.assertEqual(mouse.decode(sgr(16))[3], ("ctrl",))
		self.assertEqual(mouse.decode(sgr(28))[3], ("shift", "alt", "ctrl"))

	def test_non_mouse_input_is_none(self):
		for raw in ("", "\x1b[A", "q", "\x1b[<", "\x1b[<a;b;cM", "\x1b[<0;1M"):
			with self.subTest(raw=raw):
				self.assertIsNone(mouse.decode(raw))

	def test_token_round_trip(self):
		event = ("press", 2, 6, ("shift", "ctrl"))
		self.assertEqual(mouse.token(event), "mouse:press:2:6:shift,ctrl")
		self.assertEqual(mouse.parse_token(mouse.token(event)), event)
		self.assertEqual(mouse.token(("wheel-up", 0, 0, ())), "mouse:wheel-up:0:0")
		self.assertEqual(mouse.token(None), "")

	def test_encode_round_trips_press_wheel_and_motion(self):
		for event in (("press", 2, 6, ()),
					  ("press", 2, 6, ("shift", "ctrl")),
					  ("release", 0, 0, ()),
					  ("drag", 5, 4, ()),
					  ("move", 5, 4, ()),
					  ("wheel-down", 1, 2, ()),
					  ("wheel-right", 0, 0, ("alt",))):
			with self.subTest(event=event):
				self.assertEqual(mouse.decode(mouse.encode(event)), event)

	def test_encode_is_total_and_sgr_has_no_double_bit(self):
		for event in (None, (), ("press",), ("nope", 1, 2, ()),
					  ("press", "x", 2, ())):
			with self.subTest(event=event):
				self.assertEqual(mouse.encode(event), "")
		self.assertEqual(mouse.decode(mouse.encode(("double", 2, 6, ()))),
						 ("press", 2, 6, ()))

	def test_token_never_raises_on_a_malformed_event(self):
		for event in ((), ("press",), ("press", 1), ("press", 1, 2),
					  ("press", "x", 2, ()), ("press", 1, 2, 5),
					  (1, 2, 3, 4), "press:1:2", 7):
			with self.subTest(event=event):
				self.assertEqual(mouse.token(event), "")

	def test_parse_token_ignores_key_tokens(self):
		for token in ("enter", "mouse:", "mouse:press:x:1", "mouse:press:1:2:3"):
			with self.subTest(token=token):
				self.assertIsNone(mouse.parse_token(token))

	def test_double_round_trips_like_every_other_kind(self):
		event = ("double", 2, 6, ())
		self.assertEqual(mouse.DOUBLE, "double")
		self.assertEqual(mouse.token(event), "mouse:double:2:6")
		self.assertEqual(mouse.parse_token("mouse:double:2:6"), event)
		self.assertEqual(mouse.parse_token("mouse:double:2:6:ctrl"),
						 ("double", 2, 6, ("ctrl",)))
		self.assertIsNone(mouse.parse_token("mouse:dbl:2:6"))


class ClickTrackerTests(unittest.TestCase):
	"""The click-count model on an injected clock: no test ever sleeps."""

	def setUp(self):
		self.clock = [100.0]
		self.tracker = mouse_clicks.ClickTracker(now=lambda: self.clock[0])

	def test_first_press_is_a_press_and_the_second_in_window_is_a_double(self):
		self.assertEqual(self.tracker.push("press", 3, 4), "press")
		self.clock[0] += 0.1
		self.assertEqual(self.tracker.push("press", 3, 4), "double")

	def test_a_double_disarms_so_the_third_press_is_fresh(self):
		self.tracker.push("press", 3, 4)
		self.clock[0] += 0.1
		self.assertEqual(self.tracker.push("press", 3, 4), "double")
		self.clock[0] += 0.1
		self.assertEqual(self.tracker.push("press", 3, 4), "press")

	def test_presses_outside_the_window_are_two_presses(self):
		self.tracker.push("press", 3, 4)
		self.clock[0] += mouse_clicks.CLICK_WINDOW + 0.01
		self.assertEqual(self.tracker.push("press", 3, 4), "press")
		self.assertEqual(self.tracker.push("press", 3, 4), "double")

	def test_presses_outside_the_radius_are_two_presses(self):
		self.tracker.push("press", 3, 4)
		far = mouse_clicks.CLICK_RADIUS + 1
		self.assertEqual(self.tracker.push("press", 3 + far, 4), "press")
		self.assertEqual(self.tracker.push("press", 3 + far, 4), "double")

	def test_release_drag_and_move_cancel_the_count(self):
		for kind in ("release", "drag", "move"):
			with self.subTest(kind=kind):
				tracker = mouse_clicks.ClickTracker(now=lambda: self.clock[0])
				tracker.push("press", 3, 4)
				self.assertEqual(tracker.push(kind, 3, 4), kind)
				self.assertEqual(tracker.push("press", 3, 4), "press")

	def test_a_wheel_notch_passes_through_without_breaking_the_pair(self):
		self.tracker.push("press", 3, 4)
		self.assertEqual(self.tracker.push("wheel-down", 3, 4), "wheel-down")
		self.clock[0] += 0.1
		self.assertEqual(self.tracker.push("press", 3, 4), "double")

	def test_another_button_or_modifier_starts_a_fresh_press(self):
		self.tracker.push("press", 3, 4)
		self.assertEqual(self.tracker.push("press", 3, 4, ("shift",)), "press")
		self.assertEqual(self.tracker.push("press", 3, 4, ("shift",), button=1),
						 "press")

	def test_reset_forgets_the_armed_press(self):
		self.tracker.push("press", 3, 4)
		self.assertIs(self.tracker.reset(), self.tracker)
		self.assertEqual(self.tracker.push("press", 3, 4), "press")

	def test_the_default_clock_and_window_are_the_documented_ones(self):
		self.assertEqual(mouse_clicks.CLICK_WINDOW, 0.4)
		self.assertEqual(mouse_clicks.CLICK_RADIUS, 1)
		tracker = mouse_clicks.ClickTracker()
		self.assertEqual(tracker.push("press", 0, 0), "press")
		self.assertEqual(tracker.push("press", 0, 0), "double")


class ReportingTests(unittest.TestCase):
	def setUp(self):
		mouse.disable()

	def tearDown(self):
		mouse.disable()

	def test_enable_writes_the_sgr_modes_on_a_tty(self):
		stream = FakeStream()
		self.assertTrue(mouse.enable(stream))
		written = stream.written.getvalue()
		# ?1003h is the any-event mode that makes bare hover movement arrive.
		for code in ("?1000h", "?1002h", "?1003h", "?1006h"):
			self.assertIn(code, written)

	def test_keyboard_only_without_drag(self):
		stream = FakeStream()
		mouse.enable(stream, drag=False)
		written = stream.written.getvalue()
		self.assertIn("?1000h", written)
		self.assertNotIn("?1002h", written)
		self.assertNotIn("?1003h", written)
		self.assertIn("?1006h", written)

	def test_off_a_tty_nothing_is_written(self):
		stream = FakeStream(tty=False)
		self.assertFalse(mouse.enable(stream))
		self.assertFalse(mouse.disable(stream))
		self.assertEqual(stream.written.getvalue(), "")

	def test_disable_restores_once(self):
		stream = FakeStream()
		mouse.enable(stream)
		stream.written.truncate(0)
		stream.written.seek(0)
		self.assertTrue(mouse.disable(stream))
		restore = stream.written.getvalue()
		for code in ("?1000l", "?1002l", "?1003l", "?1006l"):
			self.assertIn(code, restore)
		stream.written.truncate(0)
		stream.written.seek(0)
		self.assertFalse(mouse.disable(stream))
		self.assertEqual(stream.written.getvalue(), "")

	def test_reporting_context_manager_restores(self):
		stream = FakeStream()
		with mouse.reporting(stream) as active:
			self.assertIs(active, stream)
			self.assertFalse(mouse.enable(FakeStream(tty=False)))
		self.assertIn("?1006l", stream.written.getvalue())
		self.assertFalse(mouse.disable(stream))

	def test_enable_reports_a_failed_write_and_stays_disarmed(self):
		stream = BrokenStream()
		self.assertFalse(mouse.enable(stream))
		self.assertFalse(mouse.disable(stream))
		self.assertEqual(stream.written.getvalue(), "")
		good = FakeStream()
		self.assertTrue(mouse.enable(good))
		self.assertTrue(mouse.disable(good))

	def test_reporting_restores_the_terminal_when_the_body_raises(self):
		stream = FakeStream()
		with self.assertRaises(RuntimeError):
			with mouse.reporting(stream):
				raise RuntimeError("boom")
		restore = stream.written.getvalue()
		for code in ("?1000l", "?1002l", "?1006l"):
			self.assertIn(code, restore)
		self.assertFalse(mouse.disable(stream))


class FakeKernel32:
	"""Just the console-mode calls `mouse` makes; records every mode written."""

	def __init__(self, mode=0x0080):
		self.mode = mode
		self.written = []

	def GetStdHandle(self, which):
		return -10

	def GetConsoleMode(self, handle, pointer):
		pointer._obj.value = self.mode
		return 1

	def SetConsoleMode(self, handle, mode):
		self.written.append(mode)
		self.mode = mode
		return 1


class FakeCtypes:
	"""The `ctypes` surface `tui.mouse` touches, pointed at a fake kernel32."""

	def __init__(self, kernel32):
		self.windll = SimpleNamespace(kernel32=kernel32)

	def c_uint(self):
		return SimpleNamespace(value=0)

	def byref(self, obj):
		return SimpleNamespace(_obj=obj)


class WindowsInputModeTests(unittest.TestCase):
	"""VT input is a saved-and-restored console mode, never a leaked bit."""

	def setUp(self):
		self._saved = getattr(mouse, "_windows_input", None)
		mouse._windows_input = None
		mouse.disable()

	def tearDown(self):
		mouse.disable()
		mouse._windows_input = self._saved

	def run_with(self, kernel32, body):
		with mock.patch.dict(sys.modules, {"ctypes": FakeCtypes(kernel32)}), \
				mock.patch.object(mouse, "os", SimpleNamespace(name="nt")):
			body()

	def test_enable_sets_the_bit_and_disable_restores_the_mode(self):
		kernel32 = FakeKernel32(0x0080)

		def body():
			stream = FakeStream()
			self.assertTrue(mouse.enable(stream))
			self.assertTrue(mouse.disable(stream))

		self.run_with(kernel32, body)
		self.assertEqual(kernel32.written, [0x0280, 0x0080])

	def test_reporting_restores_the_mode_when_the_body_raises(self):
		kernel32 = FakeKernel32(0x0080)

		def body():
			stream = FakeStream()
			with self.assertRaises(RuntimeError):
				with mouse.reporting(stream):
					raise RuntimeError("boom")

		self.run_with(kernel32, body)
		self.assertEqual(kernel32.written, [0x0280, 0x0080])

	def test_a_failed_enable_write_does_not_leave_vt_input_on(self):
		kernel32 = FakeKernel32(0x0080)

		def body():
			self.assertFalse(mouse.enable(BrokenStream()))

		self.run_with(kernel32, body)
		self.assertEqual(kernel32.written, [0x0280, 0x0080])


class KeyTokenTests(unittest.TestCase):
	def test_decode_key_emits_a_mouse_token(self):
		self.assertEqual(keys.decode_key(sgr(0, 3, 7)), "mouse:press:2:6")
		self.assertEqual(keys.decode_key(sgr(65, 1, 1)), "mouse:wheel-down:0:0")

	def test_stream_reads_one_mouse_token(self):
		stream = FakeStream(sgr(0, 10, 4))
		self.assertEqual(keys._read_key_stream(stream, 0.5), "mouse:press:9:3")

	def test_truncated_mouse_sequence_falls_back_to_esc(self):
		stream = FakeStream("\x1b[<0;1")
		self.assertEqual(keys._read_key_stream(stream, 0.5), "esc")

	def test_ordinary_keys_are_unchanged(self):
		self.assertEqual(keys.decode_key("\x1b[A"), "up")
		self.assertEqual(keys.decode_key("\t"), "tab")


class ImportSafetyTests(unittest.TestCase):
	def test_no_platform_module_at_import(self):
		code = ("import sys, tui; from tui import mouse, widgets; "
				"print('ctypes' in sys.modules, 'msvcrt' in sys.modules, "
				"'termios' in sys.modules)")
		with tempfile.TemporaryDirectory() as td:
			env = dict(os.environ, PYTHONPYCACHEPREFIX=td)
			proc = subprocess.run([sys.executable, "-c", code], cwd=str(REPO),
								  env=env, stdin=subprocess.DEVNULL,
								  stdout=subprocess.PIPE,
								  stderr=subprocess.PIPE, timeout=60)
		self.assertEqual(proc.returncode, 0,
						 proc.stderr.decode("utf-8", "replace"))
		self.assertEqual(proc.stdout.decode("utf-8").strip(),
						 "False False False")


if __name__ == "__main__":
	unittest.main()
