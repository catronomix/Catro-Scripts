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
	ESC		back out of a pane, or leave the launcher; returns from output
	Q		leave the launcher (except while a text field is editing)
	TAB		switch panes
	UP/DOWN/PgUp/PgDn/HOME/END  scroll the captured output after a run

The `[tui] inline_terminal` / `tui_terminal` options switch a run from "leave
the launcher and exit to the shell" to "capture the output and paint it in the
right pane", matched to whether the script imports `tui`.

Options and history panes read and write `config.ini` through `tui.config`;
the options Theme control writes `theme.ini` through `tui.theme_engine`.
Returning `None` means "leave with status 0"; a `("run", kind, id, argv)` tuple
is the selection the launcher hands to `program.dispatch`, carrying the argv the
args screen's checks and fields describe.

The frame lives in `program.tui_paint`, the panes in `tui_browse`,
`tui_options`, `tui_args` and `tui_output`, and their shared state in
`tui_state`; this module owns the fullscreen loop and the `handle()` dispatch.
"""

import sys

import tui
import tui.mouse

from program import dispatch
from program.tui_args import (_args_argv, _args_key, _args_panel,
							  _args_rows_body, _missing_required,
							  _required_mark, _right_widget, _split_args)
from program.tui_browse import (_ARG, _TUI_IMPORT, _action_item, _activate,
								_arg_spec, _arguments, _back, _browse_key,
								_browse_rows, _field_hint, _help_rows,
								_history_key, _history_rows, _ink, _item_args,
								_leave_pane, _move, _move_history, _row,
								_runs_immediately, _script_item,
								_special_item, _usage, _uses_tui, build_items)
from program.tui_options import (LOOKS, _cycle_text, _options_key,
								 _options_press, _options_reset,
								 _options_rows, _options_rows_body,
								 _options_save)
from program.tui_output import (_embedded, _embedded_run, _item_for,
								_output_body, _output_key, _output_offset,
								_output_rows)
from program.tui_paint import (FOOTER, LEFT_MAX, LEFT_MIN, MIN_HEIGHT,
							   MIN_WIDTH, _ANSI, _background, _blit, _entries,
							   _left_sections, _paint_left, _paint_panel,
							   _paint_right, _section_heights, _section_rows,
							   draw)
from program.tui_state import (EDITOR_CHAIN, HISTORY_KEY, HISTORY_LIMIT,
							   OPTION_DEFAULTS, _ensure, _flag,
							   _history_limit, _print_history, _split_token,
							   edit_file, editor_command, history, remember)
from tui import config


def handle(state, key):
	"""Apply one key token; returns a run/edit tuple, `quit`, or None."""
	_ensure(state)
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
	if mode == "output":
		return _output_key(state, key)
	if mode == "options":
		return _options_key(state, key)
	if mode == "args":
		return _args_key(state, key)
	if mode == "history":
		return _history_key(state, key)
	return _browse_key(state, key)


def _mouse(state, event):
	"""Mouse press/wheel: select and activate left rows, drive right widgets."""
	kind, x, y = event[0], event[1], event[2]
	if kind in ("wheel-up", "wheel-down"):
		step = -1 if kind == "wheel-up" else 1
		if x < state.get("left_width", 0):
			_move(state, step)
		elif state.get("help"):
			state["help_scroll"] = max(0, state["help_scroll"] + step * 3)
		elif state.get("mode") == "history":
			_move_history(state, step)
		elif state.get("mode") == "options":
			options = state.get("options")
			if options:
				options["focus"] = (options["focus"] + step) % len(
					options["rows"])
		return None
	if kind not in ("press", "double"):
		return None
	if x < state.get("left_width", 0):
		owner = state.get("left_hits", {}).get(y)
		if owner is None:
			return None
		state["focus"] = owner
		state["pane"] = "left"
		return _activate(state)
	for widget, row in state.get("right_widgets", []):
		if widget.hit_test(x, y):
			return _right_widget(state, row, widget, x, y)
	hit = state.get("right_hits", {}).get(y)
	if hit is not None and state.get("mode") == "history":
		state["history_focus"] = hit
		state["pane"] = "right"
		kind_name, name = _split_token(state["history"][hit])
		if kind_name in ("script", "action"):
			return ("run", kind_name, name, [])
	return None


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
		"output": None,
	}
	result = None
	with tui.Screen() as screen, tui.keys.raw_mode(), \
			tui.mouse.reporting(screen.stream):
		while True:
			draw(screen, state, cap)
			# One frame consumes the whole backlog: a held arrow repeats into
			# the buffer, and coalesce() keeps the latest step per axis so the
			# cursor stops where the user let go instead of replaying it.
			batch = tui.keys.drain(lambda: tui.keys.read_key(timeout=0),
								   first=tui.keys.read_key())
			for key in batch:
				result = handle(state, key)
				if result == "quit":
					_print_history(cap)
					return None
				if isinstance(result, tuple):
					if _embedded_run(state, result):
						result = None
						cap = tui.detect()
						continue
					break
				cap = tui.detect()
			if isinstance(result, tuple):
				break
	if result[0] == "run" and not remember(result[1], result[2]):
		sys.stderr.write(tui.status(
			"warn", "Could not save history to " + str(config.path())) + "\n")
	_print_history(cap)
	return result
