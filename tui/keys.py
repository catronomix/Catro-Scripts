# Cross-platform single-key input
"""
			KEYBOARD INPUT
			===============
Raw (cbreak) mode, key decoding and a background reader, generalised from
`keygen.py` and the screensaver's listener.

Tokens: up, down, left, right, home, end, pageup, pagedown, enter, esc,
backspace, delete, tab, shift-tab, space, pause, ctrl-a .. ctrl-z, or the
character itself. A bare ESC is told apart from an escape sequence by a short
read timeout. `pause` is the Windows Pause key: the console sends the same
`\\x00\\x45` scan code with or without Ctrl, so every Pause press arrives here
as `pause`. With `ENABLE_VIRTUAL_TERMINAL_INPUT` on (the launcher's mouse
reporting turns it on), the console's key table emits Pause as SUB (0x1a) - the
same byte Ctrl-Z produces - so on that path the decoder answers `pause` for
SUB too (#144). Ctrl-Break is a console control event, not a keystroke, so it
never reaches this decoder and has no token; `tui.console_break` routes it.
An unmapped Windows special key (`\\x00`/`\\xe0` plus a byte the table does not
know) is dropped here and the next key is read, so a consumer never sees a
`None` - which a loop reads as EOF - or a wrong action from a key it does not
understand.
SGR mouse reports (`ESC [ < b ; x ; y M/m`) come back as `mouse:...` tokens from
`tui.mouse.token()` instead of collapsing to `esc`; every other token is
unchanged.

No platform module is imported at import time, and `raw_mode()` leaves the
terminal alone when stdin is not a tty. On Windows the console is read through
`msvcrt`, and an ESC-led sequence (what a console with VT input enabled sends)
is assembled with the same decoder and the same short timeout as the POSIX
path, while the old `\\x00`/`\\xe0` scan codes still decode as before.
`decode_key()` is the pure token decoder the tests drive with pretend input, and
`KeyReader(reader=...)` accepts a fake reader so the thread can be tested
without a keyboard.

A held key repeats into the input buffer faster than a frame renders, so a
fullscreen loop that consumes one token per frame replays the backlog after
release. `drain(read, first=None)` takes everything that is already pending
without waiting and returns it through `coalesce()`, which keeps only the
latest movement token per axis (bare pointer motion shares one pointer group
too); `groups=` lets a caller mark its own repeatable keys (a pager's page-turn
keys) the same way. A burst of `down` advances once, a
single tap still arrives exactly, and a ten-second hold clears in one batch.
True drop-on-release is not available on either
platform (a POSIX terminal never sends key-up, and `msvcrt` only reports
presses), so this bounds the overshoot to one step per axis instead of
removing it. Inline console prompts are not loops and keep reading one answer.
"""

import os
import sys
import threading
import time
from contextlib import contextmanager

from . import mouse

ESCAPE_TIMEOUT = 0.05

# Windows has no blocking key read without threads, so the console is polled;
# the poll asks for what the caller's deadline still allows (bounded by this)
# instead of always sleeping a fixed 10ms past a shorter wait.
_WINDOWS_POLL = 0.01

# Movement tokens share one axis each; `drain()` keeps only the latest per
# axis so a repeat backlog cannot replay after the key is released.
_AXIS = {"up": "vertical", "down": "vertical",
		 "left": "horizontal", "right": "horizontal"}

# Bare pointer motion shares one group too: any-event mouse reporting floods the
# queue while the pointer moves, and only the last position of a frame matters.
_POINTER = "pointer"
_POINTER_PREFIXES = ("mouse:move:", "mouse:drag:")

_SEQUENCES = {
	"\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left",
	"\x1bOA": "up", "\x1bOB": "down", "\x1bOC": "right", "\x1bOD": "left",
	"\x1b[H": "home", "\x1b[F": "end", "\x1b[1~": "home", "\x1b[4~": "end",
	"\x1b[5~": "pageup", "\x1b[6~": "pagedown", "\x1b[3~": "delete",
	"\x1b[2~": "insert", "\x1b[Z": "shift-tab",
	# F1-F4 have their own short forms; F5-F12 (and the `[11~` family) cover
	# the terminals that use the numbered form for every function key.
	"\x1bOP": "f1", "\x1bOQ": "f2", "\x1bOR": "f3", "\x1bOS": "f4",
	"\x1b[11~": "f1", "\x1b[12~": "f2", "\x1b[13~": "f3", "\x1b[14~": "f4",
	"\x1b[15~": "f5", "\x1b[17~": "f6", "\x1b[18~": "f7",
	"\x1b[19~": "f8", "\x1b[20~": "f9", "\x1b[21~": "f10",
	"\x1b[23~": "f11", "\x1b[24~": "f12",
}

_SIMPLE = {
	"\r": "enter", "\n": "enter", "\t": "tab", " ": "space",
	"\x7f": "backspace", "\x08": "backspace", "\x1b": "esc",
}

# msvcrt second byte of an extended key -> token.
_WINDOWS_SPECIAL = {
	"H": "up", "P": "down", "M": "right", "K": "left",
	"G": "home", "O": "end", "I": "pageup", "Q": "pagedown",
	"S": "delete", "R": "insert",
	";": "f1", "<": "f2", "=": "f3", ">": "f4", "?": "f5",
	"@": "f6", "A": "f7", "B": "f8", "C": "f9", "D": "f10",
	# Pause is the one special key with real output: WINDOWS_SPECIAL maps it so
	# the force-exit chord can reach `tui.vtinput`. Ctrl is not reported here
	# (the scan code is the same), so the key layer cannot tell them apart.
	"E": "pause",
}

# A key this layer ignores on purpose. It never leaves the module: `read_key()`
# keeps reading so a consumer only ever sees a real token, `None` (timeout or
# EOF) or nothing at all.
_DROP = object()


def decode_key(text):
	"""Normalise one decoded key (or escape sequence) into a token."""
	if not text:
		return None
	if text.startswith("\x1b[<"):
		return _mouse_token(text)
	if text in _SEQUENCES:
		return _SEQUENCES[text]
	if text in _SIMPLE:
		return _SIMPLE[text]
	if len(text) > 1:
		return "esc" if text.startswith("\x1b") else text[0]
	code = ord(text)
	if 1 <= code <= 26:
		return "ctrl-" + chr(code + 96)
	return text


@contextmanager
def raw_mode(stream=None):
	"""Put the terminal in cbreak mode for the block; always restore it."""
	stream = sys.stdin if stream is None else stream
	if os.name == "nt" or not _isatty(stream):
		yield stream
		return
	import termios
	import tty

	fd = stream.fileno()
	settings = termios.tcgetattr(fd)
	try:
		tty.setcbreak(fd)
		yield stream
	finally:
		termios.tcsetattr(fd, termios.TCSADRAIN, settings)


def read_key(timeout=None, stream=None):
	"""One normalised key token, or None when `timeout` expires."""
	if os.name == "nt":
		return _read_key_windows(timeout)
	return _read_key_stream(sys.stdin if stream is None else stream, timeout)


class KeyReader:
	"""Background thread that keeps the latest key tokens in a queue."""

	def __init__(self, reader=None):
		self._reader = reader or (lambda: read_key(timeout=0.1))
		self._keys = []
		self._lock = threading.Lock()
		self._stop = threading.Event()
		self._thread = None

	def start(self):
		if self._thread is None:
			self._stop.clear()
			self._thread = threading.Thread(target=self._run, daemon=True)
			self._thread.start()
		return self

	def stop(self):
		self._stop.set()
		thread = self._thread
		self._thread = None
		if thread is not None:
			thread.join(1.0)
		return self

	def poll(self):
		"""Next token, or None when the queue is empty."""
		with self._lock:
			return self._keys.pop(0) if self._keys else None

	def wait(self, timeout=None):
		"""Block until a token arrives or `timeout` expires."""
		deadline = None if timeout is None else time.monotonic() + timeout
		while True:
			key = self.poll()
			if key is not None:
				return key
			if deadline is not None and time.monotonic() >= deadline:
				return None
			time.sleep(0.01)

	def _run(self):
		while not self._stop.is_set():
			try:
				key = self._reader()
			except Exception:
				return
			if key is None:
				continue
			with self._lock:
				self._keys.append(key)


def coalesce(tokens, groups=None):
	"""Latest-wins for repeated tokens in one group; every other token is kept.

	`groups` maps a token to a group name (default: the movement axes, so
	`up`/`down` share one group and `left`/`right` the other; bare pointer
	motion shares one pointer group). A backlog can contribute at most one token
	per group, which bounds a held key to a single step once it is released.
	Tokens keep their arrival order, and a token that is superseded moves to
	where its latest repeat sits.
	"""
	default = groups is None
	groups = _AXIS if default else groups

	def group_of(token):
		group = groups.get(token)
		if group is None and default and isinstance(token, str) \
				and token.startswith(_POINTER_PREFIXES):
			return _POINTER
		return group

	drained = []
	for token in tokens:
		group = group_of(token)
		if group is None:
			drained.append(token)
			continue
		drained = [kept for kept in drained if group_of(kept) != group]
		drained.append(token)
	return drained


def drain(read, first=None, max_reads=1024, groups=None):
	"""Collect the pending tokens without blocking and coalesce repeats.

	`read()` must return the next queued token or `None` when the queue is
	empty. `first` is a token the caller already took (usually from a blocking
	read) and starts the batch. At most `max_reads` tokens are pulled so a
	reader that never reports an empty queue cannot keep a frame from drawing;
	the default clears a ten-second key hold (about 300 console repeats) in one
	frame. `groups` is forwarded to `coalesce()` so a caller can mark its own
	repeatable keys (a pager's page-turn keys) as latest-wins too.
	"""
	tokens = [] if first is None else [first]
	for _ in range(max_reads):
		token = read()
		if token is None:
			break
		tokens.append(token)
	return coalesce(tokens, groups)


def _read_key_stream(stream, timeout):
	if not _wait(stream, timeout):
		return None
	text = _read_byte(stream)
	if not text:
		return None
	if text == "\x1b":
		return _decode_escape(stream)
	return decode_key(text)


def _read_byte(stream):
	"""One character, taken from the descriptor itself when there is one.

	`select()` only sees the descriptor, never Python's text buffer, so the two
	must not be mixed while a cursor sequence is in flight: the first buffered
	`read(1)` could swallow the whole `\\x1b[6~`, leaving the readiness check
	with an empty descriptor - a real terminal then decoded pagedown as a bare
	ESC and the pager closed on the first key. Reading the descriptor directly
	keeps the bytes and the readiness test looking at the same place.
	"""
	fd = _fileno(stream)
	if fd is None:
		return stream.read(1) or None
	try:
		data = os.read(fd, 1)
	except OSError:
		return None
	return data.decode("utf-8", "replace") or None


def _decode_escape(stream):
	"""ESC already consumed: resolve a cursor/function sequence or a bare ESC."""
	return _decode_escape_with(lambda: _read_more(stream))


def _decode_escape_with(read_more):
	"""Shared ESC-sequence assembly over any `read_more()` byte source.

	The POSIX stream and the Windows console both deliver a sequence as ESC
	plus bytes, so both feed the same state machine; only the timeout-bounded
	"next byte or None" call differs.
	"""
	second = read_more()
	if second not in ("[", "O"):
		return "esc"
	sequence = "\x1b" + second
	char = read_more()
	if char is None:
		return "esc"
	sequence += char
	if sequence == "\x1b[<":
		return _read_mouse_with(read_more)
	while sequence[-1].isdigit() or sequence[-1] == ";":
		char = read_more()
		if char is None:
			break
		sequence += char
	return _SEQUENCES.get(sequence, "esc")


def _read_mouse(stream):
	"""`ESC [ <` already consumed: read the SGR body up to its final M/m."""
	return _read_mouse_with(lambda: _read_more(stream))


def _read_mouse_with(read_more):
	sequence = "\x1b[<"
	while len(sequence) < 32:
		char = read_more()
		if char is None:
			return "esc"
		sequence += char
		if char in "Mm":
			return _mouse_token(sequence)
	return "esc"


def _mouse_token(sequence):
	"""`mouse:...` for one SGR sequence, or `esc` when it does not decode."""
	event = mouse.decode(sequence)
	return mouse.token(event) if event else "esc"


def _read_more(stream):
	if not _wait(stream, ESCAPE_TIMEOUT):
		return None
	return _read_byte(stream)


def _wait(stream, timeout):
	"""True when a byte is ready; a non-fd stream (tests) always is."""
	fd = _fileno(stream)
	if fd is None:
		return True
	import select

	try:
		# A blocking read passes None: select() then waits instead of polling,
		# which is what keeps `pager.page()` from flashing on POSIX.
		wait = None if timeout is None else timeout
		return bool(select.select([fd], [], [], wait)[0])
	except (OSError, ValueError):
		return False


def _read_key_windows(timeout=None):
	import msvcrt

	deadline = None if timeout is None else time.monotonic() + timeout
	while True:
		while not msvcrt.kbhit():
			delay = _WINDOWS_POLL
			if deadline is not None:
				remaining = deadline - time.monotonic()
				if remaining <= 0:
					return None
				delay = min(delay, remaining)
			time.sleep(delay)
		token = _windows_token(msvcrt)
		if token is not _DROP:
			return token
		# An unmapped special was swallowed: keep waiting for the next key, but
		# never past the caller's deadline.
		if deadline is not None and time.monotonic() >= deadline:
			return None


def _windows_token(msvcrt):
	"""Decode one pending console byte group; `_DROP` when it maps to nothing."""
	first = msvcrt.getch()
	if first in (b"\x00", b"\xe0"):
		return _WINDOWS_SPECIAL.get(msvcrt.getch().decode("latin-1", "ignore"), _DROP)
	# With ENABLE_VIRTUAL_TERMINAL_INPUT the console hands over the bytes of a
	# cursor/function/mouse sequence (`ESC [ A`) instead of a `\x00`/`\xe0`
	# scan code, so it has to be assembled and decoded like a POSIX sequence.
	# Every follow-up byte is timeout-bounded, so a bare ESC still reads as
	# `esc` instead of blocking for the rest of a sequence.
	if first == b"\x1b":
		return _decode_escape_with(lambda: _read_more_windows(msvcrt))
	token = decode_key(first.decode("utf-8", "ignore"))
	if token == "ctrl-z" and mouse._windows_input is not None:
		# The VT input table emits Pause as SUB (0x1a), the byte Ctrl-Z also
		# produces, so on a console with VT input on Pause has no spelling of
		# its own. Every SUB is taken as the chord (#144); Ctrl-Z is the cost.
		return "pause"
	return _DROP if token is None else token


def _read_more_windows(msvcrt):
	"""Next byte of a Windows escape sequence, or None after ESCAPE_TIMEOUT."""
	deadline = time.monotonic() + ESCAPE_TIMEOUT
	while not msvcrt.kbhit():
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			return None
		time.sleep(min(_WINDOWS_POLL, remaining))
	return msvcrt.getch().decode("latin-1", "ignore")


def _fileno(stream):
	try:
		return stream.fileno()
	except (AttributeError, ValueError, OSError):
		return None


def _isatty(stream):
	try:
		return bool(stream.isatty())
	except (AttributeError, ValueError, OSError):
		return False
