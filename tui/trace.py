# Opt-in frame trace: what the pane asked pyte for and what went to the tty
"""
			FRAME TRACE
			===========
`CATRO_TUI_TRACE` turns on one append-only log line per frame event: the dirty
rows a paint asked `blit` for, the cells it painted and its bounds, whether the
pane frame was re-blitted, pyte bytes fed, canvas bytes emitted (full or diff,
with any ED/EL in them) and the frame's duration in ms. It is the seam the
launcher diagnosis (#151/#152) uses: set the variable to a file path, or to
`1` for `%TEMP%/catro-tui-trace-<pid>.log`, run the launcher, read the log.

`CATRO_TUI_TRACE_RAW` additionally dumps the child's pty chunks and every frame
the canvas emits (escapes escaped), so a frame sequence can be replayed into a
terminal emulator offline.

Both are off by default: every hook checks `enabled()` first and returns, so a
normal run pays one environment lookup per hook and writes nothing. The log is
opened lazily on the first event and written under a lock, because the pump
thread records `feed` events next to the draw thread's frames.

Usage:
	CATRO_TUI_TRACE=%TEMP%/pane.log CATRO_TUI_TRACE_RAW=1 catro-scripts
"""
import os
import tempfile
import threading
import time

_LOCK = threading.Lock()
_START = time.monotonic()
_SINK = None
_OPENED = False

_OFF = ("", "0", "false", "no", "off")


def _on(name):
	value = str(os.environ.get(name, "")).strip()
	return value if value.lower() not in _OFF else ""


def enabled():
	"""True when frame tracing is requested."""
	return bool(_on("CATRO_TUI_TRACE"))


def raw_enabled():
	"""True when raw pty/frame dumps are requested too."""
	return bool(_on("CATRO_TUI_TRACE_RAW"))


def _path():
	value = _on("CATRO_TUI_TRACE")
	if value.lower() in ("1", "true", "yes", "on"):
		return os.path.join(tempfile.gettempdir(),
							"catro-tui-trace-{}.log".format(os.getpid()))
	return value


def _sink():
	global _SINK, _OPENED
	if not _OPENED:
		_OPENED = True
		try:
			_SINK = open(_path(), "a", encoding="utf-8", buffering=1)
		except OSError:
			_SINK = None
	return _SINK


def log(event, **fields):
	"""Append one `event k=v ...` line; a no-op unless tracing is enabled."""
	if not enabled():
		return
	parts = ["{:.3f} {}".format(time.monotonic() - _START, event)]
	for key, value in fields.items():
		parts.append("{}={}".format(key, value))
	line = " ".join(parts) + "\n"
	with _LOCK:
		handle = _sink()
		if handle is not None:
			handle.write(line)


def dump(kind, data):
	"""Append one escaped payload line for raw capture; a no-op unless enabled."""
	if not raw_enabled():
		return
	text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
	escaped = (text.replace("\x1b", "\\e").replace("\r", "\\r")
				   .replace("\n", "\\n"))
	log(kind, bytes=len(data), text=escaped)
