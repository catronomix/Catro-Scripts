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

	Every row reserves the same label column - the widest name plus the
	missing-required marker - so all value fields start on one column (#121),
	and each field takes the width left over after that column (#nit).
	"""
	item = state["items"][state["focus"]]
	panel = state.get("args")
	if panel and panel.get("id") == item["id"]:
		return panel
	specs = [_arg_spec(arg) for arg in _item_args(item)]
	label_width = max([len(spec["name"]) for spec in specs] or [0]) + 2
	# Row line: marker(2) + check(4) + label + gap(1); the panel keeps 6 columns
	# for its own padding, so the field gets whatever is left.
	start = 2 + 4 + label_width + 1
	# No floor larger than the room left: a narrow pane must shrink the field
	# rather than paint it over the frame (#121 nit).
	field_width = max(1, (width - 6) - start)
	rows = []
	for spec in specs:
		row = {"name": spec["name"], "spec": spec, "check": None,
				"field": None}
		if spec.get("flag"):
			row["check"] = tui.CheckField(
				0, 0, spec["name"], False, width=4 + label_width, cap=cap)
		if not spec.get("boolean"):
			row["field"] = tui.TextField(
				0, 0, "", width=field_width, hint=_field_hint(spec),
				cap=cap)
		rows.append(row)
	run = tui.Button(0, 0, "Run", cap=cap)
	panel = {"id": item["id"], "rows": rows, "run": run, "focus": 0,
			 "label_width": label_width, "editing": False, "error": None}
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
		label = entry["name"] + (" *" if mark else "")
		widgets = []
		line = _ink("> " if focused else "  ", cap)
		length = 2
		if entry.get("check") is not None:
			# The check label carries the missing-required marker.
			entry["check"].label = label
			widgets.append((entry["check"], 2))
			line += _ink(" " * entry["check"].width, cap)
			length += entry["check"].width
		else:
			# A positional names itself in the same label column as the checks.
			block = 4 + panel["label_width"]
			line += _ink("  " + label.ljust(block - 2), cap)
			length += block
		if entry.get("field") is not None:
			line += _ink(" ", cap)
			widgets.append((entry["field"], length + 1))
			length += 1 + entry["field"].width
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
		if not 0 <= panel["focus"] < len(rows):
			# The focus can sit on the Run button (one past the last row) while
			# a field still edits: a right-pane click on the Run row does it.
			# Leave editing and fall through to the normal ENTER instead of
			# indexing off the end (#141).
			panel["editing"] = False
		else:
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
	if key in ("space", "right") and rows \
			and panel["focus"] < len(rows):
		# SPACE toggles only a focused checkbox; RIGHT is its arrow twin and
		# also opens a positional's field. Neither executes.
		entry = rows[panel["focus"]]
		if entry.get("check") is not None:
			entry["check"].toggle()
		elif key == "right" and entry.get("field") is not None:
			entry["field"].begin()
			panel["editing"] = True
		return None
	if key in ("enter", "space", "right"):
		# ENTER executes from every focus: any row, the Run button, or the
		# empty pane. Required rows still block it with a named error.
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
		rows = panel.get("rows") or []
		control = row.get("control")
		if control is not None:
			try:
				panel["focus"] = rows.index(control)
			except ValueError:
				# The row belongs to a panel the last frame painted, not this
				# one: a stale hit does nothing (#141).
				return None
			if widget is control.get("field"):
				widget.begin()
				panel["editing"] = True
			elif control.get("check") is not None:
				control["check"].toggle()
			return None
		# Only the Run button presses from a row without a control. A click on
		# the description, usage, COMMAND block, a blank row or an empty pane
		# must not synthesise ENTER on the Run button's focus (#141).
		if panel.get("run") is not None and widget is panel["run"]:
			panel["focus"] = len(rows)
			return _args_key(state, "enter")
		return None
	return None
