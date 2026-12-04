# Launcher state, history and editor helpers
"""
			LAUNCHER STATE
			==============
Config-backed launcher state: the `[tui]` defaults, the `config.ini [tui]
history` list, the editor lookup and the per-frame `_ensure()` defaults.

Returning `None` means "leave with status 0"; a `("run", kind, id, argv)` tuple
is the selection the launcher hands to `program.dispatch`.
"""

import os
import shlex
import shutil
import subprocess
import sys

import tui
from tui import config

HISTORY_LIMIT = 10
HISTORY_KEY = "|"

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
	state.setdefault("scroll_follow", {})
	state.setdefault("left_frames", {})
	state.setdefault("left_hits", {})
	state.setdefault("history_scroll", 0)
	state.setdefault("history_follow", True)
	state.setdefault("right_hits", {})
	state.setdefault("right_widgets", [])
	state.setdefault("stream", None)
	state.setdefault("canvas", None)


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
