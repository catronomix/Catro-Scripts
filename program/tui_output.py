# Launcher captured-output pane
"""
			LAUNCHER OUTPUT
			===============
The embedded run and the right-pane viewer for its captured output: the full
stdout+stderr text parsed into sanitized lines, the tail-following/scrolled
viewport and the scroll keys (#111).
"""

import sys

import tui

from program import dispatch
from program.tui_browse import _ink
from program.tui_state import _flag, remember
from tui import config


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
