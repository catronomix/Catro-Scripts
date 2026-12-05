# CTRL_BREAK routing for the launcher (Ctrl-Pause kills a streaming child)
"""
		CONSOLE BREAK ROUTING TESTS
		============================
Ctrl-Pause never arrives as a key token on Windows: the console raises a
CTRL_BREAK_EVENT instead. These units drive the routing seam with a recorded
kernel, so no control event is sent to the test process; the launcher's
streaming hook is covered from `test_tui_stream_c`.
"""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import module_isolation  # noqa: E402  (test helper)

setUpModule, tearDownModule = module_isolation()

from tui import console_break  # noqa: E402


class FakeKernel:
	"""Records the handler registrations `install()` makes."""

	def __init__(self):
		self.handler = None
		self.calls = []

	def SetConsoleCtrlHandler(self, handler, add):
		self.handler = handler if add else self.handler
		self.calls.append(add)
		return True


class BreakRoutingTests(unittest.TestCase):
	def setUp(self):
		self.kernel = FakeKernel()
		self.answered = []

	def start(self, answer=True):
		def callback():
			self.answered.append(True)
			return answer
		return callback, console_break.install(callback, kernel=self.kernel)

	def test_a_break_is_offered_to_the_callback_and_claimed(self):
		callback, _ = self.start(answer=True)
		self.assertEqual(self.kernel.calls, [True])
		self.assertEqual(self.kernel.handler(console_break.CTRL_BREAK), 1)
		self.assertEqual(len(self.answered), 1)

	def test_an_unclaimed_break_falls_through_to_the_default_handler(self):
		_, _restore = self.start(answer=False)
		self.assertEqual(self.kernel.handler(console_break.CTRL_BREAK), 0)

	def test_every_other_control_event_passes_through(self):
		_, _restore = self.start(answer=True)
		for event in (console_break.CTRL_C, console_break.CTRL_CLOSE,
					  console_break.CTRL_LOGOFF, console_break.CTRL_SHUTDOWN):
			self.assertEqual(self.kernel.handler(event), 0, event)
		self.assertEqual(self.answered, [])

	def test_restore_unregisters_the_handler(self):
		_, restore = self.start()
		restore()
		self.assertEqual(self.kernel.calls, [True, False])

	def test_a_callback_error_is_not_claimed(self):
		def callback():
			raise OSError("gone")
		console_break.install(callback, kernel=self.kernel)
		self.assertEqual(self.kernel.handler(console_break.CTRL_BREAK), 0)


if __name__ == "__main__":
	unittest.main()
