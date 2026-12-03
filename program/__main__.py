# catro-scripts launcher
"""
			CATRO-SCRIPTS LAUNCHER
			======================
Entrypoint behind a bare `catro-scripts`. On a terminal it opens the
fullscreen launcher; `-i` / `--interactive` shows the shaded inline list
instead. Without a terminal (pipe, cron, IDE) it falls back to the plain list
so a cron job never blocks on a raw-mode read.

Usage:
	catro-scripts
	catro-scripts -i
"""

import sys

import tui

from program import dispatch, views_list, views_tui
import utils.scan as scan
from scripts.action import __main__ as action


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

	while True:
		actions = action.load_actions(cap)
		choice = views_tui.fullscreen(records, actions, cap)
		if choice is None:
			return 0
		if choice[0] == "edit":
			views_tui.edit_file(choice[1])
			cap = tui.detect()
			continue
		_, kind, name, extra = choice
		if kind == "action":
			return dispatch.run("action", ["run", name, *extra])
		return dispatch.run(name, extra)


if __name__ == "__main__":
	sys.exit(main())
