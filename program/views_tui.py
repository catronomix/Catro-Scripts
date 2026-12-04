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
"""

import os
import re
import shlex
import shutil
import subprocess
import sys

import tui
import tui.mouse
import tui.theme_engine

import utils.argspec as argspec
import utils.scan as scan
from program import dispatch, views_help
from scripts.action import __main__ as action
from tui import config

LEFT_MAX = 28
LEFT_MIN = 20
MIN_WIDTH = 52
MIN_HEIGHT = 14
HISTORY_LIMIT = 10
HISTORY_KEY = "|"
FOOTER = ("UP/DOWN move   ENTER open   H help   E edit   TAB pane   "
		  "mouse ready   ESC/Q quit")
LOOKS = ("soft", "light", "dark")

# `[tui]` settings the options pane persists; (default) is the shipped value.
# Both terminal toggles default off: the launcher exits to the shell. Switched
# on, a run is captured and its output painted in the right pane instead.
OPTION_DEFAULTS = {
	"inline_terminal": "0",
	"tui_terminal": "0",
	"print_history": "0",
	"editor": "",
	"save_history": "1",
	"history_limit": str(HISTORY_LIMIT),
}
EDITOR_CHAIN = ("micro", "nano", "vim")

_ANSI = re.compile("(\x1b\\[[0-9;]*m)")
_TUI_IMPORT = re.compile(r"^\s*(?:from\s+tui\b|import\s+tui\b)", re.M)
_ARG = re.compile(r"\[([^\[\]]+)\]|<([^<>]+)>|(?<![\w-])(--?[A-Za-z][\w-]*)")


def _usage(doc):
	"""The `Usage:` lines of a docstring (case-insensitive), at most three."""
	lines = (doc or "").splitlines()
	for index, line in enumerate(lines):
		stripped = line.strip()
		if not stripped.lower().startswith("usage:"):
			continue
		rest = stripped.split(":", 1)[1].strip()
		found = [rest] if rest else []
		for following in lines[index + 1:]:
			if not following.strip():
				if found:
					break
				continue
			if not following.startswith((" ", "\t")):
				break
			found.append(following.strip())
		return found[:3]
	return []


def _arguments(usage):
	"""Placeholder and flag tokens from the usage lines, in first-seen order."""
	names = []
	for match in _ARG.finditer(" ".join(usage)):
		name = next((group for group in match.groups() if group), "").strip()
		if name and name not in names:
			names.append(name)
	return names


def _arg_spec(arg):
	"""Normalise an argument record: argparse specs pass through, a scraped
	token becomes a plain value-or-flag spec with a derived hint."""
	if isinstance(arg, dict):
		return arg
	flag = arg if arg.startswith("-") else ""
	return {"name": arg, "flag": flag, "dest": arg.lstrip("-"),
			"boolean": False, "hint": arg.lstrip("-") or arg, "multi": False}


def _field_hint(spec):
	"""The empty field's greyed placeholder: hint, plus a real default."""
	hint = spec.get("hint", "")
	default = spec.get("default")
	if default is None or default == "":
		return hint
	return "{}={}".format(hint, default) if hint else str(default)


def _script_item(record):
	path = scan.script_path(record["id"])
	doc = views_help.get_docstring(path) or ""
	# Arguments resolve when the item is first drawn or opened, so a build_parser
	# subprocess runs only for the focused script, never for every row at start.
	return {
		"kind": "script", "id": record["id"], "label": record["name"],
		"description": record["description"], "path": path, "doc": doc,
		"usage": _usage(doc), "args": None,
		"terminal": "tui" if _uses_tui(path) else "inline",
	}


def _uses_tui(path):
	"""A script that imports `tui` drives the screen itself, so it is a TUI
	script for the `tui_terminal` toggle; everything else is inline."""
	if not path:
		return False
	with open(path, encoding="utf-8", errors="replace") as handle:
		return bool(_TUI_IMPORT.search(handle.read()))


def _item_args(item):
	"""The item's argument rows, resolved once on first use."""
	if item.get("args") is None:
		# Real argparse definitions first; the usage line is only a fallback for
		# scripts that still parse their own argv.
		item["args"] = (argspec.describe(item["path"])
						or _arguments(item["usage"]))
	return item["args"]


def _action_item(name, details):
	"""A saved macro: name, description and its fixed command (#107).

	The macro's `command` used to be handed to the pane as a "usage" line, so
	`_arguments()` scraped flags and placeholders out of it and painted them as
	editable argument rows. It is a single opaque shell string, not an argv
	contract, so it stays in its own read-only `command` field.
	"""
	entry = details if isinstance(details, dict) else {}
	command = str(entry.get("command") or "").strip()
	description = str(entry.get("description") or "No description")
	return {
		"kind": "action", "id": name, "label": name,
		"description": description, "path": action.ACTIONS_FILE, "doc": "",
		"usage": [], "args": [], "command": command, "terminal": "inline",
	}


def _special_item(kind, description):
	return {
		"kind": kind, "id": kind, "label": kind.upper(),
		"description": description, "path": None, "doc": "",
		"usage": [], "args": [],
	}


def build_items(records, actions):
	"""Selectable rows: scripts, then actions, then the utility rows."""
	items = [_script_item(record) for record in records]
	items.extend(_action_item(name, details)
				 for name, details in actions.items())
	items.append(_special_item("history", "Recently launched commands."))
	items.append(_special_item("options",
							   "Theme, terminal and history preferences."))
	items.append(_special_item("exit", "Leave the launcher (exit 0)."))
	return items


def history():
	"""Recent `kind:id` tokens, most recent first."""
	raw = config.get("tui", "history", "")
	return [token for token in raw.split(HISTORY_KEY) if token]


def _flag(name, default):
	"""One boolean `[tui]` setting; unreadable values fall back to `default`."""
	value = config.get("tui", name, "1" if default else "0")
	return str(value).strip().lower() not in ("0", "false", "no", "off", "")


def _history_limit():
	"""The configured history cap, never below one entry."""
	try:
		return max(1, int(config.get("tui", "history_limit", HISTORY_LIMIT)))
	except (TypeError, ValueError):
		return HISTORY_LIMIT


def remember(kind, name):
	"""Push one run onto config.ini history; False when the write failed."""
	if not _flag("save_history", True):
		return True
	token = "{}:{}".format(kind, name)
	entries = [item for item in history() if item != token]
	entries.insert(0, token)
	return config.set("tui", "history",
					  HISTORY_KEY.join(entries[:_history_limit()]))


def _split_token(token):
	kind, _, name = token.partition(":")
	return kind, name


def editor_command():
	"""`[tui] editor`, then micro -> nano -> vim, then $VISUAL/$EDITOR."""
	configured = config.get("tui", "editor", "") or ""
	editor = str(configured).strip()
	if editor:
		return shlex.split(editor)
	for candidate in EDITOR_CHAIN:
		found = shutil.which(candidate)
		if found:
			return [found]
	editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
	if editor:
		return shlex.split(editor)
	return None


def edit_file(path):
	"""Open `path` in the preferred editor; report when no editor is installed."""
	command = editor_command()
	if command is None:
		sys.stderr.write(tui.status(
			"error", "No editor found: install micro, nano or vim, or set "
			"[tui] editor in config.ini.") + "\n")
		return False
	return subprocess.call(command + [path]) == 0


def _entries(items):
	"""Left-column sections: (title, [(kind, value)]) in display order."""
	scripts = [index for index, item in enumerate(items)
			   if item["kind"] == "script"]
	actions = [index for index, item in enumerate(items)
			   if item["kind"] == "action"]
	specials = [index for index, item in enumerate(items)
				if item["kind"] in ("history", "options", "exit")]
	groups = [("SCRIPTS", [("item", index) for index in scripts])]
	groups.append(("ACTIONS",
				   [("item", index) for index in actions]
				   or [("empty", "(no actions saved)")]))
	groups.append(("NAVIGATE", [("item", index) for index in specials]))
	return groups


def _row(text, width, *, focused=False, cap=None):
	"""One full-width left-column row with a colour-independent `>` marker."""
	marker = "> " if focused else "  "
	text = tui.truncate(marker + text, width)
	return tui.fill(text, width,
					fg="fg-accent" if focused else "fg",
					bg="bg-inside-active" if focused else "bg-inside", cap=cap)


def _section_rows(state, entries, width, cap):
	"""One section's label rows and the item index each row belongs to."""
	items = state["items"]
	focus = state["focus"]
	body, owners = [], []
	for kind, value in entries:
		if kind == "empty":
			body.append(tui.style("   " + value, fg="fg-muted",
								  bg="bg-inside", cap=cap))
			owners.append(None)
			continue
		body.append(_row(items[value]["label"], max(1, width - 6),
						 focused=value == focus, cap=cap))
		owners.append(value)
	return body, owners


def _left_sections(state, width, cap):
	"""The left column's three framed sections, top to bottom."""
	pane_active = state.get("pane", "left") == "left"
	sections = []
	for title, entries in _entries(state["items"]):
		body, owners = _section_rows(state, entries, width, cap)
		current = any(owner is not None and owner == state["focus"]
					  for owner in owners)
		sections.append({"title": title, "body": body, "owners": owners,
						 "current": current,
						 "focused": pane_active and current})
	return sections


def _section_heights(sections, height):
	"""Frame heights for the three sections, always summing to `height`.

	NAVIGATE takes its whole frame at the bottom; SCRIPTS and ACTIONS share
	the rest and scroll inside their own frames when a list outgrows its box.
	Any spare rows grow the ACTIONS frame so NAVIGATE stays glued to the
	bottom of the column. On a very short column the focused list keeps the
	one interior row that still fits.
	"""
	needed = [len(section["body"]) + 2 for section in sections]
	navigate = min(needed[2], max(2, height))
	room = max(0, height - navigate)
	# Each list gets half the room at most, so a short list never starves the
	# other when both overflow; a list that needs less keeps only what it needs.
	half = room // 2
	scripts = min(needed[0], max(3, room - min(needed[1], half)))
	actions = min(needed[1], max(3, room - scripts))
	overflow = scripts + actions - room
	if overflow > 0:
		actions = max(0, actions - overflow)
		scripts = max(0, room - actions)
	if room < 6 and room >= 4 and sections[1]["current"]:
		scripts = 2
		actions = room - scripts
	actions += room - scripts - actions
	return [scripts, actions, navigate]


def _paint_left(canvas, state, width, top, height, cap):
	"""Paint the three sections, each scrolling its own list into view."""
	sections = _left_sections(state, width, cap)
	heights = _section_heights(sections, height)
	positions, bottom = [], top + height
	for frame in reversed(range(len(sections))):
		bottom -= heights[frame]
		positions.insert(0, bottom)
	scrolls = state.setdefault("scroll", {})
	state["left_hits"] = {}
	for section, frame_height, y in zip(sections, heights, positions):
		interior = max(0, frame_height - 2)
		offset = scrolls.get(section["title"], 0)
		focused = [row for row, owner in enumerate(section["owners"])
				   if owner is not None and owner == state["focus"]]
		if focused:
			if focused[0] < offset:
				offset = focused[0]
			elif focused[0] >= offset + interior:
				offset = focused[0] - interior + 1
		offset = max(0, min(offset, max(0, len(section["body"]) - interior)))
		scrolls[section["title"]] = offset
		window = section["body"][offset:offset + interior]
		window += [""] * (interior - len(window))
		lines = tui.panel(section["title"], window, width=width, cap=cap,
						  active=section["focused"]).splitlines()
		if interior == 0:
			# A frame with no interior rows is just its two rules.
			lines = [lines[0], lines[-1]]
		for row, line in enumerate(lines[:frame_height]):
			_blit(canvas, 0, y + row, line, width)
		for row, owner in enumerate(section["owners"][offset:offset + interior]):
			if owner is not None:
				state["left_hits"][y + 1 + row] = owner


def _ink(text, cap, *, fg="fg", bold=False):
	"""Right-pane text always carries both halves of a themed pair."""
	return tui.style(text, fg=fg, bg="bg-inside", bold=bold, cap=cap)


def _runs_immediately(item):
	"""A script/action with no arguments runs straight from the browse pane."""
	return item["kind"] in ("script", "action") and not _item_args(item)


def _browse_rows(item, width, cap):
	"""Description, usage, args and command lines for one script/action."""
	rows = []
	for line in tui.wrap(item["description"], max(1, width - 6)):
		rows.append(_ink(line, cap))
	if item["kind"] == "action":
		# #107: a macro shows name (panel title), description and command only:
		# no USAGE block, no argument checklist, no key hint.
		command = item.get("command") or "catro-scripts . " + item["id"]
		rows.append("")
		rows.append(_ink("COMMAND", cap, fg="header-fg", bold=True))
		for line in tui.wrap(command, max(1, width - 6)):
			rows.append(_ink(line, cap, fg="fg-accent"))
		return rows
	if item["usage"]:
		rows.append("")
		rows.append(_ink("USAGE", cap, fg="header-fg", bold=True))
		for line in item["usage"]:
			rows.append(_ink(tui.truncate("  " + line, width - 6), cap))
	arguments = _item_args(item)
	if arguments:
		rows.append("")
		rows.append(_ink("ARGUMENTS", cap, fg="header-fg", bold=True))
		for arg in arguments:
			spec = _arg_spec(arg)
			rows.append(_ink(tui.truncate("  [ ] " + spec["name"], width - 6),
							 cap, fg="fg-muted"))
	if item["kind"] in ("script", "action"):
		command = ("catro-scripts " + item["id"] if item["kind"] == "script"
				   else "catro-scripts . " + item["id"])
		rows.append("")
		rows.append(_ink("COMMAND", cap, fg="header-fg", bold=True))
		for line in tui.wrap(command, max(1, width - 6)):
			rows.append(_ink(line, cap, fg="fg-accent"))
		if _runs_immediately(item):
			rows.append("")
			rows.append(tui.status(
				"info", "No arguments: ENTER runs immediately.",
				width=width - 6, bg="bg-inside", cap=cap))
	return rows


def _history_rows(state, width, cap):
	entries = state["history"]
	if not entries:
		return [tui.status("warn", "No commands run yet.", width=width - 6,
						   bg="bg-inside", cap=cap)]
	rows = []
	for index, token in enumerate(entries):
		kind, name = _split_token(token)
		label = "catro-scripts " + (name if kind == "script"
									else ". " + name)
		rows.append(_row(label, max(1, width - 6),
						 focused=index == state.get("history_focus", 0),
						 cap=cap))
	rows.append("")
	rows.append(tui.status("info", "ENTER runs, ESC returns.",
						   width=width - 6, bg="bg-inside", cap=cap))
	return rows


def _help_rows(item, state, width, cap):
	rows = []
	doc = item["doc"] or item["description"]
	for line in doc.splitlines():
		expanded = line.replace("\t", "    ")
		rows.append(_ink(tui.truncate(expanded, width - 6), cap))
	start = min(state.get("help_scroll", 0), max(0, len(rows) - 2))
	state["help_scroll"] = start
	return rows[start:]


# --------------------------------------------------------------------------- #
# Widget-backed panes: options, script arguments
# --------------------------------------------------------------------------- #

def _options_rows(state, width, cap):
	"""The options pane's seven controls, in display order.

	Every control owns exactly one row: Theme, the two embedded-terminal
	toggles, Print command history, the editor command, Save history with its
	limit, and the Save/Revert/Cancel buttons. The width-dependent fields are
	sized from the pane interior so the row never spills past the frame.
	"""
	options = state.get("options")
	if options:
		return options
	look = tui.palette.look()
	index = LOOKS.index(look) if look in LOOKS else 0
	cell = max(20, width - 4)
	editor_label = "Preferred editor: "
	editor_suffix = " <script filename>"
	editor_width = max(8, cell - 2 - len(editor_label) - len(editor_suffix))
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
		 "buttons": [("save", tui.Button(0, 0, "Save", cap=cap)),
					 ("revert", tui.Button(0, 0, "Revert", cap=cap)),
					 ("cancel", tui.Button(0, 0, "Cancel", cap=cap))]},
	]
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
	state["saved"] = ok
	return ok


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


# --------------------------------------------------------------------------- #
# Painting
# --------------------------------------------------------------------------- #

def _blit(canvas, x, y, text, limit=None):
	"""Paint one styled string cell by cell, honouring its SGR runs."""
	column, style = int(x), ""
	stop = canvas.width if limit is None else min(canvas.width, x + limit)
	for token in _ANSI.split(str(text)):
		if not token:
			continue
		if _ANSI.fullmatch(token):
			style = None if token == tui.palette.RESET else token
			continue
		for char in token:
			if column >= stop:
				return
			canvas.draw_char(column, y, char, style)
			column += 1


def _paint_panel(canvas, x, y, width, height, title, rows, state, cap,
				 *, active=False):
	"""Paint a titled panel plus any widgets its rows carry."""
	body = [row.get("line", "") for row in rows]
	lines = tui.panel(title, body, width=width, cap=cap,
					  active=active).splitlines()
	for offset, line in enumerate(lines):
		if offset >= height:
			break
		_blit(canvas, x, y + offset, line, width)
	widgets = []
	for offset, row in enumerate(rows):
		if offset + 1 >= height - 1:
			break
		for entry in row.get("widgets", []):
			widget, indent = entry[0], entry[1]
			focus = entry[2] if len(entry) > 2 else row.get("focused", False)
			widget.x = x + 2 + indent
			widget.y = y + 1 + offset
			widget.draw(canvas, focused=focus)
			widgets.append((widget, row))
	return widgets


def _background(canvas, cap):
	"""One paired fg/bg ground for the whole page (issue #68)."""
	canvas.fill(tui.palette.prefix(fg="fg", bg="bg", cap=cap) or None)


def draw(screen, state, cap):
	"""Paint one frame on `screen`; the grid is sized from the real terminal."""
	width = max(1, screen.size()[0])
	height = max(1, screen.size()[1])
	if width < MIN_WIDTH or height < MIN_HEIGHT:
		screen.write(tui.status(
			"warn", "Terminal too small; resize to at least {}x{} or press "
			"ESC.".format(MIN_WIDTH, MIN_HEIGHT), cap=cap) + "\n")
		screen.flush()
		return
	_ensure(state)
	canvas = tui.Canvas(width, height, stream=screen)
	_background(canvas, cap)

	header = tui.header(
		"CATRO SCRIPTS",
		"{} scripts, {} actions   focus: {}".format(
			sum(1 for item in state["items"] if item["kind"] == "script"),
			sum(1 for item in state["items"] if item["kind"] == "action"),
			state.get("pane", "left")), width=width, cap=cap).splitlines()
	for offset, line in enumerate(header):
		_blit(canvas, 0, offset, line, width)
	body_y = len(header)
	body_height = max(3, height - body_y - 1)

	left_width = min(LEFT_MAX, max(LEFT_MIN, width // 3))
	right_width = max(10, width - left_width - 1)
	state["left_width"] = left_width
	state["right_width"] = right_width
	state["cap"] = cap

	_paint_left(canvas, state, left_width, body_y, body_height, cap)
	_paint_right(canvas, state, left_width + 1, body_y, right_width,
				 body_height, cap)
	footer = tui.fill(FOOTER, width, bg="header-bg", fg="header-fg", cap=cap)
	_blit(canvas, 0, height - 1, footer, width)
	canvas.render()


def _paint_right(canvas, state, x, y, width, height, cap):
	"""The right pane: detail, history, help, options or the args screen."""
	state["right_hits"] = {}
	state["right_widgets"] = []
	item = state["items"][state["focus"]]
	active = state.get("pane", "left") == "right"
	if state.get("mode") == "output" and state.get("output"):
		rows = _output_rows(state, width, height, cap)
		_paint_panel(canvas, x, y, width, height,
					 "OUTPUT: " + state["output"]["id"], rows, state, cap,
					 active=active)
		return
	if state.get("help"):
		title = "HELP: " + item["label"]
		rows = [{"line": line} for line in _help_rows(item, state, width, cap)]
		_paint_panel(canvas, x, y, width, height, title, rows, state, cap,
					 active=active)
		return
	mode = state.get("mode", "browse")
	if mode == "options":
		rows = _options_rows_body(state, width, cap)
		widgets = _paint_panel(canvas, x, y, width, height, "OPTIONS", rows,
							   state, cap, active=active)
		state["right_widgets"] = widgets
		return
	if mode == "history":
		rows = _history_rows(state, width, cap)
		panel = tui.panel("HISTORY", rows, width=width, cap=cap,
						  active=active).splitlines()
		for offset, line in enumerate(panel[:height]):
			_blit(canvas, x, y + offset, line, width)
		for index, offset in enumerate(range(1, min(len(rows), height - 1) + 1)):
			state["right_hits"][y + offset] = index
		return
	if mode == "args" and item["kind"] in ("script", "action"):
		rows = _args_rows_body(state, width, cap)
		widgets = _paint_panel(canvas, x, y, width, height,
							   "ARGS: " + item["label"], rows, state, cap,
							   active=active)
		state["right_widgets"] = widgets
		return
	rows = [{"line": line} for line in _browse_rows(item, width, cap)]
	_paint_panel(canvas, x, y, width, height, item["label"], rows, state, cap,
				 active=active)


# --------------------------------------------------------------------------- #
# Input
# --------------------------------------------------------------------------- #

def _ensure(state):
	"""Fill in the fields a hand-built state (tests) may omit."""
	state.setdefault("pane", "left")
	state.setdefault("saved", None)
	state.setdefault("help", False)
	state.setdefault("help_scroll", 0)
	state.setdefault("history", history())
	state.setdefault("history_focus", 0)
	state.setdefault("args", None)
	state.setdefault("options", None)
	state.setdefault("scroll", {})
	state.setdefault("left_hits", {})
	state.setdefault("right_hits", {})
	state.setdefault("right_widgets", [])
	state.setdefault("output", None)


def _move(state, delta):
	count = len(state["items"])
	state["focus"] = (state["focus"] + delta) % count
	state["args"] = None


def _move_history(state, step):
	"""Move the right pane's history selection by `step` rows."""
	if not state["history"]:
		return
	state["history_focus"] = (state["history_focus"] + step) % len(
		state["history"])


def _activate(state, direct=False):
	item = state["items"][state["focus"]]
	kind = item["kind"]
	if kind == "action":
		# #107: an action is read-only, so ENTER runs its macro as saved.
		return ("run", "action", item["id"], [])
	if kind == "script":
		if direct and _runs_immediately(item):
			return ("run", kind, item["id"], [])
		state["mode"] = "args"
		state["pane"] = "right"
		state["args"] = None
		return None
	if kind == "history":
		state["mode"] = "history"
		state["pane"] = "right"
		state["history_focus"] = 0
		state["history"] = history()
		return None
	if kind == "options":
		state["mode"] = "options"
		state["pane"] = "right"
		state["options"] = None
		return None
	return "quit"


def _back(state):
	"""ESC: leave the right pane first, then the launcher."""
	if state.get("pane") == "right":
		state["pane"] = "left"
		state["mode"] = "browse"
		state["args"] = None
		state["options"] = None
		return None
	return "quit"


def _leave_pane(state):
	"""LEFT: back out of the right pane, never quit (issue #72)."""
	if state.get("pane") == "right":
		state["pane"] = "left"
		state["mode"] = "browse"
		state["args"] = None
		state["options"] = None
	return None


def _cycle_text(widget, token):
	"""Feed one token to a TextField, beginning the edit on the first key."""
	if not widget.editing and len(token) == 1 and token.isprintable():
		widget.begin()
		widget.value = ""
		widget.cursor = 0
	return widget.key(token)


def _options_key(state, key):
	options = _options_rows(state, state.get("right_width", 60),
							state.get("cap") or tui.detect())
	rows = options["rows"]
	if options.get("editing"):
		row = rows[options["focus"]]
		widget = row["limit"] if row["kind"] == "history" else row["widget"]
		widget.key(key)
		if key in ("enter", "esc"):
			options["editing"] = False
		return None
	if key == "esc":
		_options_reset(state)
		state["pane"] = "left"
		state["mode"] = "browse"
		return None
	if key == "left":
		return _back(state)
	if key in ("up", "down"):
		step = -1 if key == "up" else 1
		options["focus"] = (options["focus"] + step) % len(rows)
		return None
	if key in ("tab", "shift-tab"):
		step = 1 if key == "tab" else -1
		options["focus"] = (options["focus"] + step) % len(rows)
		return None
	row = rows[options["focus"]]
	kind = row["kind"]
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
		return None
	if key == "right":
		row["selected"] = (row["selected"] + 1) % len(row["buttons"])
	elif key in ("enter", "space"):
		return _options_press(state, row)
	return None


def _options_press(state, row):
	"""Run the selected Save/Revert/Cancel button."""
	action = row["buttons"][row["selected"]][0]
	if action == "save":
		_options_save(state)
	elif action == "revert":
		_options_reset(state)
		state["saved"] = None
	else:
		_options_reset(state)
		state["saved"] = None
		state["pane"] = "left"
		state["mode"] = "browse"
	return None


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


def _history_key(state, key):
	entries = state["history"]
	if key in ("up", "down") and entries:
		state["history_focus"] = (
			(state["history_focus"] + (1 if key == "down" else -1))
			% len(entries))
		return None
	if key in ("enter", "space", "right") and entries:
		kind, name = _split_token(entries[state["history_focus"]])
		if kind in ("script", "action"):
			return ("run", kind, name, [])
		return None
	if key in ("esc", "left"):
		return _back(state) if key == "esc" else _leave_pane(state)
	if key == "q":
		return "quit"
	return None


def _browse_key(state, key):
	pane = state.get("pane", "left")
	if key in ("up", "down"):
		if pane == "left":
			_move(state, 1 if key == "down" else -1)
		elif state.get("mode") == "history" and state["history"]:
			_move_history(state, 1 if key == "down" else -1)
		return None
	if key == "home":
		if pane == "left":
			state["focus"] = 0
		return None
	if key == "end":
		if pane == "left":
			state["focus"] = len(state["items"]) - 1
		return None
	if key in ("tab", "shift-tab"):
		state["pane"] = "right" if pane == "left" else "left"
		if state["pane"] == "left":
			state["mode"] = "browse"
			state["args"] = None
		else:
			# TAB only opens a pane; an action just shows its read-only card
			# (running it is ENTER/RIGHT), a script/utility opens its screen.
			_activate(state) if state["items"][state["focus"]]["kind"] in (
				"script", "history", "options") else None
		return None
	if key in ("enter", "space"):
		return _activate(state, direct=True) if pane == "left" else None
	if key == "right":
		state["pane"] = "right"
		if state["items"][state["focus"]]["kind"] in (
				"script", "action", "history", "options"):
			_activate(state)
		return None
	if key == "left":
		return _leave_pane(state)
	if key == "esc":
		return _back(state)
	if key == "q":
		return "quit"
	if key == "h":
		state["help"] = True
		state["help_scroll"] = 0
		return None
	if key == "e" and pane == "left":
		path = state["items"][state["focus"]]["path"]
		if path:
			return ("edit", path)
	return None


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


def _print_history(cap):
	"""Print the stored command history on exit when the option asks for it."""
	if not _flag("print_history", False):
		return
	entries = history()
	if not entries:
		return
	print(tui.status("info", "Command history", cap=cap))
	for token in entries:
		kind, name = _split_token(token)
		print("  catro-scripts " + (name if kind == "script"
									else ". " + name))


def _embedded(item):
	"""Whether the item's `[tui]` toggle asks for output in the right pane."""
	return _flag(item.get("terminal", "inline") + "_terminal", False)


def _item_for(state, kind, name):
	"""The item a returned run tuple names."""
	for item in state["items"]:
		if item["kind"] == kind and item["id"] == name:
			return item
	return None


def _embedded_run(state, choice):
	"""Run one selection with its output captured into the right pane.

	Returns False when embedded output is off: the caller then keeps the
	shell-run behavior and hands the tuple to `program.dispatch`.
	"""
	_, kind, name, extra = choice
	item = _item_for(state, kind, name)
	if item is None or not _embedded(item):
		return False
	if kind == "action":
		code, text = dispatch.capture("action", ["run", name, *extra])
	else:
		code, text = dispatch.capture(name, extra)
	# `scroll` is the viewport's top line; None means "follow the tail", which
	# is where a fresh run starts until a scroll key moves it (#111).
	state["output"] = {"id": name, "code": code, "text": text,
					   "scroll": None, "lines": None, "page": None}
	state["mode"] = "output"
	state["pane"] = "right"
	if not remember(kind, name):
		sys.stderr.write(tui.status(
			"warn", "Could not save history to " + str(config.path())) + "\n")
	return True


def _output_body(output):
	"""The run's full sanitized lines, parsed once per run (#111)."""
	if output.get("lines") is None:
		output["lines"] = tui.output.lines(output["text"]) or ["(no output)"]
	return output["lines"]


def _output_offset(output, total, page):
	"""The viewport's top line, clamped to the captured lines it can show.

	`None` follows the tail, so a fresh run opens on its last page; a scroll
	key stores an explicit offset and every draw re-clamps it (the pane can be
	resized between frames).
	"""
	last = max(0, total - page)
	offset = output.get("scroll")
	if offset is None:
		offset = last
	output["scroll"] = max(0, min(int(offset), last))
	return output["scroll"]


def _output_rows(state, width, height, cap):
	"""One viewport of the captured run plus its exit status, sized to the pane."""
	output = state["output"]
	body = _output_body(output)
	visible = max(1, height - 4)
	output["page"] = visible
	offset = _output_offset(output, len(body), visible)
	rows = [{"line": _ink(tui.truncate(line, width - 6), cap)}
			for line in body[offset:offset + visible]]
	label = "{} exit {}".format(
		"ok" if output["code"] == 0 else "failed", output["code"])
	rows.append({"line": ""})
	rows.append({"line": tui.status(
		"info" if output["code"] == 0 else "warn",
		label + ": UP/DOWN PgUp/PgDn Home/End scroll, ENTER or ESC returns.",
		width=width - 6, bg="bg-inside", cap=cap)})
	return rows


def _output_key(state, key):
	"""Scroll keys move the viewport; ENTER/ESC/LEFT leave, never the launcher."""
	output = state.get("output") or {}
	if key in ("up", "down", "pageup", "pagedown", "home", "end"):
		body = _output_body(output)
		page = max(1, output.get("page") or 1)
		offset = _output_offset(output, len(body), page)
		if key == "home":
			offset = 0
		elif key == "end":
			offset = max(0, len(body) - page)
		else:
			step = {"up": -1, "down": 1, "pageup": -page, "pagedown": page}
			offset += step[key]
		output["scroll"] = max(0, min(offset, max(0, len(body) - page)))
		return None
	if key in ("enter", "space", "esc", "left"):
		state["output"] = None
		state["mode"] = "browse"
		state["pane"] = "left"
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
