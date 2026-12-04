# Launcher arguments pane
"""
			LAUNCHER ARGUMENTS
			==================
The per-script argument screen: a checkbox per flag, a text field per value,
required-value validation, the argv the rows describe, and the key/mouse drive
for the panel and its Run button.
"""

import shlex

import tui

from program.tui_browse import (_arg_spec, _back, _field_hint, _ink,
								_item_args, _leave_pane)
from program.tui_options import _options_press


def _args_panel(state, width, cap):
	"""Per-script argument controls, rebuilt when the focused item changes.

	A value with a flag gets a check row plus a field; a positional has no
	flag, so it is textfield-only (its name labels the row) and can never be
	switched off. Booleans keep the bare check row.
	"""
	item = state["items"][state["focus"]]
	panel = state.get("args")
	if panel and panel.get("id") == item["id"]:
		return panel
	rows = []
	for arg in _item_args(item):
		spec = _arg_spec(arg)
		row = {"name": spec["name"], "spec": spec, "check": None,
				"field": None}
		if spec.get("flag"):
			# Two spare columns hold the missing-required marker.
			row["check"] = tui.CheckField(
				0, 0, spec["name"], False,
				width=max(8, min(24, len(spec["name"]) + 6)), cap=cap)
		if not spec.get("boolean"):
			row["field"] = tui.TextField(
				0, 0, "", width=max(8, width - 31), hint=_field_hint(spec),
				cap=cap)
		rows.append(row)
	run = tui.Button(0, 0, "Run", cap=cap)
	panel = {"id": item["id"], "rows": rows, "run": run, "focus": 0,
			 "editing": False, "error": None}
	state["args"] = panel
	return panel


def _split_args(value):
	"""Split field text into words without eating Windows path backslashes.

	Non-POSIX shlex keeps `\\` literal and honours quotes as grouping, so a
	path like `D:\\Videos\\clip.mp4` survives; the surrounding quotes are then
	stripped. An unbalanced quote makes shlex raise, so the raw text is split
	on whitespace instead of crashing the launcher.
	"""
	try:
		words = shlex.split(value, posix=False)
	except ValueError:
		return value.split()
	stripped = []
	for word in words:
		if len(word) > 1 and word[0] == word[-1] and word[0] in "\"'":
			word = word[1:-1]
		stripped.append(word)
	return stripped


def _args_argv(panel):
	"""The argv the rows describe; field text follows its flag.

	A checked flag row contributes its flag and, when the field holds text, the
	field's words. A positional row always contributes its field's words (an
	empty optional positional contributes nothing). Unchecked flag rows
	contribute nothing.
	"""
	argv = []
	for entry in panel["rows"]:
		spec = _arg_spec(entry.get("spec") or entry["name"])
		field = entry.get("field")
		value = field.value.strip() if field is not None else ""
		words = _split_args(value) if value else []
		if spec.get("flag"):
			if entry.get("check") is None or not entry["check"].value:
				continue
			argv.append(spec["flag"])
			argv.extend(words)
		else:
			argv.extend(words)
	return argv


def _missing_required(panel):
	"""Labels of the required value rows whose field is still empty."""
	missing = []
	for entry in panel["rows"]:
		spec = _arg_spec(entry.get("spec") or entry["name"])
		if not spec.get("required") or entry.get("field") is None:
			continue
		if not entry["field"].value.strip():
			missing.append(entry["name"])
	return missing


def _required_mark(entry):
	"""True when the row is required and still waiting for its value."""
	spec = _arg_spec(entry.get("spec") or entry["name"])
	field = entry.get("field")
	return bool(spec.get("required")) and field is not None \
		and not field.value.strip()


def _args_rows_body(state, width, cap):
	item = state["items"][state["focus"]]
	panel = _args_panel(state, state.get("right_width", 60), cap)
	rows = []
	for line in tui.wrap(item["description"], max(1, width - 6)):
		rows.append({"line": _ink(line, cap), "widgets": [],
					 "focused": False, "control": None})
	if item["usage"]:
		rows.append({"line": "", "widgets": [], "focused": False,
					 "control": None})
		rows.append({"line": _ink("USAGE", cap, fg="header-fg", bold=True),
					 "widgets": [], "focused": False, "control": None})
		for line in item["usage"]:
			rows.append({"line": _ink(
				tui.truncate("  " + line, width - 6), cap), "widgets": [],
				"focused": False, "control": None})
	rows.append({"line": "", "widgets": [], "focused": False,
				 "control": None})
	rows.append({"line": _ink("ARGUMENTS", cap, fg="header-fg", bold=True),
				 "widgets": [], "focused": False, "control": None})
	if not panel["rows"]:
		rows.append({"line": tui.status(
			"info", "No arguments: ENTER runs immediately.",
			width=width - 6, bg="bg-inside", cap=cap), "widgets": [],
			"focused": False, "control": None})
	for index, entry in enumerate(panel["rows"]):
		focused = index == panel["focus"]
		mark = _required_mark(entry)
		widgets = []
		line = _ink("> " if focused else "  ", cap)
		length = 2
		if entry.get("check") is not None:
			# The check label carries the missing-required marker.
			entry["check"].label = entry["name"] + (" *" if mark else "")
			widgets.append((entry["check"], 2))
			line += _ink(" " * entry["check"].width, cap)
			length += entry["check"].width
		else:
			# A positional names itself; no check row, a reserved marker slot.
			line += _ink("  ", cap)
			line += _ink("*" if mark else " ", cap, fg="error")
			line += _ink(" " + entry["name"], cap)
			length += 2 + 2 + len(entry["name"])
		column = length
		if entry.get("field") is not None:
			column += 1
			line += _ink(" ", cap)
			widgets.append((entry["field"], column))
			column += entry["field"].width
		line += _ink(" " * max(0, column - length), cap)
		rows.append({
			"line": line,
			"widgets": widgets,
			"focused": focused, "control": entry})
	if panel.get("error"):
		rows.append({"line": tui.status(
			"error", panel["error"], width=width - 6, bg="bg-inside",
			cap=cap), "widgets": [], "focused": False, "control": None})
	command = "catro-scripts " + item["id"]
	argv = _args_argv(panel)
	if argv:
		command += " " + " ".join(shlex.quote(token) for token in argv)
	rows.append({"line": "", "widgets": [], "focused": False,
				 "control": None})
	rows.append({"line": _ink("COMMAND", cap, fg="header-fg", bold=True),
				 "widgets": [], "focused": False, "control": None})
	for line in tui.wrap(command, max(1, width - 6)):
		rows.append({"line": _ink(line, cap, fg="fg-accent"), "widgets": [],
					 "focused": False, "control": None})
	rows.append({"line": "", "widgets": [], "focused": False,
				 "control": None})
	focused = panel["focus"] == len(panel["rows"])
	rows.append({"line": _ink(("> " if focused else "  "), cap),
				 "widgets": [(panel["run"], 2)], "focused": focused,
				 "control": None})
	return rows


def _args_key(state, key):
	panel = _args_panel(state, state.get("right_width", 60),
						state.get("cap") or tui.detect())
	rows = panel["rows"]
	panel["error"] = None
	if panel.get("editing"):
		entry = rows[panel["focus"]]
		if key in ("up", "down"):
			# Up/Down leave the field and move the row selection.
			entry["field"].commit()
			panel["editing"] = False
			step = 1 if key == "down" else -1
			panel["focus"] = (panel["focus"] + step) % (len(rows) + 1)
			return None
		entry["field"].key(key)
		if key in ("enter", "esc"):
			panel["editing"] = False
		return None
	if key in ("up", "down"):
		step = -1 if key == "up" else 1
		panel["focus"] = (panel["focus"] + step) % (len(rows) + 1)
		return None
	if key == "tab":
		if rows and panel["focus"] < len(rows) \
				and rows[panel["focus"]].get("field") is not None:
			rows[panel["focus"]]["field"].begin()
			panel["editing"] = True
		return None
	if len(key) == 1 and key.isprintable() and rows \
			and panel["focus"] < len(rows):
		# Typing on a focused value row checks it, then edits its field.
		entry = rows[panel["focus"]]
		field = entry.get("field")
		if field is not None:
			if entry.get("check") is not None:
				entry["check"].value = True
			field.begin()
			field.value = ""
			field.cursor = 0
			field.key(key)
			panel["editing"] = True
		return None
	if key in ("esc", "left"):
		return _back(state) if key == "esc" else _leave_pane(state)
	if key in ("enter", "space", "right") and rows \
			and panel["focus"] < len(rows):
		entry = rows[panel["focus"]]
		if entry.get("check") is not None:
			entry["check"].toggle()
		elif key == "enter":
			# A positional has no check to flip: ENTER edits its field.
			entry["field"].begin()
			panel["editing"] = True
		return None
	if key in ("enter", "space", "right"):
		missing = _missing_required(panel)
		if missing:
			panel["error"] = "Missing required: " + ", ".join(missing)
			return None
		return ("run", state["items"][state["focus"]]["kind"],
				state["items"][state["focus"]]["id"], _args_argv(panel))
	return None


def _right_widget(state, row, widget, x, y):
	"""Click on a right-pane widget: focus its row, then press it."""
	mode = state.get("mode")
	if mode == "options":
		options = state.get("options") or {}
		control = row.get("control")
		if control is None:
			return None
		try:
			options["focus"] = options["rows"].index(control)
		except ValueError:
			pass
		kind = control["kind"]
		if kind == "text":
			widget.begin()
			options["editing"] = True
		elif kind == "buttons":
			for position, (_, button) in enumerate(control["buttons"]):
				if button is widget:
					control["selected"] = position
			return _options_press(state, control)
		elif kind == "history":
			if widget is control["limit"]:
				control["selected"] = 1
				widget.begin()
				options["editing"] = True
			else:
				control["selected"] = 0
				widget.toggle()
		else:
			widget.key("enter")
		return None
	if mode == "args":
		panel = state.get("args") or {}
		control = row.get("control")
		if control is None:
			panel["focus"] = len(panel.get("rows", []))
			return _args_key(state, "enter")
		try:
			panel["focus"] = panel["rows"].index(control)
		except ValueError:
			pass
		if widget is control.get("field"):
			widget.begin()
			panel["editing"] = True
		elif control.get("check") is not None:
			control["check"].toggle()
		return None
	return None
