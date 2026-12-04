# PTY transport seam: one child, one pseudo-terminal
"""
			PTY TRANSPORT
			=============
Stage A of the embedded-terminal work: the smallest swappable seam between a
child process and the VT screen adapter (`tui.vtscreen`). `spawn()` returns a
handle with `pump()`/`write()`/`resize()`/`close()`; the pane controller
(stage B) owns the pump thread, key forwarding and kill chords, and the
launcher wiring is stage C.

Windows uses pywinpty (`winpty.PtyProcess`, MIT); POSIX uses the stdlib `pty`
module. Both imports happen inside `spawn()`, so importing `tui` stays inert and
a host without the optional wheel only fails when it actually asks for a pty.

Start failure is one `TransportError` - missing wheel, no pty device or a
refused spawn - so the pane can show that message and offer the exit-to-shell
button (stage C). After a successful start nothing is swallowed: a broken
handle raises instead of looking like an empty screen.

Usage:
	from tui import conpty
	term = conpty.spawn(["catro-scripts", "help"], columns=80, lines=24)
"""

import os

_WINDOWS = os.name == "nt"


class TransportError(RuntimeError):
	"""A pseudo-terminal could not be created or is no longer usable."""


def spawn(argv, columns=80, lines=24, cwd=None, env=None):
	"""Start `argv` on a new pty of the given size; raises `TransportError`."""
	if isinstance(argv, str):
		import shlex
		argv = shlex.split(argv, posix=not _WINDOWS)
	argv = [str(part) for part in argv]
	if _WINDOWS:
		return _spawn_winpty(argv, columns, lines, cwd, env)
	return _spawn_posix(argv, columns, lines, cwd, env)


def _spawn_winpty(argv, columns, lines, cwd, env):
	try:
		from winpty import PtyProcess
	except ImportError as error:
		raise TransportError(
			"pywinpty is not installed; run `catro-scripts installdeps`") from error
	try:
		process = PtyProcess.spawn(argv, cwd=cwd, env=env,
								   dimensions=(lines, columns))
	except Exception as error:
		raise TransportError(
			"could not start a pseudo-terminal: {}".format(error)) from error
	return _WinPty(process)


class _WinPty:
	"""pywinpty handle: `winpty` decodes UTF-8 itself, so `pump` re-encodes."""

	def __init__(self, process):
		self._process = process

	def pump(self, size=65536):
		"""Bytes available from the child; empty at end of stream."""
		try:
			text = self._process.read(size)
		except EOFError:
			return b""
		return text.encode("utf-8", "replace")

	def write(self, data):
		"""False when the pty closed under the caller (the child exited)."""
		try:
			self._process.write(_text(data))
		except (EOFError, OSError):
			return False
		return True

	def resize(self, columns, lines):
		self._process.setwinsize(lines, columns)

	def close(self, force=False):
		self._process.close(force=force)

	def alive(self):
		return bool(self._process.isalive())

	@property
	def pid(self):
		return self._process.pid


def _spawn_posix(argv, columns, lines, cwd, env):
	import pty

	try:
		pid, fd = pty.fork()  # the child gets the slave as its stdin/stdout
	except OSError as error:
		raise TransportError(
			"could not start a pseudo-terminal: {}".format(error)) from error
	if pid == 0:  # child
		try:
			if cwd:
				os.chdir(cwd)
			os.execvpe(argv[0], argv, os.environ if env is None else env)
		finally:
			os._exit(127)  # any child failure exits here, never back into the caller
	term = _PosixPty(pid, fd)
	term.resize(columns, lines)
	return term


class _PosixPty:
	"""stdlib `pty` handle around the master fd and the forked child pid."""

	def __init__(self, pid, fd):
		self._pid = pid
		self._fd = fd
		self._status = None

	def pump(self, size=65536):
		try:
			return os.read(self._fd, size)
		except OSError:
			return b""  # EIO is how a closed pty master reports EOF on Linux

	def write(self, data):
		"""False when the master fd is already closed (the child exited)."""
		try:
			os.write(self._fd, _bytes(data))
		except (EOFError, OSError):
			return False
		return True

	def resize(self, columns, lines):
		import fcntl
		import struct
		import termios

		size = struct.pack("HHHH", lines, columns, 0, 0)
		fcntl.ioctl(self._fd, termios.TIOCSWINSZ, size)

	def close(self, force=False):
		try:
			os.close(self._fd)
		finally:
			if self._status is None:
				self._status = _terminate_group(self._pid, force)

	def alive(self):
		if self._status is None:
			self._status = _wait_status(self._pid)
		return self._status is None

	@property
	def pid(self):
		return self._pid


_REAP_ATTEMPTS = 20
_REAP_PAUSE = 0.05  # seconds; ~1s of SIGTERM grace before escalating


def _terminate_group(pid, force):
	"""Signal the child's process group, reap it, and return its wait status."""
	import signal

	if force:
		_signal_group(pid, signal.SIGKILL)
		return _reap(pid)
	_signal_group(pid, signal.SIGTERM)
	status = _reap(pid)
	if status is None:  # ignored SIGTERM; escalate
		_signal_group(pid, signal.SIGKILL)
		status = _reap(pid)
	return status


def _signal_group(pid, signum):
	try:
		os.killpg(pid, signum)
	except OSError:
		pass


def _reap(pid):
	"""Wait (bounded) for the child to exit; `None` if it outlives the grace."""
	import time

	for _ in range(_REAP_ATTEMPTS):
		status = _wait_status(pid)
		if status is not None:
			return status
		time.sleep(_REAP_PAUSE)
	return None


def _wait_status(pid):
	"""`None` while the child runs, else its wait status (also when already reaped)."""
	try:
		done, status = os.waitpid(pid, os.WNOHANG)
	except ChildProcessError:
		return 0  # reaped elsewhere; nothing left to wait for
	return status if done else None


def _text(data):
	return data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)


def _bytes(data):
	return data if isinstance(data, bytes) else str(data).encode("utf-8")
