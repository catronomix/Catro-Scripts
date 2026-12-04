# Console control events: route Ctrl-Pause (CTRL_BREAK_EVENT) to one callback
"""
			CONSOLE BREAK ROUTING
			=====================
On Windows, Ctrl-Pause is not a keystroke at all. The console raises a
`CTRL_BREAK_EVENT` (Python's `SIGBREAK`) for that chord, so no key token can
ever carry it - and the default handler turns it into a `KeyboardInterrupt` in
the launcher, which exits with a traceback while the streaming child keeps
running.

`install(callback)` puts one console control handler in front of that default.
`CTRL_BREAK_EVENT` is offered to `callback()`: returning True claims the event
(the launcher kills its child and keeps running), returning False lets the
default handling happen. Every other control event - Ctrl-C, close, logoff,
shutdown - is passed through untouched, so this seam never changes how the
process reacts to them.

The handler runs on a console control thread, so the callback must only touch
state that is already safe to change from the kill chord; `Session.kill_tree()`
is exactly that (it flips one status and starts a daemon thread).

Stdlib only, inert off Windows. The returned callable unregisters the handler.

Usage:
	from tui import console_break
	restore = console_break.install(session.kill_tree)
	try:
		...
	finally:
		restore()
"""

import os
from contextlib import contextmanager

# The `CTRL_*_EVENT` values from `wincon.h`. Only CTRL_BREAK is claimed.
CTRL_C = 0
CTRL_BREAK = 1
CTRL_CLOSE = 2
CTRL_LOGOFF = 5
CTRL_SHUTDOWN = 6

_CLAIMED = CTRL_BREAK


def install(callback, kernel=None):
	"""Route CTRL_BREAK_EVENT to `callback`; returns the unregister callable."""
	if kernel is None:
		if os.name != "nt":
			return _inert
		kernel = _kernel()

	def route(event):
		if event != _CLAIMED:
			return 0
		try:
			return 1 if callback() else 0
		except Exception:
			# A console control thread must never let an exception escape: it
			# would abort the process instead of falling back to the default.
			return 0

	handler = _wrap(route)
	if not kernel.SetConsoleCtrlHandler(handler, True):
		return _inert

	def restore():
		kernel.SetConsoleCtrlHandler(handler, False)

	# The ctypes callback is only alive while something references it.
	restore.handler = handler
	return restore


@contextmanager
def guard(callback, kernel=None):
	"""`install()` for a `with` block; always unregisters on the way out."""
	restore = install(callback, kernel=kernel)
	try:
		yield restore
	finally:
		restore()


def _wrap(route):
	"""Turn `route` into a console handler callable on this platform."""
	if os.name != "nt":
		return route
	import ctypes

	return ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)(route)


def _inert():
	return None


def _kernel():  # a seam: tests substitute a recorder for the kernel32 table
	import ctypes
	return ctypes.windll.kernel32
