# Fullscreen launcher TUI
"""
			CATRO-SCRIPTS FULLSCREEN LAUNCHER
			================================
The view a bare `catro-scripts` opens on a terminal: a masthead, a thin left
column of script and action buttons plus the utility rows, and a right pane that
explains the focused item (description, usage, argument checklist and the exact
command line). Everything paints through `tui` chrome, so the palette, colour
levels, ASCII fallback and themes apply unchanged.

Keys:
	UP/DOWN		move through the column
	ENTER/SPACE/RIGHT	run the focused script or action
	H		toggle the help page for the focused item
	E		edit the backing file in $VISUAL/$EDITOR
	ESC/LEFT	back out of a pane, or leave the launcher

Options and history panes read and write `config.ini` through `tui.config`.
Returning `None` means "leave with status 0"; a `("run", kind, id)` tuple is the
selection the launcher hands to `program.dispatch`.
"""

import os
import re
import shlex
import subprocess
import sys

import tui

import utils.scan as scan
from program import views_help
from scripts.action import __main__ as action
from tui import config

LEFT_MAX = 28
LEFT_MIN = 20
MIN_WIDTH = 52
MIN_HEIGHT = 14
HISTORY_LIMIT = 10
HISTORY_KEY = "|"
FOOTER = ("UP/DOWN move   ENTER/SPACE/RIGHT run   H help   "
		  "E edit   ESC quit")
OPTIONS = (
	("color.level", "color", "level", ("auto", "none", "16", "256", "true")),
	("table.style", "table", "style", ("auto", "unicode", "ascii")),
)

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


def _script_item(record):
	path = scan.script_path(record["id"])
	doc = views_help.get_docstring(path) or ""
	usage = _usage(doc)
	return {
		"kind": "script", "id": record["id"], "label": record["name"],
		"description": record["description"], "path": path, "doc": doc,
		"usage": usage, "args": _arguments(usage),
	}


def _action_item(name, details):
	entry = details if isinstance(details, dict) else {}
	command = str(entry.get("command") or "")
	description = str(entry.get("description") or "No description")
	usage = [command] if command else []
	return {
		"kind": "action", "id": name, "label": name,
		"description": description, "path": action.ACTIONS_FILE, "doc": "",
		"usage": usage, "args": _arguments(usage),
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
							   "Write color.level and table.style to config.ini."))
	items.append(_special_item("exit", "Leave the launcher (exit 0)."))
	return items


def history():
	"""Recent `kind:id` tokens, most recent first."""
	raw = config.get("tui", "history", "")
	return [token for token in raw.split(HISTORY_KEY) if token]


def remember(kind, name):
	"""Push one run onto config.ini history; False when the write failed."""
	token = "{}:{}".format(kind, name)
	entries = [item for item in history() if item != token]
	entries.insert(0, token)
	return config.set("tui", "history",
					  HISTORY_KEY.join(entries[:HISTORY_LIMIT]))


def _split_token(token):
	kind, _, name = token.partition(":")
	return kind, name


def edit_file(path):
	"""Open `path` in $VISUAL/$EDITOR, else the platform's plain editor."""
	editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
	command = shlex.split(editor) if editor else [
		"notepad" if os.name == "nt" else "vi"]
	subprocess.call(command + [path])


def _entries(items):
	"""Left-column lines: section headers and the selectable rows between them."""
	scripts = [index for index, item in enumerate(items)
			   if item["kind"] == "script"]
	actions = [index for index, item in enumerate(items)
			   if item["kind"] == "action"]
	entries = [("head", "SCRIPTS")] + [("item", index) for index in scripts]
	entries.append(("head", "ACTIONS"))
	if actions:
		entries.extend(("item", index) for index in actions)
	else:
		entries.append(("empty", "(no actions saved)"))
	return entries


def _specials(items):
	return [index for index, item in enumerate(items)
			if item["kind"] in ("history", "options", "exit")]


def _row(text, width, *, focused=False, cap=None):
	"""One full-width left-column row, highlighted like `tui.menu`."""
	text = tui.truncate(" " + text, width)
	return tui.fill(text, width,
					fg="fg-accent" if focused else "fg",
					bg="bg-inside-active" if focused else "bg", cap=cap)


def _left(state, list_height, width, cap):
	items = state["items"]
	entries = _entries(items)
	focus = state["focus"]
	positions = {index: row for row, (kind, index) in enumerate(entries)
				 if kind == "item"}
	position = positions.get(focus)
	offset = state["offset"]
	if position is not None:
		if position < offset:
			offset = position
		elif position >= offset + list_height:
			offset = position - list_height + 1
	offset = max(0, min(offset, max(0, len(entries) - list_height)))
	state["offset"] = offset

	lines = []
	for kind, value in entries[offset:offset + list_height]:
		if kind == "head":
			lines.append(_row(value, width, cap=cap))
		elif kind == "empty":
			lines.append(tui.fill(tui.truncate("   " + value, width), width,
								  fg="fg-muted", cap=cap))
		else:
			lines.append(_row(items[value]["label"], width,
							  focused=value == focus, cap=cap))

	lines.append(tui.rule(width, cap=cap))
	for index in _specials(items):
		label = tui.button(items[index]["label"], focused=index == focus,
						   cap=cap)
		lines.append(tui.pad(tui.truncate(label, width), width))
	return lines


def _section(rows, title, *, cap):
	rows.append(tui.style(title, fg="header-fg", bold=True, cap=cap))


def _browse_detail(item, width, cap):
	rows = [tui.style(tui.truncate(item["label"], width), fg="header-fg",
					  bold=True, cap=cap), tui.rule(width, cap=cap)]
	for line in tui.wrap(item["description"], width):
		rows.append(tui.style(line, fg="fg", cap=cap))
	if item["usage"]:
		rows.append("")
		_section(rows, "USAGE", cap=cap)
		for line in item["usage"]:
			rows.append(tui.style(tui.truncate("  " + line, width),
								  fg="fg", cap=cap))
	if item["args"]:
		rows.append("")
		_section(rows, "ARGUMENTS", cap=cap)
		for name in item["args"]:
			rows.append(tui.style(tui.truncate("  [ ] " + name, width),
								  fg="fg-muted", cap=cap))
	if item["kind"] in ("script", "action"):
		command = ("catro-scripts " + item["id"] if item["kind"] == "script"
				   else "catro-scripts . " + item["id"])
		rows.append("")
		_section(rows, "COMMAND", cap=cap)
		for line in tui.wrap(command, width):
			rows.append(tui.style(line, fg="fg-accent", cap=cap))
	return rows


def _options_detail(state, width, cap):
	rows = [tui.style("OPTIONS", fg="header-fg", bold=True, cap=cap),
			tui.rule(width, cap=cap)]
	for index, (name, section, key, values) in enumerate(OPTIONS):
		value = config.get(section, key, "auto")
		rows.append(_row("{}  {}".format(name, value), width,
						 focused=index == state["option"], cap=cap))
	rows.append("")
	rows.append(tui.status("info", "ENTER/SPACE cycles, ESC returns.",
						   width=width, cap=cap))
	if state["saved"] is False:
		rows.append(tui.status("warn",
							   "Could not save to " + str(config.path()),
							   width=width, cap=cap))
	else:
		rows.append(tui.status("info", "Saved to " + str(config.path()),
							   width=width, cap=cap))
	return rows


def _history_detail(state, width, cap):
	rows = [tui.style("HISTORY", fg="header-fg", bold=True, cap=cap),
			tui.rule(width, cap=cap)]
	entries = state["history"]
	if not entries:
		rows.append(tui.status("warn", "No commands run yet.", width=width,
							   cap=cap))
		return rows
	for index, token in enumerate(entries):
		kind, name = _split_token(token)
		label = "catro-scripts " + (name if kind == "script"
									else ". " + name)
		rows.append(_row(label, width, focused=index == state["history_focus"],
						 cap=cap))
	rows.append("")
	rows.append(tui.status("info", "ENTER runs, ESC returns.", width=width,
						   cap=cap))
	return rows


def _help_detail(item, state, width, cap):
	rows = [tui.style("HELP: " + item["label"], fg="header-fg", bold=True,
					  cap=cap), tui.rule(width, cap=cap)]
	doc = item["doc"] or item["description"]
	for line in doc.splitlines():
		expanded = line.replace("\t", "    ")
		rows.append(tui.style(tui.truncate(expanded, width), fg="fg",
							  cap=cap))
	start = min(state["help_scroll"], max(0, len(rows) - 2))
	state["help_scroll"] = start
	return rows[:2] + rows[2 + start:]


def _detail(state, width, cap):
	if state["help"]:
		return _help_detail(state["items"][state["focus"]], state, width, cap)
	item = state["items"][state["focus"]]
	if item["kind"] == "options":
		return _options_detail(state, width, cap)
	if item["kind"] == "history":
		return _history_detail(state, width, cap)
	return _browse_detail(item, width, cap)


def draw(screen, state, cap):
	"""Paint one frame on `screen`; the grid is sized from the real terminal."""
	width = max(1, screen.size()[0])
	height = max(1, screen.size()[1])
	stream = screen
	stream.write(tui.screen.CLEAR_HOME)
	if width < MIN_WIDTH or height < MIN_HEIGHT:
		stream.write(tui.status(
			"warn", "Terminal too small; resize to at least {}x{} or press "
			"ESC.".format(MIN_WIDTH, MIN_HEIGHT), cap=cap) + "\n")
		stream.flush()
		return

	header = tui.header(
		"CATRO SCRIPTS",
		"{} scripts, {} actions".format(
			sum(1 for item in state["items"] if item["kind"] == "script"),
			sum(1 for item in state["items"] if item["kind"] == "action")),
		width=width, cap=cap).splitlines()
	footer = tui.fill(FOOTER, width, bg="header-bg", fg="header-fg", cap=cap)
	body_height = max(4, height - len(header) - 1)

	left_width = min(LEFT_MAX, max(LEFT_MIN, width // 3))
	right_width = max(10, width - left_width - 3)
	list_height = max(3, body_height - 4)
	left = _left(state, list_height, left_width, cap)
	right = _detail(state, right_width, cap)
	bar = tui.table.glyphs_for(cap)["v"] if cap.unicode else "|"
	separator = tui.style(" " + bar + " ", fg="border-fg", cap=cap)

	lines = list(header)
	for row in range(body_height):
		left_line = left[row] if row < len(left) else ""
		right_line = right[row] if row < len(right) else ""
		lines.append(tui.pad(left_line, left_width) + separator + right_line)
	lines.append(footer)
	stream.write("\n".join(lines))
	stream.flush()


def _move(state, delta):
	count = len(state["items"])
	state["focus"] = (state["focus"] + delta) % count


def _activate(state):
	item = state["items"][state["focus"]]
	kind = item["kind"]
	if kind in ("script", "action"):
		return ("run", kind, item["id"])
	if kind == "history":
		state["mode"] = "history"
		state["history_focus"] = 0
		state["history"] = history()
		return None
	if kind == "options":
		state["mode"] = "options"
		state["option"] = 0
		return None
	return "quit"


def _cycle_option(state):
	_, section, key, values = OPTIONS[state["option"]]
	current = config.get(section, key, "auto")
	index = values.index(current) if current in values else 0
	state["saved"] = config.set(section, key,
								values[(index + 1) % len(values)])
	return state["saved"]


def handle(state, key):
	"""Apply one key token; returns a run/edit tuple, `quit`, or None."""
	if key == "ctrl-c":
		return "quit"
	if state["help"]:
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

	mode = state["mode"]
	if mode == "options":
		if key in ("up", "down"):
			state["option"] = ((state["option"] + (1 if key == "down" else -1))
							   % len(OPTIONS))
			return None
		if key in ("enter", "space", "right"):
			_cycle_option(state)
			return None
		if key in ("esc", "left"):
			state["mode"] = "browse"
		return None

	if mode == "history":
		entries = state["history"]
		if key in ("up", "down") and entries:
			state["history_focus"] = (
				(state["history_focus"] + (1 if key == "down" else -1))
				% len(entries))
			return None
		if key in ("enter", "space", "right") and entries:
			kind, name = _split_token(
				entries[state["history_focus"]])
			if kind in ("script", "action"):
				return ("run", kind, name)
			return None
		if key in ("esc", "left"):
			state["mode"] = "browse"
		return None

	# browse
	if key in ("up", "down"):
		_move(state, 1 if key == "down" else -1)
		return None
	if key == "home":
		state["focus"] = 0
		return None
	if key == "end":
		state["focus"] = len(state["items"]) - 1
		return None
	if key in ("enter", "space", "right"):
		return _activate(state)
	if key in ("esc", "left"):
		return "quit"
	if key == "h":
		state["help"] = True
		state["help_scroll"] = 0
		return None
	if key == "e":
		path = state["items"][state["focus"]]["path"]
		if path:
			return ("edit", path)
	return None


def fullscreen(records, actions, cap=None):
	"""Run the launcher until quit or selection; returns a tuple or None."""
	cap = cap or tui.detect()
	state = {
		"items": build_items(records, actions),
		"focus": 0,
		"offset": 0,
		"mode": "browse",
		"option": 0,
		"history": history(),
		"history_focus": 0,
		"help": False,
		"help_scroll": 0,
		"saved": None,
	}
	result = None
	with tui.Screen() as screen, tui.keys.raw_mode():
		while True:
			draw(screen, state, cap)
			result = handle(state, tui.keys.read_key())
			if result == "quit":
				return None
			if isinstance(result, tuple):
				break
			cap = tui.detect()
	if result[0] == "run" and not remember(result[1], result[2]):
		sys.stderr.write(tui.status(
			"warn", "Could not save history to " + str(config.path())) + "\n")
	return result
