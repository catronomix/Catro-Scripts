# Launcher streaming pane: run an embedded child on a pty, keys in, output live
"""
			LAUNCHER STREAM
			===============
Always-stream for embedded runs (#112): the launcher never captures a run into
a text blob. `_stream_run()` spawns `program.stream.Session` on the command's
argv and switches to `mode == "stream"`; every frame `paint()` drains what the
child has written, blits the `tui.vtscreen` region and repaints the pane, so
fullscreen TUIs keep working un-degraded.

Input is char-forward by default: `_stream_key()` encodes one token through
`tui.vtinput` and writes it to the child, so no batching or coalescing happens
while the session is live. The two local kill chords (`pause`, `ctrl-q`) are
checked first and never forwarded - they kill the child tree immediately. A
plain Pause is the chord too because a Windows terminal cannot report Ctrl on
that scan code; with VT input on, the console emits Pause as the SUB byte, the
same one Ctrl-Z produces, so Ctrl-Z is the chord on that path (#144). Ctrl-Pause
never becomes a key token at all (Windows raises
CTRL_BREAK), so `on_break()` is the hook `tui.console_break` calls to kill the
same child from that control event. `tui.bottomline` carries the running hint.

When the child ends (exit or kill) the pane keeps the screen for review:
UP/DOWN, PgUp/PgDn, Home and End scroll the `VTScreen` history; only LEFT and
ESC leave the pane for the launcher. ENTER and SPACE are inert there on
purpose (#145): a held ENTER is one repeat burst, so the keys still queued
when the exit is noticed are dropped once and the rest can never fall through
to the browse pane and run the item a second time. The pane paints no hint row
of its own: both the running hint and the exit line come from `tui.bottomline`,
so the child's grid gets the whole panel interior. A start failure is owned
here too: the pane paints the transport error and a "Run in shell" button, and
pressing it returns the `shell-run` choice so the launcher exits and runs the
command in the shell directly.

Mouse input follows the pane border: a press, wheel notch or motion inside the
child's grid is re-encoded as an SGR sequence and written to the child - but
only while the child's own `VTScreen` shows it enabled mouse reporting (and SGR
encoding). Anything outside the grid is dropped while the session is live, so
the menu and buttons can neither move the selection nor start another run
mid-stream (#137).
"""

import sys
import time

import tui
import tui.mouse
import tui.trace

from program import dispatch, stream, stream_options
from program.tui_browse import _ink
from program.tui_state import _flag, remember
from tui import config, vtinput

FRAME_PAUSE = 0.05  # seconds a live frame waits for one key before repainting
_SCROLL_KEYS = ("up", "down", "pageup", "pagedown", "home", "end")


def _embedded(item):
	"""Whether the item's `[tui]` toggle asks for output in the right pane."""
	return _flag(item.get("terminal", "inline") + "_terminal", False)


def _item_for(state, kind, name):
	"""The item a returned run tuple names."""
	for item in state["items"]:
		if item["kind"] == kind and item["id"] == name:
			return item
	return None


def _child_size(width, height):
	"""The child's pty size: the panel interior between its two rules."""
	return max(1, width - 2), max(1, height - 2)


def _initial_size(state):
	"""The pane size from the last painted frame, before the first resize."""
	return _child_size(state.get("right_width") or 60,
					   state.get("right_height") or 20)


def _stream_run(state, choice):
	"""Open the streaming pane for one run; False keeps the shell-run path.

	A fresh `Session` is built for every run, so a previous screen or error can
	never leak into a restart and a start failure has no stale grid to paint.
	"""
	if (state.get("stream") or {}).get("session") is not None:
		# A chrome click can start another run from inside the pane; close the
		# live session first so its transport is never orphaned.
		_leave(state)
	_, kind, name, extra = choice
	item = _item_for(state, kind, name)
	if item is None or not _embedded(item):
		return False
	columns, lines = _initial_size(state)
	session = stream.Session(scrollback=stream_options.scrollback())
	argv = (dispatch.command("action", ["run", name, *extra])
			if kind == "action" else dispatch.command(name, extra))
	if argv is None:
		session.status = stream.START_FAILED
		session.error = 'script "{}" not found'.format(name)
	else:
		session.start(argv, columns, lines)
	state["stream"] = {"session": session, "choice": choice, "id": name,
					   "scroll": None, "page": lines, "size": None,
					   "dirty": True, "status": None, "painted": None,
					   "cursor": None, "frame_key": None,
					   "exit_seen": False}
	state["mode"] = "stream"
	state["pane"] = "right"
	if not remember(kind, name):
		sys.stderr.write(tui.status(
			"warn", "Could not save history to " + str(config.path())) + "\n")
	return True


def _leave(state):
	"""Return to the launcher and let the transport wind down off-frame."""
	info = state.get("stream") or {}
	session = info.get("session")
	if session is not None:
		session.close()
	state["stream"] = None
	state["mode"] = "browse"
	state["pane"] = "left"


def _shell_run(state):
	"""The exit-to-shell choice: the launcher runs it after leaving the TUI."""
	_, kind, name, extra = state["stream"]["choice"]
	state["stream"] = None
	state["mode"] = "browse"
	state["pane"] = "left"
	return ("shell-run", kind, name, extra)


def _scroll(info, session, key):
	"""Move the review viewport; reaching the bottom re-latches tail-follow."""
	page = max(1, info.get("page") or 1)
	total = session.screen.total if session.screen is not None else 0
	last = max(0, total - page)
	info["dirty"] = True
	if key == "home":
		offset = 0
	elif key == "end":
		info["scroll"] = None
		return
	else:
		offset = last if info.get("scroll") is None else int(info["scroll"])
		offset += {"up": -1, "down": 1, "pageup": -page, "pagedown": page}[key]
	info["scroll"] = None if offset >= last else max(0, offset)


def _drop_pending():
	"""Discard every key already queued, without coalescing or acting on it."""
	tui.keys.drain(lambda: tui.keys.read_key(timeout=0))


def _discard_at_exit(info):
	"""Drop the held-key backlog once, on the frame that notices the exit.

	The keys buffered before the child died belong to the console the user was
	watching; replaying them into the review pane (or worse, into browse after
	it leaves) is what could press ENTER again (#145).
	"""
	if info.get("exit_seen"):
		return
	info["exit_seen"] = True
	_drop_pending()


def _stream_key(state, key):
	"""One pane key: kill chords first, then child bytes, then review keys."""
	info = state.get("stream")
	if info is None:
		state["mode"] = "browse"
		return None
	session = info["session"]
	if session.status == stream.START_FAILED:
		if key in ("enter", "space"):
			return _shell_run(state)
		if key in ("esc", "left", "q"):
			_leave(state)
		return None
	data = vtinput.encode(key)
	if data is vtinput.KILL:
		session.kill_tree()
		return None
	if session.alive:
		if data:
			session.write(data)
		return None
	_discard_at_exit(info)
	if key in _SCROLL_KEYS:
		_scroll(info, session, key)
		return None
	if key in ("esc", "left"):
		# A held ESC/LEFT repeats into browse the same way ENTER would; the
		# pane is being left, so nothing queued for it may act there.
		_drop_pending()
		_leave(state)
	return None


def on_break(state):
	"""A console Ctrl-Pause: kill the live child; True when it was handled.

	Called from the console control thread, so it only flips the session into
	its kill path (`kill_tree` starts its own daemon thread). Without a live
	stream the event is left to the default handler.
	"""
	session = (state.get("stream") or {}).get("session")
	if session is None or not session.alive:
		return False
	session.kill_tree()
	return True


def _stream_mouse(state, event):
	"""Forward one mouse event to the child; True when it was consumed.

	Only a live child that enabled SGR mouse reporting gets the event, and only
	when the pointer is inside its grid. Coordinates are translated from the
	host frame to the pane interior, so the child hit-tests its own cells.
	False means "chrome": the caller falls back to the launcher's mouse handler.
	"""
	info = state.get("stream") or {}
	session = info.get("session")
	if session is None or not session.alive or session.screen is None:
		return False
	if not session.screen.mouse_sgr:
		return False
	origin = info.get("origin")
	size = info.get("size")
	if origin is None or size is None:
		return False
	kind, x, y, modifiers = event
	column, line = x - (origin[0] + 1), y - (origin[1] + 1)
	if not (0 <= column < size[0] and 0 <= line < size[1]):
		return False
	data = tui.mouse.encode((kind, column, line, modifiers))
	if not data:
		return False
	session.write(data.encode("utf-8"))
	return True


def _ensure_size(session, info, columns, lines):
	"""Resize the child when the pane's interior changed."""
	if info.get("size") == (columns, lines):
		return
	tui.trace.log("resize", columns=columns, lines=lines,
				  previous=str(info.get("size")))
	info["size"] = (columns, lines)
	info["painted"] = None
	session.resize(columns, lines)


def due(state, session):
	"""Whether a live pane's next frame could differ from the last one (#143).

	An idle pane returns False, so the launcher loop skips the whole draw
	instead of repainting an unchanged grid at the tick rate.
	"""
	info = state.get("stream") or {}
	return bool(info.get("dirty") or state.get("canvas") is None
				or info.get("status") != session.status
				or session.pending)


def paint(canvas, state, x, y, width, height, cap, blit):
	"""Paint the streaming pane: frame, live grid, or the start-failure button."""
	started = time.monotonic()
	info = state["stream"]
	session = info["session"]
	info["origin"] = (x, y)
	columns, lines = _child_size(width, height)
	_ensure_size(session, info, columns, lines)
	if session.screen is not None:
		# Drain even after exit: the last chunks (a final line, an error) are
		# queued before the pump notices the child is gone.
		session.feed()
	rows = max(0, height - 2)
	frame_key = (canvas, x, y, width, height, cap.level, info["id"])
	redrawn = info.get("frame_key") != frame_key
	if redrawn:
		# The frame is static chrome: paint it once per canvas/geometry, not
		# on every live frame that only repaints the child's cells.
		info["frame_key"] = frame_key
		frame = tui.panel("TERMINAL: " + info["id"], [""] * rows, width=width,
						  cap=cap, active=True)
		for offset, line in enumerate(frame.splitlines()[:height]):
			blit(canvas, x, y + offset, line, width)
	if session.status == stream.START_FAILED:
		_paint_failure(canvas, session, x + 1, y + 1, width - 2, rows, cap, blit)
		_trace_paint(info, session, None, started, redrawn, None, None)
		return
	page = max(1, min(lines, rows))
	info["page"] = page
	if session.screen is not None:
		screen = session.screen
		total = screen.total
		last = max(0, total - page)
		offset = info.get("scroll")
		if offset is None:
			offset = last
		else:
			offset = max(0, min(int(offset), last))
			if offset >= last:
				info["scroll"] = None  # re-latch tail-follow at the bottom
		only = _dirty_rows(canvas, info, screen, width, page, offset, last,
						   cap.level)
		cursor = _cursor_row(session)
		if only is not None:
			old = info.get("cursor")
			if old is not None:
				only.add(old)
			if cursor is not None:
				only.add(cursor)
		screen.blit(canvas, x + 1, y + 1, width - 2, page,
					offset=offset, level=cap.level, only=only)
		if page >= screen.screen.lines:
			screen.screen.dirty.clear()
		if offset == last:
			info["cursor"] = cursor
			_draw_cursor(canvas, session, x + 1, y + 1, width - 2, page, cap)
		_trace_paint(info, session, only, started, redrawn, page, offset)


def _trace_paint(info, session, only, started, redrawn, page, offset):
	"""One trace line per pane paint: what was asked, drawn and how long."""
	if not tui.trace.enabled():
		return
	screen = getattr(session, "screen", None)
	grid = getattr(screen, "screen", None)
	tui.trace.log(
		"pane", id=info["id"], status=session.status,
		frame="redraw" if redrawn else "keep",
		dirty="full" if only is None else len(only),
		page=page, offset=offset,
		lines=None if grid is None else grid.lines,
		hist=None if grid is None else len(grid.history.top),
		ms=round((time.monotonic() - started) * 1000, 2))


def _cursor_row(session):
	"""The grid row the child's cursor sits on, or None while it is hidden."""
	if session.status != stream.RUNNING or session.screen is None:
		return None
	cursor = session.screen.cursor
	return None if cursor is None else cursor[1]


def _dirty_rows(canvas, info, screen, width, page, offset, last, level):
	"""The grid rows this frame must repaint, or None for the full viewport.

	A tail view of an unchanged pane reuses pyte's dirty-row set, so only the
	rows the child wrote are blitted. Scrolling, a resize, a new canvas or a
	colour-level change repaints every row.
	"""
	geometry = (canvas, screen, width, page, offset, last, level)
	previous = info.get("painted")
	info["painted"] = geometry
	if previous != geometry or offset != last:
		return None
	return set(screen.screen.dirty)


def _draw_cursor(canvas, session, x, y, width, height, cap):
	"""Paint the child's cursor as a reverse-video cell on the tail view."""
	cursor = session.screen.cursor if session.status == stream.RUNNING else None
	if cursor is None or cursor[0] >= width or cursor[1] >= height:
		return
	cell = session.screen.screen.buffer[cursor[1]][cursor[0]].data or " "
	canvas.draw_char(x + cursor[0], y + cursor[1], cell,
					 tui.palette.prefix(reverse=True, cap=cap))


def _paint_failure(canvas, session, x, y, width, rows, cap, blit):
	"""The start-failure surface: the transport message plus its button."""
	blit(canvas, x, y, tui.status(
		"error", "Could not start the terminal", width=width,
		bg="bg-inside", cap=cap), width)
	lines = tui.wrap(session.error or "the command could not be started",
					 max(1, width - 1))
	for offset, line in enumerate(lines[:max(0, rows - 3)]):
		blit(canvas, x, y + 1 + offset, _ink(line, cap), width)
	button = min(y + rows - 1, y + len(lines[:max(0, rows - 3)]) + 2)
	blit(canvas, x, button, tui.button("Run in shell", focused=True, cap=cap),
		 width)
