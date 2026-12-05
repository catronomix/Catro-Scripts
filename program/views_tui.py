# Fullscreen launcher TUI
"""
			CATRO-SCRIPTS FULLSCREEN LAUNCHER
			================================
The view a bare `catro-scripts` opens on a terminal: a masthead, a thin left
column of script and action buttons plus the utility rows, and a right pane that
explains the focused item: a script gets its description, usage, argument
checklist and exact command line; a saved action is read-only and shows its name,
description and stored command. Everything paints through `tui` chrome/widgets
on a `Canvas`, so
the palette, colour levels, ASCII fallback, themes and mouse reporting apply
unchanged.

Keys:
	UP/DOWN		move through the active pane
	ENTER/SPACE	open a script's args screen, run an action, or press a control
	RIGHT		move into the right pane
	LEFT		back out of the right pane (never quits)
	H		toggle the help page for the focused item
	E		edit the backing file in micro/nano/vim (or [tui] editor)
	ESC		back out of a pane (the options pane saves on close), or
			leave the launcher (forwarded to a child)
	Q		leave the launcher (except while a text field is editing)
	TAB		switch panes
	UP/DOWN/PgUp/PgDn/HOME/END  scroll the embedded pane after a child exits
	LEFT/ESC	the only keys that leave the review pane; ENTER/SPACE are
			inert there so a held key cannot run the item twice (#145)
	MOUSE		hover shades a row; left press selects/activates (a script
			with arguments opens its args screen, one without runs, the
			same as ENTER); right press only selects, showing the short
			help exactly like UP/DOWN and never running; the wheel only
			scrolls the frame under the pointer and never moves the focus;
			while a session streams, only a child that enabled mouse
			reporting receives events inside its grid and the rest is
			dropped; once the child exits the wheel scrolls the finished
			console for review (#137)

The `[tui] inline_terminal` / `tui_terminal` options switch a run from "leave
the launcher and exit to the shell" to "run it on a real pseudo-terminal in the
right pane", matched to whether the script imports `tui`. Embedded runs always
stream: keys are forwarded to the child, the VT screen is repainted every
frame, and PAUSE, Ctrl-Pause (a console CTRL_BREAK event) or Ctrl-Q kills the
child's tree. A start failure shows the transport error with a "Run in shell"
button instead.

Options and history panes read and write `config.ini` through `tui.config`;
the options Theme control writes `theme.ini` through `tui.theme_engine`.
Returning `None` means "leave with status 0"; a `("run", kind, id, argv)` tuple
is the selection the launcher hands to `program.dispatch`, carrying the argv the
args screen's checks and fields describe. `("shell-run", ...)` is the embedded
pane's exit-to-shell button: the launcher leaves the TUI and runs it directly.

The frame lives in `program.tui_paint`, the panes in `tui_browse`,
`tui_options`, `tui_args` and `tui_stream`, and their shared state in
`tui_state`; this module owns the fullscreen loop and the `handle()` dispatch.
"""

import sys
import time

import tui
import tui.mouse
import tui.trace

from program import dispatch
from program.tui_args import (_args_argv, _args_key, _args_panel,
							  _args_rows_body, _missing_required,
							  _required_mark, _right_widget, _split_args)
from program.tui_browse import (_ARG, _TUI_IMPORT, _action_item, _activate,
								_arg_spec, _arguments, _back, _browse_key,
								_browse_rows, _field_hint, _help_rows,
								_history_key, _history_rows, _ink, _item_args,
								_leave_pane, _move, _row,
								_runs_immediately, _script_item,
								_special_item, _usage, _uses_tui, build_items)
from program.tui_options import (LOOKS, _cycle_text, _options_key,
								 _options_press, _options_reset,
								 _options_rows, _options_rows_body,
								 _options_save)
from program.tui_stream import (FRAME_PAUSE as _FRAME_PAUSE,
								_scroll as _stream_scroll, _stream_key,
								_stream_mouse, _stream_run, due as _stream_due,
								on_break as _stream_break)
from program.tui_paint import (LEFT_MAX, LEFT_MIN, MIN_HEIGHT,
							   MIN_WIDTH, _ANSI, _background, _blit, _entries,
							   _left_sections, _paint_left, _paint_panel,
							   _paint_right, _section_heights, _section_rows,
							   draw)
from program.tui_state import (EDITOR_CHAIN, HISTORY_KEY, HISTORY_LIMIT,
							   OPTION_DEFAULTS, _ensure, _flag,
							   _history_limit, _print_history, _split_token,
							   edit_file, editor_command, history, remember)
from tui import config

# One repaint per quarter of the field's half-period keeps the blink even
# without polling faster than the eye needs.
_BLINK_TICK = 0.25

# A live pane paints when the child wrote, but never faster than this: a
# flooding child gets a smooth 60fps at most instead of a spin (#143).
_MIN_FRAME = 1.0 / 60.0


def handle(state, key):
	"""Apply one key token; returns a run/edit tuple, `quit`, or None."""
	_ensure(state)
	# The live pane owns every key first: Ctrl-C, ESC, Q and the movement
	# tokens are forwarded to the child, and only the kill chords stay local.
	# Mouse events are forwarded only inside the child's grid and only when the
	# child enabled reporting; while the session is live every other mouse
	# event is dropped (#137), so a click, wheel notch or hover can never move
	# the selection, open a screen or start another run. Once the child exits
	# the event falls through to the normal handler, so the wheel scrolls the
	# finished console for review.
	if state.get("mode") == "stream":
		event = tui.mouse.parse_token(key)
		if event is not None:
			if _stream_mouse(state, event):
				return None
			info = state.get("stream") or {}
			session = info.get("session")
			if session is not None and not session.alive:
				return _mouse(state, event)
			return None
		return _stream_key(state, key)
	if key == "ctrl-c":
		return "quit"
	event = tui.mouse.parse_token(key)
	if event:
		return _mouse(state, event)
	if key == "ctrl-e":
		return ("edit", state["items"][state["focus"]]["path"]) \
			if state["items"][state["focus"]]["path"] else None
	if state.get("help"):
		if key in ("up", "down", "pageup", "pagedown", "home", "end"):
			step = {"up": -1, "down": 1, "pageup": -10, "pagedown": 10}
			if key in ("home", "end"):
				state["help_scroll"] = 0 if key == "home" else 10 ** 6
			else:
				state["help_scroll"] = max(
					0, state["help_scroll"] + step[key])
			return None
		if key in ("h", "esc", "left"):
			state["help"] = False
		return None

	mode = state.get("mode", "browse")
	if mode == "options":
		return _options_key(state, key)
	if mode == "args":
		return _args_key(state, key)
	if mode == "history":
		return _history_key(state, key)
	return _browse_key(state, key)


def _resize(state, screen):
	"""Force a full repaint and a child resize after a terminal size change.

	`draw()` also notices the new size, but a live pane keeps its grid between
	frames; on a resize the stale grid is dropped here so the next frame is a
	full repaint, and the pane's size cache is cleared so `tui_stream.paint()`
	re-issues the child's pty resize (#119). Returns True when it fired.
	"""
	if not screen.poll_resize():
		return False
	state["canvas"] = None
	info = state.get("stream")
	if info:
		info["size"] = None
	return True


def _draft_field(state):
	"""The widget holding the pane's open draft, or None."""
	mode = state.get("mode")
	if mode == "options":
		options = state.get("options") or {}
		if not options.get("editing"):
			return None
		rows = options.get("rows") or []
		focus = options.get("focus", 0)
		if not 0 <= focus < len(rows):
			return None
		row = rows[focus]
		return (row.get("limit") if row.get("kind") == "history"
				else row.get("widget"))
	if mode == "args":
		panel = state.get("args") or {}
		if not panel.get("editing"):
			return None
		rows = panel.get("rows") or []
		focus = panel.get("focus", 0)
		if not 0 <= focus < len(rows):
			return None
		return rows[focus].get("field")
	return None


def _release_draft(state):
	"""Drop the pane's editing flag once the draft has left its field."""
	if state.get("mode") == "options":
		(state.get("options") or {})["editing"] = False
	elif state.get("mode") == "args":
		(state.get("args") or {})["editing"] = False


def _mouse(state, event):
	"""Mouse press/wheel: select and activate left rows, drive right widgets."""
	kind, x, y = event[0], event[1], event[2]
	if kind == "move":
		# Hover only shades a left-column row; it never moves focus or the
		# marker, and every later move replaces the previous hovered row.
		inside = x < state.get("left_width", 0)
		state["hover"] = (state.get("left_hits", {}).get(y)
						  if inside else None)
		return None
	if kind in ("wheel-up", "wheel-down"):
		# A wheel notch only scrolls the container under the pointer: it never
		# moves the focus or the history selection, so nothing is selected,
		# activated or run by scrolling (#132).
		step = -1 if kind == "wheel-up" else 1
		if x < state.get("left_width", 0):
			_wheel_left(state, y, step)
		elif state.get("help"):
			state["help_scroll"] = max(0, state["help_scroll"] + step * 3)
		elif state.get("mode") == "history":
			state["history_follow"] = False
			state["history_scroll"] = max(
				0, state.get("history_scroll", 0) + step)
		else:
			# A finished console keeps its screen for review; a live child
			# that did not ask for mouse reports follows its own tail.
			info = state.get("stream") or {}
			session = info.get("session")
			if session is not None and not session.alive:
				_stream_scroll(info, session,
							   "down" if step > 0 else "up")
		return None
	if kind == "press-right":
		# The right button is selection only: it moves the highlight and lets
		# the right pane show that row's info, exactly like UP/DOWN. It never
		# opens a screen, runs a row or activates a control.
		if state.get("mode", "browse") == "browse" and not state.get("help") \
				and x < state.get("left_width", 0):
			owner = state.get("left_hits", {}).get(y)
			if owner is not None:
				state["focus"] = owner
				state["pane"] = "left"
				state["args"] = None
				state["scroll_follow"] = {}
		return None
	if kind not in ("press", "double"):
		return None
	draft = _draft_field(state)
	if draft is not None:
		target = next((widget for widget, _ in state.get("right_widgets", [])
					   if widget.hit_test(x, y)), None)
		if target is not draft:
			# Interacting with anything else closes the live field: a valid
			# draft commits (an invalid one stays open, like TAB) and only ESC
			# cancels (#147).
			if not draft.commit():
				return None
			_release_draft(state)
	if x < state.get("left_width", 0):
		owner = state.get("left_hits", {}).get(y)
		if owner is None:
			return None
		state["focus"] = owner
		state["pane"] = "left"
		state["scroll_follow"] = {}
		return _activate(state)
	for widget, row in state.get("right_widgets", []):
		if widget.hit_test(x, y):
			return _right_widget(state, row, widget, x, y)
	hit = state.get("right_hits", {}).get(y)
	if hit is not None and state.get("mode") == "history":
		state["history_focus"] = hit
		state["history_follow"] = True
		state["pane"] = "right"
		kind_name, name = _split_token(state["history"][hit])
		if kind_name in ("script", "action"):
			return ("run", kind_name, name, [])
	return None


def _wheel_left(state, y, step):
	"""Scroll the left frame under row `y`; never move the focus."""
	frames = state.get("left_frames") or {}
	scrolls = state.setdefault("scroll", {})
	follow = state.setdefault("scroll_follow", {})
	for title, (top, bottom, interior, count) in frames.items():
		if not top <= y < bottom:
			continue
		offset = scrolls.get(title, 0) + step
		scrolls[title] = max(0, min(offset, max(0, count - interior)))
		# The viewport stays where the wheel left it until the focus moves.
		follow[title] = False
		return


def _typing(state):
	"""True while a mounted text field is being edited, so the frame ticks.

	A focused field's cursor blinks (#122): the loop must repaint while it is
	active, otherwise the cursor would freeze in whichever phase it was drawn.
	"""
	mode = state.get("mode")
	if mode == "args":
		return bool((state.get("args") or {}).get("editing"))
	if mode != "options":
		return False
	options = state.get("options") or {}
	if options.get("editing"):
		return True
	rows = options.get("rows") or []
	focus = options.get("focus", 0)
	if rows and 0 <= focus < len(rows) and rows[focus].get("kind") == "scrollback":
		return bool(rows[focus]["control"].field.editing)
	return False


def fullscreen(records, actions, cap=None):
	"""Run the launcher until quit or selection; returns a tuple or None."""
	cap = cap or tui.detect()
	state = {
		"items": build_items(records, actions),
		"focus": 0,
		"mode": "browse",
		"pane": "left",
		"history": history(),
		"history_focus": 0,
		"help": False,
		"help_scroll": 0,
		"saved": None,
		"args": None,
		"options": None,
		"stream": None,
	}
	result = None
	with tui.screen.crash_guard(), tui.Screen() as screen, \
			tui.keys.raw_mode(), tui.mouse.reporting(screen.stream), \
			tui.console_break.guard(lambda: _stream_break(state)):
		try:
			while True:
				frame_at = time.monotonic()
				_resize(state, screen)
				session = (state.get("stream") or {}).get("session")
				live = state.get("mode") == "stream" and session is not None
				drew = False
				if not live:
					draw(screen, state, cap)
					drew = True
				elif _stream_due(state, session):
					# An idle pane skips the repaint entirely (#143); the state
					# flags and the queue peek above decide, not a fixed tick.
					state["stream"]["dirty"] = False
					state["stream"]["status"] = session.status
					draw(screen, state, cap)
					drew = True
				if live:
					# Char-forward: a live pane reads one key at a time and never
					# coalesces or replays a burst into the child. Output paints
					# immediately, capped at `_MIN_FRAME` while frames stay
					# cheap; a frame that already outran the cap backs off to
					# the tick, so a heavy child can never spin the loop.
					elapsed = time.monotonic() - frame_at
					timeout = _FRAME_PAUSE
					if session.pending and elapsed < _MIN_FRAME:
						timeout = _MIN_FRAME - elapsed
					key = tui.keys.read_key(timeout=timeout)
					batch = [] if key is None else [key]
					tui.trace.log("tick", live=1, drew=int(drew),
								  wait=round(timeout, 3),
								  ms=round(elapsed * 1000, 2))
				elif _typing(state):
					# An active text field repaints on its blink tick; the key,
					# when one arrives, is consumed normally.
					key = tui.keys.read_key(timeout=_BLINK_TICK)
					batch = [] if key is None else [key]
				else:
					# One frame consumes the whole backlog: a held arrow repeats
					# into the buffer, and coalesce() keeps the latest step per
					# axis so the cursor stops where the user let go instead of
					# replaying it.
					batch = tui.keys.drain(
						lambda: tui.keys.read_key(timeout=0),
						first=tui.keys.read_key())
				for key in batch:
					result = handle(state, key)
					if result == "quit":
						_print_history(cap)
						return None
					if isinstance(result, tuple):
						if result[0] == "shell-run":
							break
						if _stream_run(state, result):
							result = None
							cap = tui.detect()
							continue
						break
					cap = tui.detect()
				if isinstance(result, tuple):
					break
		except KeyboardInterrupt:
			# Ctrl-Break/SIGTERM (tui.screen.crash_guard) leaves quietly
			# instead of dying with the terminal modes still on (#142).
			result = None
		finally:
			# Even when an exit below the `with` fails, put the terminal back.
			screen.restore()
	if isinstance(result, tuple) and result[0] == "run" \
			and not remember(result[1], result[2]):
		sys.stderr.write(tui.status(
			"warn", "Could not save history to " + str(config.path())) + "\n")
	_print_history(cap)
	return result
