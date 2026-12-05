# Launcher options pane
"""
			LAUNCHER OPTIONS
			================
The options pane's seven controls and their key handling: the Theme look, the
two embedded-terminal toggles, the scrollback cap, print history, the editor
command, and Save history with its limit. A single Close/Revert button row
finishes the pane: Close always saves before leaving, Revert restores the
last-saved values, and there is no Cancel (nothing to cancel - Close is the
only way out and it persists). Persists `config.ini [tui]` through
`tui.config` and the theme look through `tui.theme_engine`.

Every value field is a `tui.TextField` and every check a `tui.CheckField` -
the same widgets the args screen renders - so the input style is shared, not
re-implemented here.
"""

import tui
import tui.theme_engine

from program import stream_options
from program.tui_browse import _back, _ink
from program.tui_state import HISTORY_LIMIT, OPTION_DEFAULTS, _flag
from tui import config

LOOKS = ("soft", "light", "dark")


def _options_rows(state, width, cap):
	"""The options pane's controls, in display order.

	Every control owns exactly one row: Theme, the two embedded-terminal
	toggles, the embedded scrollback cap, Print command history, the editor
	command, Save history with its limit, and the Close/Revert buttons.
	The width-dependent fields are sized from the pane interior so the row
	never spills past the frame.
	"""
	options = state.get("options")
	if options:
		return options
	look = tui.palette.look()
	index = LOOKS.index(look) if look in LOOKS else 0
	# The row lives between the marker and the frame's right border, so its
	# whole content has `width - 4` columns; a narrow pane must shrink the
	# fields instead of letting the row paint over the border (#148).
	cell = max(0, width - 4)
	editor_label = "Preferred editor: "
	editor_suffix = " <script filename>"
	room = cell - 2 - len(editor_label)
	if room - len(editor_suffix) < 2:
		# The trailing hint is the first thing to go: without room for a
		# two-cell box the closing bracket would fall past the frame.
		editor_suffix = ""
	editor_width = max(2, room - len(editor_suffix))
	scrollback_width = max(2, min(stream_options.FIELD_WIDTH,
								  cell - 2 - len(stream_options.LABEL)))
	limit_width = 6
	options = {"rows": None, "focus": 0, "editing": False}
	options["rows"] = [
		{"kind": "select", "key": "theme", "label": "Theme",
		 "widget": tui.SelectField(0, 0, LOOKS, index=index, cap=cap)},
		{"kind": "check", "key": "inline_terminal",
		 "widget": tui.CheckField(
			 0, 0, "Inline scripts: use embedded terminal",
			 _flag("inline_terminal", False), cap=cap)},
		{"kind": "check", "key": "tui_terminal",
		 "widget": tui.CheckField(
			 0, 0, "TUI scripts: use embedded terminal",
			 _flag("tui_terminal", False), cap=cap)},
		{"kind": "scrollback", "key": "scrollback",
		 "control": stream_options.ScrollbackControl(
			 cap=cap, width=scrollback_width)},
		{"kind": "check", "key": "print_history",
		 "widget": tui.CheckField(
			 0, 0, "Print command history on close",
			 _flag("print_history", False), cap=cap)},
		{"kind": "text", "key": "editor", "label": editor_label,
		 "suffix": editor_suffix,
		 "widget": tui.TextField(
			 0, 0, config.get("tui", "editor", ""),
			 width=editor_width, cap=cap)},
		{"kind": "history", "key": "save_history", "selected": 0,
		 "widget": tui.CheckField(
			 0, 0, "Save history", _flag("save_history", True), cap=cap),
		 "limit": tui.TextField(
			 0, 0, config.get("tui", "history_limit", str(HISTORY_LIMIT)),
			 width=limit_width,
			 validator=lambda value: value.isdigit() and int(value) > 0,
			 cap=cap)},
		{"kind": "buttons", "key": "actions", "selected": 0,
		 "buttons": [("close", tui.Button(0, 0, "Close", cap=cap)),
					 ("revert", tui.Button(0, 0, "Revert", cap=cap))]},
	]
	for row in options["rows"]:
		if row["kind"] == "scrollback":
			# The scrollback field rides the generic editing path like a text
			# row; its control is kept for save()/revert().
			row["widget"] = row["control"].field
	state["options"] = options
	return options


def _options_reset(state):
	"""Drop pending edits so the next draw reloads them from disk."""
	state["options"] = None


def _options_save(state):
	"""Persist every pending control; True only when all writes succeeded."""
	options = state.get("options") or {}
	ok = True
	values = {}
	for row in options.get("rows") or []:
		key = row["key"]
		if row["kind"] == "check":
			values[key] = "1" if row["widget"].value else "0"
		elif row["kind"] == "text":
			values[key] = row["widget"].value.strip()
		elif row["kind"] == "select":
			values[key] = row["widget"].selected()
		elif row["kind"] == "history":
			values[key] = "1" if row["widget"].value else "0"
			values["history_limit"] = row["limit"].value.strip()
	for key, value in values.items():
		if key == "theme":
			if value != tui.palette.look():
				try:
					ok = tui.theme_engine.set_selection(look=value) and ok
				except tui.theme_engine.ThemeError:
					ok = False
		elif key in OPTION_DEFAULTS:
			ok = config.set("tui", key, value) and ok
	for row in options.get("rows") or []:
		if row["kind"] == "scrollback":
			ok = row["control"].save() and ok
	state["saved"] = ok
	if ok:
		_options_reset(state)
	return ok


def _options_close(state):
	"""Close always saves first; a failed save keeps the pane open."""
	if _options_save(state):
		_back(state)
	return None


def _options_rows_body(state, width, cap):
	"""One row per control: marker, label text and the widgets on that row."""
	options = _options_rows(state, width, cap)
	focus = options["focus"]
	rows = []

	def add(control, line, widgets, focused):
		rows.append({"line": _ink(line, cap), "widgets": widgets,
					 "focused": focused, "control": control})

	for index, control in enumerate(options["rows"]):
		kind = control["kind"]
		focused = index == focus
		marker = "> " if focused else "  "
		if kind == "select":
			label = marker + control["label"] + ": "
			add(control, label, [(control["widget"], len(label))], focused)
			continue
		if kind == "check":
			add(control, marker, [(control["widget"], 2)], focused)
			continue
		if kind == "text":
			prefix = marker + control["label"]
			field = control["widget"]
			line = prefix + " " * field.width + control["suffix"]
			add(control, line, [(field, len(prefix))], focused)
			continue
		if kind == "scrollback":
			# Label + field only: the control owns no buttons, so no second
			# Save/Revert pair can render (or be clicked) after the field.
			field = control["widget"]
			prefix = marker + stream_options.LABEL
			add(control, prefix + " " * field.width,
				[(field, len(prefix))], focused)
			continue
		if kind == "history":
			check, limit = control["widget"], control["limit"]
			line = (marker + " " * check.width + " [ "
					+ " " * limit.width + " ]")
			add(control, line,
				[(check, 2, focused and control["selected"] == 0),
				 (limit, 2 + check.width + 3,
				  focused and control["selected"] == 1)], focused)
			continue
		indent = 2
		widgets = []
		for position, (_, button) in enumerate(control["buttons"]):
			widgets.append((button, indent,
							focused and position == control["selected"]))
			indent += button.width + 2
		add(control, marker, widgets, focused)
	rows.append({"line": "", "widgets": [], "focused": False,
				 "control": None})
	if state.get("saved") is False:
		rows.append({"line": tui.status(
			"warn", "Could not save to " + str(config.path()),
			width=width - 6, bg="bg-inside", cap=cap), "widgets": [],
			"focused": False, "control": None})
	elif state.get("saved"):
		rows.append({"line": tui.status(
			"info", "Saved to " + str(config.path()),
			width=width - 6, bg="bg-inside", cap=cap), "widgets": [],
			"focused": False, "control": None})
	return rows


def _cycle_text(widget, token):
	"""Feed one token to a TextField, beginning the edit on the first key.

	Returns the field's editing state so the pane can track the open draft:
	the first printable key opens the field (starting the blink and making
	ESC cancel), while a key that cannot edit leaves it closed.
	"""
	if not widget.editing and len(token) == 1 and token.isprintable():
		widget.begin()
		widget.value = ""
		widget.cursor = 0
	widget.key(token)
	return widget.editing


def _options_key(state, key):
	options = _options_rows(state, state.get("right_width", 60),
							state.get("cap") or tui.detect())
	rows = options["rows"]
	if options.get("editing"):
		row = rows[options["focus"]]
		widget = row["limit"] if row["kind"] == "history" else row["widget"]
		if key in ("tab", "shift-tab", "up", "down"):
			# TAB/UP/DOWN leave the field once the draft commits; an invalid
			# one keeps the field open (with its error) instead of trapping a
			# half-open editor behind a moved focus.
			if not widget.commit():
				return None
			options["editing"] = False
		else:
			widget.key(key)
			# ESC cancels the draft in place (it does not close the pane) and
			# a rejected Enter stays in the field; typing keeps it open.
			options["editing"] = widget.editing
			return None
	if key == "esc":
		# Closing the pane always saves; there is no Cancel.
		return _options_close(state)
	if key in ("up", "down"):
		step = -1 if key == "up" else 1
		options["focus"] = (options["focus"] + step) % len(rows)
		return None
	if key in ("tab", "shift-tab"):
		step = 1 if key == "tab" else -1
		options["focus"] = (options["focus"] + step) % len(rows)
		return None
	row = rows[options["focus"]]
	if key == "left":
		if row["kind"] == "select":
			row["widget"].cycle(-1)
		elif row["kind"] == "buttons" and row["selected"] > 0:
			# LEFT walks the button row back before it means "leave": only the
			# leading button sends LEFT back to the menu (#149).
			row["selected"] -= 1
		else:
			_back(state)
		return None
	kind = row["kind"]
	if kind == "scrollback":
		# The field is driven directly; UP/DOWN/TAB/ESC were handled above, so
		# LEFT leaves the pane like every other row instead of moving a
		# per-row button selection.
		if key in ("enter", "space"):
			row["control"].key(key)
			options["editing"] = True
		elif len(key) == 1 and key.isprintable():
			row["control"].key(key)
			options["editing"] = True
		return None
	if kind == "select":
		if key in ("enter", "space", "right"):
			row["widget"].cycle(1)
		return None
	if kind == "check":
		if key in ("enter", "space", "right"):
			row["widget"].toggle()
		return None
	if kind == "text":
		if key in ("enter", "space"):
			row["widget"].begin()
			options["editing"] = True
			return None
		_cycle_text(row["widget"], key)
		options["editing"] = row["widget"].editing
		return None
	if kind == "history":
		if key == "right":
			row["selected"] = (row["selected"] + 1) % 2
			return None
		if row["selected"] == 0:
			if key in ("enter", "space"):
				row["widget"].toggle()
			return None
		if key in ("enter", "space"):
			row["limit"].begin()
			options["editing"] = True
		else:
			_cycle_text(row["limit"], key)
			options["editing"] = row["limit"].editing
		return None
	if key == "right":
		row["selected"] = (row["selected"] + 1) % len(row["buttons"])
	elif key in ("enter", "space"):
		return _options_press(state, row)
	return None


def _options_press(state, row):
	"""Run the selected Close/Revert button."""
	action = row["buttons"][row["selected"]][0]
	if action == "close":
		_options_close(state)
	else:
		# Revert restores last-saved values: drop the drafts, reload on draw.
		_options_reset(state)
		state["saved"] = None
	return None
