# Launcher frame painting
"""
			LAUNCHER PAINT
			==============
The canvas frame: background, masthead (the title band carries the CWD), the
three framed left sections with their scroll windows, the right pane for every
mode, and the cell-by-cell blit that honours styled runs.

Every frame's last row is painted by `tui.bottomline.paint()` from the state
`_bottom_context()` derives, so the contextual help (menu left/right, args,
args editing, options, history, help, running console and its exit line) lives
in one seam. `tui.bottomline`'s docstring is the full key map.

The frame ends in the terminal's bottom-right wrap cell, so `draw()` hides the
hardware cursor again and parks it at home after every paint: a host that
reveals the hidden cursor must never blink it in that corner (#139). The
painted field caret is a canvas cell and is untouched.

A live embedded pane keeps its canvas between frames, so the masthead, the left
column and the bottom line are only rebuilt when one of their inputs changes;
the pane's own frame and the child's rows are the only cells a busy frame
repaints, and the canvas is never re-filled under them (#151/#152).
"""

import os
import re
import time

import tui
import tui.trace

from program.tui_args import _args_rows_body
from program.tui_browse import _browse_rows, _history_rows, _help_rows, _row
from program.tui_options import _options_rows_body
from program.tui_state import _ensure
from program import stream, tui_stream

LEFT_MAX = 28
LEFT_MIN = 20
MIN_WIDTH = 52
MIN_HEIGHT = 14

_ANSI = re.compile("(\x1b\\[[0-9;]*m)")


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


def _section_rows(state, entries, width, cap, pane_active=True):
	"""One section's label rows and the item index each row belongs to."""
	items = state["items"]
	focus = state["focus"]
	hover = state.get("hover")
	body, owners = [], []
	for kind, value in entries:
		if kind == "empty":
			body.append(tui.style("   " + value, fg="fg-muted",
								  bg="bg-inside", cap=cap))
			owners.append(None)
			continue
		selected = value == focus
		body.append(_row(items[value]["label"], max(1, width - 6),
						 focused=selected, held=selected and not pane_active,
						 hovered=value == hover, cap=cap))
		owners.append(value)
	return body, owners


def _left_sections(state, width, cap):
	"""The left column's three framed sections, top to bottom."""
	pane_active = state.get("pane", "left") == "left"
	sections = []
	for title, entries in _entries(state["items"]):
		body, owners = _section_rows(state, entries, width, cap, pane_active)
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
	follow = state.setdefault("scroll_follow", {})
	frames = {}
	state["left_hits"] = {}
	for section, frame_height, y in zip(sections, heights, positions):
		interior = max(0, frame_height - 2)
		offset = scrolls.get(section["title"], 0)
		focused = [row for row, owner in enumerate(section["owners"])
				   if owner is not None and owner == state["focus"]]
		# A wheel notch scrolls the frame under the pointer and stops the
		# viewport from snapping back to the focused row; any later movement
		# of the focus resumes the chase.
		if focused and follow.get(section["title"], True):
			if focused[0] < offset:
				offset = focused[0]
			elif focused[0] >= offset + interior:
				offset = focused[0] - interior + 1
		if focused:
			# The focused list's page step: PgUp/PgDn move by one visible frame.
			state["left_page"] = max(1, interior)
		offset = max(0, min(offset, max(0, len(section["body"]) - interior)))
		scrolls[section["title"]] = offset
		frames[section["title"]] = (y, y + frame_height, interior,
									len(section["body"]))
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
	state["left_frames"] = frames


def _blit(canvas, x, y, text, limit=None):
	"""Paint one styled string cell by cell, honouring its SGR runs.

	A cell carries the whole run it sits in, so the codes since the last reset
	accumulate: a prefix that sets both fg and bg (and an attribute) must reach
	the canvas together. Keeping only the last code lets the terminal's default
	fg/bg show through - the persistent-yellow bug (#128) - because the dropped
	half never reaches the renderer.
	"""
	column, style = int(x), ""
	stop = canvas.width if limit is None else min(canvas.width, x + limit)
	for token in _ANSI.split(str(text)):
		if not token:
			continue
		if _ANSI.fullmatch(token):
			if token == tui.palette.RESET:
				style = ""
			else:
				style += token
			continue
		for char in token:
			if column >= stop:
				return
			canvas.draw_char(column, y, char, style or None)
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


def _bottom_context(state):
	"""The bottom-line context this state names, with the exit status if any."""
	if state.get("mode") == "stream":
		session = (state.get("stream") or {}).get("session")
		if session is not None:
			if session.status == stream.START_FAILED:
				return "stream_failed", None
			if getattr(session, "alive", False):
				return "stream", None
			return "stream_exited", session.status
	if state.get("help"):
		return "help", None
	mode = state.get("mode", "browse")
	if mode == "args":
		panel = state.get("args") or {}
		return ("args_edit" if panel.get("editing") else "args"), None
	if mode in ("options", "history"):
		return mode, None
	return ("right" if state.get("pane") == "right" else "left"), None


def draw(screen, state, cap):
	"""Paint one frame on `screen`; the grid is sized from the real terminal.

	The whole frame is one palette frame: every `style`/`prefix` call inside it
	reuses one theme selection/document read instead of stat-ing the theme and
	config files per colour (#150).
	"""
	with tui.palette.frame():
		_draw_frame(screen, state, cap)


def _draw_frame(screen, state, cap):
	started = time.monotonic()
	width = max(1, screen.size()[0])
	height = max(1, screen.size()[1])
	if width < MIN_WIDTH or height < MIN_HEIGHT:
		screen.write(tui.status(
			"warn", "Terminal too small; resize to at least {}x{} or press "
			"ESC.".format(MIN_WIDTH, MIN_HEIGHT), cap=cap) + "\n")
		screen.flush()
		tui.trace.log("draw", ms=round((time.monotonic() - started) * 1000, 2),
					  too_small=1)
		return
	_ensure(state)
	streaming = state.get("mode") == "stream"
	canvas = state.get("canvas")
	reused = (streaming and canvas is not None and canvas.width == width
			  and canvas.height == height and canvas.stream is screen)
	if not reused:
		# Only a live pane reuses its grid, so its per-frame diff can be cells
		# that changed; every other draw repaints from scratch as before.
		canvas = tui.Canvas(width, height, stream=screen)
		state["canvas"] = canvas if streaming else None
		# A reused live canvas keeps the frame it already holds: re-filling it
		# would blank the pane chrome (painted once per geometry) and every
		# child row the dirty-row blit does not happen to repaint (#151).
		_background(canvas, cap)

	info = state.get("stream") or {}
	session = info.get("session")
	# While a child streams, the masthead, the left column and the shortcut
	# line cannot change: the live pane consumes every key and the launcher
	# drops every mouse event outside the grid. They are rebuilt only when one
	# of these inputs moves, so a live frame pays for the pane alone (#152).
	chrome_key = ((canvas, width, height, cap.level, cap.plain, cap.unicode,
				   state.get("mode"), state.get("pane"), state.get("focus"),
				   state.get("hover"), state.get("help"), os.getcwd(),
				   None if session is None else session.status)
				  if streaming else None)
	stale = chrome_key is None or state.get("chrome_key") != chrome_key
	if chrome_key is not None:
		state["chrome_key"] = chrome_key
	else:
		state.pop("chrome_key", None)
	if stale:
		header = tui.header(
			"CATRO SCRIPTS  " + os.getcwd(), width=width, cap=cap).splitlines()
		if not cap.plain:
			# The launcher's masthead is the title band alone (#135): the divider
			# row other pages keep is spent on the panels instead.
			header.pop()
		for offset, line in enumerate(header):
			_blit(canvas, 0, offset, line, width)
		body_y = state["body_y"] = len(header)
	else:
		body_y = state["body_y"]
	body_height = max(3, height - body_y - 1)

	left_width = min(LEFT_MAX, max(LEFT_MIN, width // 3))
	right_width = max(10, width - left_width - 1)
	state["left_width"] = left_width
	state["right_width"] = right_width
	state["right_height"] = body_height
	state["cap"] = cap

	if stale:
		_paint_left(canvas, state, left_width, body_y, body_height, cap)
	_paint_right(canvas, state, left_width + 1, body_y, right_width,
				 body_height, cap)
	if stale:
		context, status = _bottom_context(state)
		tui.bottomline.paint(canvas, context, width, cap, status=status)
	canvas.render(full=not streaming)
	tui.trace.log("draw", ms=round((time.monotonic() - started) * 1000, 2),
				  canvas="reuse" if reused else "new")
	# A frame's last cell is the terminal's bottom-right wrap cell, so the
	# hardware cursor parks exactly in the corner between frames (#139). A
	# host that reveals the hidden cursor would blink it there; hide it again
	# and park it at home, where no pane content lives.
	screen.write(tui.screen.CURSOR_HIDE + tui.screen.HOME)
	screen.flush()


def _paint_right(canvas, state, x, y, width, height, cap):
	"""The right pane: detail, history, help, options or the args screen."""
	state["right_hits"] = {}
	state["right_widgets"] = []
	item = state["items"][state["focus"]]
	active = state.get("pane", "left") == "right"
	if state.get("mode") == "stream" and state.get("stream"):
		tui_stream.paint(canvas, state, x, y, width, height, cap, _blit)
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
		interior = max(0, height - 2)
		scroll = state.get("history_scroll", 0)
		focus = state.get("history_focus", 0)
		# The wheel scrolls the pane; moving the selection resumes the chase.
		if state.get("history_follow", True):
			if focus < scroll:
				scroll = focus
			elif focus >= scroll + interior:
				scroll = focus - interior + 1
		scroll = max(0, min(scroll, max(0, len(rows) - interior)))
		state["history_scroll"] = scroll
		window = rows[scroll:scroll + interior]
		panel = tui.panel("HISTORY", window, width=width, cap=cap,
						  active=active).splitlines()
		for offset, line in enumerate(panel[:height]):
			_blit(canvas, x, y + offset, line, width)
		for index, offset in enumerate(range(1, len(window) + 1)):
			if scroll + index < len(state["history"]):
				state["right_hits"][y + offset] = scroll + index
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
