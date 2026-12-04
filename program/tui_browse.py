# Launcher items and browse-pane navigation
"""
			LAUNCHER BROWSE
			===============
Selectable rows and the browse/history key handling: scripts and actions from
the scan and `actions.json`, the utility rows, the description/usage/args rows
that explain the focused item, and the move/activate/back/leave state machine.
"""

import re

import tui

import utils.argspec as argspec
import utils.scan as scan
from program import views_help
from program.tui_state import _split_token, history
from scripts.action import __main__ as action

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


def _row(text, width, *, focused=False, held=False, hovered=False, cap=None):
	"""One full-width left-column row with a colour-independent `>` marker.

	`held` is the selected row while the right pane owns the focus: it keeps
	the selection but shows `>>` instead of `>` (#118). `hovered` shades the
	background of the row under the pointer without touching the marker (#117).
	"""
	marker = ">>" if held else ">" + " " if focused else "  "
	text = tui.truncate(marker + text, width)
	background = ("bg-inside-active" if focused
				  else "bg-stripe" if hovered else "bg-inside")
	return tui.fill(text, width,
					fg="fg-accent" if focused else "fg",
					bg=background, cap=cap)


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
		# A plain read-only list (#120): no checkboxes, no editable widgets.
		for arg in arguments:
			spec = _arg_spec(arg)
			rows.append(_ink(tui.truncate("  " + spec["name"], width - 6),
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


def _move(state, delta):
	count = len(state["items"])
	state["focus"] = (state["focus"] + delta) % count
	state["args"] = None
	# A moved focus scrolls its frame back into view.
	state["scroll_follow"] = {}


def _page(state, step):
	"""Move the focus by one visible page, clamped at the list ends.

	PGUP/PGDN use the focused section's interior height (recorded by the
	painter as `left_page`) and, unlike the wrapping arrows, stop at the first
	and last item. A page move resumes the scroll chase just like an arrow.
	"""
	count = len(state["items"])
	if not count:
		return
	page = max(1, int(state.get("left_page") or 10))
	state["focus"] = max(0, min(count - 1, state["focus"] + step * page))
	state["args"] = None
	state["scroll_follow"] = {}


def _move_history(state, step):
	"""Move the right pane's history selection by `step` rows."""
	if not state["history"]:
		return
	state["history_focus"] = (state["history_focus"] + step) % len(
		state["history"])
	state["history_follow"] = True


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


def _history_key(state, key):
	entries = state["history"]
	if key in ("up", "down") and entries:
		# Keyboard movement resumes the chase the wheel stopped, so the
		# selection never stays off-window after a scroll (#132).
		_move_history(state, 1 if key == "down" else -1)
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
	if key in ("home", "end"):
		if pane == "left":
			state["focus"] = 0 if key == "home" else len(state["items"]) - 1
			state["scroll_follow"] = {}
		return None
	if key in ("pageup", "pagedown"):
		if pane == "left":
			_page(state, 1 if key == "pagedown" else -1)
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
