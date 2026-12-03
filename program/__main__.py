# catro-scripts launcher
"""
			CATRO-SCRIPTS LAUNCHER
			======================
Entrypoint behind a bare `catro-scripts`. On a terminal it opens the
fullscreen list; `-i` / `--interactive` shows the shaded inline list instead.
Without a terminal (pipe, cron, IDE) it falls back to the plain list so a
cron job never blocks on a raw-mode read.

Usage:
	catro-scripts
	catro-scripts -i
"""

import shutil
import sys

import tui

from program import dispatch, views_list
import utils.scan as scan


def _window(records, selected):
	"""Visible rows and their start index for the current terminal."""
	height = max(3, shutil.get_terminal_size((80, 24)).lines - 8)
	height = min(height, len(records)) if records else 1
	if len(records) <= height:
		return 0, height
	offset = max(0, min(selected - height + 1, len(records) - height))
	return offset, height


def draw_fullscreen(stream, records, selected, cap):
	"""Paint one fullscreen frame through the shared menu/panel chrome."""
	offset, height = _window(records, selected)
	labels = [record["name"] for record in records[offset:offset + height]]
	stream.write(tui.screen.CLEAR_HOME)

	ground = tui.prefix(fg="fg", bg="bg-inside", cap=cap)
	rows = [line + ground
			for line in tui.menu(labels, selected - offset, cap=cap).splitlines()]
	stream.write(tui.panel("CATRO SCRIPTS", rows, cap=cap) + "\n")
	stream.write("Use UP/DOWN to move, ENTER to run, ESC to quit.\n")
	stream.flush()


def fullscreen(records, cap):
	"""Select one script in the alternate screen; None means quit."""
	if not records:
		return None
	selected = 0
	with tui.Screen() as screen, tui.keys.raw_mode():
		while True:
			draw_fullscreen(screen, records, selected, cap)
			offset, height = _window(records, selected)
			key = tui.keys.read_key()
			if key in ("esc", "ctrl-c"):
				return None
			if key == "up":
				selected = (selected - 1) % len(records)
			elif key == "down":
				selected = (selected + 1) % len(records)
			elif key == "home":
				selected = 0
			elif key == "end":
				selected = len(records) - 1
			elif key == "enter":
				return records[selected]
			elif isinstance(key, str) and len(key) == 1 and key.isdigit():
				choice = int(key) - 1
				if 0 <= choice < height:
					selected = offset + choice


def main(argv=None):
	args = list(sys.argv[1:] if argv is None else argv)
	shade = False
	if args and args[0] in ("-i", "--interactive"):
		shade = True
		args = args[1:]

	tui.init_ansi()
	cap = tui.detect()

	if args:
		return dispatch.run(args[0], args[1:])

	records = scan.script_records(exclude=())
	if shade or cap.plain or not cap.isatty:
		return views_list.render_list(cap=cap, shade=shade, records=records)

	chosen = fullscreen(records, cap)
	if chosen is None:
		return 0
	return dispatch.run(chosen["id"], [])


if __name__ == "__main__":
	sys.exit(main())
