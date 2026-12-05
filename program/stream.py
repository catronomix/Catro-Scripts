# Embedded-terminal pane controller: pump thread, queue, kill tree
"""
			STREAM SESSION
			==============
Stage B of the embedded-terminal work: one child on a pty, its bytes pumped on
a background thread into a queue, and the queue drained by the draw thread into
`tui.vtscreen.VTScreen`. The pane never blocks on the child: `feed()` only takes
what is already queued, and even tearing a session down happens on a short-lived
thread because `conpty.close()` can block about two seconds while it escalates.

Status is a string, so the pane can render it and the stage-C error surface can
offer the exit-to-shell button:

	idle        nothing started yet
	running     child alive, pump thread reading
	exited      child ended on its own
	killed      a local kill chord asked for the tree to die
	start-failed  `conpty.spawn` raised `TransportError`, or the child ended
	              without writing a byte (a POSIX missing command exits 127 with
	              no output); `error` carries the message to show

Empty reads are not EOF on their own: pywinpty returns `""` for an internal
ignore marker while the child is still alive, so the pump loop only ends when
`alive()` is false. Queued bytes are always drained first. The queue is bounded:
a child that floods faster than a frame drains it drops its oldest chunks
(`dropped` counts them) instead of growing without limit and freezing the host.

The transport and screen modules are imported inside `start()`, so importing
the launcher never pulls pywinpty or pyte; a host without them gets a normal
`start-failed` message instead of an import crash.

`kill_tree()` is the approved taskkill path on Windows: `taskkill /PID <pid> /T`
first, then `/F` after the grace expires; POSIX goes through `conpty.close()`,
which already escalates SIGTERM to SIGKILL and reaps. The whole escalation runs
on a daemon thread so a kill chord never freezes the frame.

Usage:
	from program.stream import Session
	session = Session()
	if not session.start(["catro-scripts", "help"], 80, 24):
		...  # session.error
	session.feed()          # each frame, then session.screen.blit(canvas, ...)
"""

import os
import queue
import subprocess
import threading
import time

from tui import trace

IDLE = "idle"
RUNNING = "running"
EXITED = "exited"
KILLED = "killed"
START_FAILED = "start-failed"

_PUMP_PAUSE = 0.01   # idle wait between reads; the read itself blocks on Windows
_GRACE = 1.0         # seconds taskkill gets before /F, and close() its join
_CLOSE_TIMEOUT = 3.0
_QUEUE_MAX = 512     # chunks; a flood drops the oldest instead of growing


class Session:
	"""One embedded child: start, pump, feed, write, resize, kill, close."""

	def __init__(self, scrollback=2000, spawn=None, runner=None, grace=_GRACE,
				 queue_max=None):
		self._spawn = spawn
		self._runner = runner or subprocess.run
		self._scrollback = scrollback
		self._grace = grace
		self._queue_max = int(queue_max or _QUEUE_MAX)
		self._term = None
		self._queue = queue.Queue(maxsize=self._queue_max)
		self._thread = None
		self._generation = 0
		self._closer = None
		self.screen = None
		self.dropped = 0
		self.status = IDLE
		self.error = None

	def start(self, argv, columns=80, lines=24, cwd=None, env=None):
		"""Spawn the child and begin pumping; False when the start failed."""
		if self.status == RUNNING:
			raise RuntimeError("session already running")
		# A restart is a new run: the previous queue, error, screen, transport
		# and pump thread must not leak into it. The generation also stops an
		# old pump that is still winding down from writing into the new queue
		# or changing its status.
		self._generation += 1
		generation = self._generation
		self._discard()
		self._queue = queue.Queue(maxsize=self._queue_max)
		self.dropped = 0
		self.error = None
		self.screen = None
		self._thread = None
		try:
			# The transport and screen wheels are optional: import them here so
			# the launcher still runs on a host without them, and a missing
			# package is a normal start failure the pane can explain.
			from tui import conpty, vtscreen
		except ImportError as error:
			self.status = START_FAILED
			self.error = ("the embedded-terminal libraries are missing: {} "
						  "(run `catro-scripts installdeps`)".format(error))
			return False
		try:
			term = (self._spawn or conpty.spawn)(
				argv, columns=columns, lines=lines, cwd=cwd, env=env)
		except conpty.TransportError as error:
			self.status = START_FAILED
			self.error = str(error)
			return False
		self._term = term
		self.screen = vtscreen.VTScreen(columns, lines, scrollback=self._scrollback)
		self.status = RUNNING
		self._thread = threading.Thread(target=self._pump, args=(term, generation),
										name="stream-pump", daemon=True)
		self._thread.start()
		return True

	@property
	def alive(self):
		return self.status == RUNNING

	@property
	def pending(self):
		"""True when the pump queued output the draw thread has not fed yet.

		The launcher loop uses it to skip an idle repaint and to paint as soon
		as the child writes, instead of on a fixed tick (#143).
		"""
		return not self._queue.empty()

	def poll(self):
		"""Next queued chunk, or None when the child has not written more."""
		try:
			return self._queue.get_nowait()
		except queue.Empty:
			return None

	def feed(self):
		"""Drain the queue into the screen; return how many bytes were consumed."""
		total = 0
		chunks = 0
		while True:
			chunk = self.poll()
			if chunk is None:
				if total and trace.enabled():
					trace.log("feed", bytes=total, chunks=chunks)
				return total
			if self.screen is not None:
				self.screen.feed(chunk)
			trace.dump("child", chunk)
			total += len(chunk)
			chunks += 1

	def write(self, data):
		"""Forward bytes to the child; False when it is not running.

		Liveness is checked before the call but the child can exit in the gap,
		so the transport write is guarded too: a closed pty comes back as a
		failed `True`/`False` write, never as an exception out of the launcher,
		and the session transitions to `exited` so the remaining buffered keys
		are dropped instead of retried.
		"""
		if not isinstance(data, (bytes, bytearray)):
			raise TypeError("session.write() takes bytes, not "
							+ type(data).__name__)
		if self.status != RUNNING:
			return False
		term = self._term
		if term is None:
			return False
		try:
			sent = term.write(bytes(data))
		except (EOFError, OSError):
			sent = False
		if sent is False:
			if self.status == RUNNING:
				self.status = EXITED
			return False
		return True

	def resize(self, columns, lines):
		"""Resize the screen and the child's pty together."""
		if self.screen is not None:
			self.screen.resize(columns, lines)
		if self.status != RUNNING or self._term is None:
			return False
		self._term.resize(columns, lines)
		return True

	def kill_tree(self, wait=False):
		"""Kill the child and its children, off the calling thread by default."""
		if self.status != RUNNING:
			return
		self.status = KILLED
		killer = threading.Thread(target=self._kill, name="stream-kill", daemon=True)
		killer.start()
		if wait:
			killer.join(self._grace + _CLOSE_TIMEOUT)

	def close(self, blocking=False):
		"""Close (and reap) the transport; non-blocking unless asked."""
		if self._term is None:
			return
		if self.status == RUNNING:
			self.status = KILLED
		self._closer = threading.Thread(target=self._close_transport,
									   name="stream-close", daemon=True)
		if blocking:
			self._close_transport()
		else:
			self._closer.start()

	def wait_closed(self, timeout=_CLOSE_TIMEOUT):
		"""Join the pump and closer threads; False if either outlives `timeout`."""
		for thread in (self._thread, self._closer):
			if thread is not None and thread.is_alive():
				thread.join(timeout)
				if thread.is_alive():
					return False
		return True

	def _discard(self):
		"""Drop the previous transport and grid so a restart has no stale state.

		Called at the top of `start()` and never on a running session (that
		raises first), so a failed restart leaves `_term` and `screen` empty and
		the pane paints its error instead of the last run's frozen grid.
		"""
		self.screen = None
		term, self._term = self._term, None
		if term is not None:
			try:
				term.close(force=True)
			except Exception:
				pass

	def _enqueue(self, chunk):
		"""Queue one chunk, dropping the oldest when the bound is reached."""
		while True:
			try:
				self._queue.put_nowait(chunk)
				return
			except queue.Full:
				try:
					self._queue.get_nowait()
					self.dropped += 1
				except queue.Empty:
					continue

	def _pump(self, term, generation):
		received = 0
		try:
			while generation == self._generation:
				chunk = term.pump()
				if chunk:
					if generation != self._generation:
						return
					received += len(chunk)
					self._enqueue(chunk)
					continue
				if not term.alive():
					break
				time.sleep(_PUMP_PAUSE)
		except Exception as error:  # the reader boundary must not strand status
			if generation == self._generation and self.status == RUNNING:
				self.status = EXITED
				self.error = str(error)
			return
		if generation != self._generation:
			return
		if self.status == RUNNING and received == 0:
			self.status = START_FAILED
			self.error = "the command exited without producing output"
		elif self.status == RUNNING:
			self.status = EXITED

	def _kill(self):
		term = self._term
		pid = getattr(term, "pid", None)
		if os.name == "nt" and pid is not None:
			self._taskkill(pid)
			if self._survives(term):
				self._taskkill(pid, force=True)
				self._survives(term)
			self._close_transport()
			return
		self._close_transport(force=False)

	def _taskkill(self, pid, force=False):
		command = ["taskkill", "/PID", str(pid), "/T"]
		if force:
			command.append("/F")
		try:
			self._runner(command, stdout=subprocess.DEVNULL,
						 stderr=subprocess.DEVNULL, check=False)
		except OSError:
			pass

	def _survives(self, term):
		"""Wait up to the grace for the child to die; True when it still lives."""
		deadline = time.monotonic() + self._grace
		while time.monotonic() < deadline:
			if not term.alive():
				return False
			time.sleep(min(_PUMP_PAUSE, max(0.0, deadline - time.monotonic())))
		return True

	def _close_transport(self, force=True):
		term, self._term = self._term, None
		if term is None:
			return
		try:
			term.close(force=force)
		except Exception:
			pass
