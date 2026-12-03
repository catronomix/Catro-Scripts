# List all catro-scripts
"""
			CATRO-SCRIPTS LISTER
			====================
This utility scans `scripts/` for one package per command and displays them in
the house table: a box with padded columns on a terminal (coloured according to
the colour level), one TAB-separated record per line when the output is piped.

It is the shaded, inline view behind `-i` / `--interactive` and the page behind
`catro-scripts list`.

Features:
	- Automatically extracts descriptions from each package's `__main__.py`.
	- Human-readable file sizes.
	- Full box-drawing border and fixed 4/25/10/50 column widths.
	- Plain TAB-separated output when stdout is not a terminal.

Usage:
	python list.py
	python -m program -i
"""

import sys

import tui

import utils.scan as scan

# Fixed column widths. They are handed to the renderer verbatim so it never
# re-measures or fits the terminal.
COLUMN_WIDTHS = [4, 25, 10, 50]


def render_list(cap=None, shade=False, records=None):
	"""Paint the inline list; `shade` selects the `-i` interactive variant."""
	cap = cap or tui.detect()

	print()
	print(tui.header("--- SCRIPT DIRECTORY SCAN ---",
					 "Location: " + scan.SCRIPTS_DIR, cap=cap))
	print()

	try:
		records = scan.script_records() if records is None else records
		if not records:
			print(tui.status("warn",
							 "No other Python scripts found in this directory.",
							 cap=cap))
			return 0

		rows = []
		for i, record in enumerate(records, 1):
			rows.append((i, record["name"], record["size"],
						 record["description"]))

		tui.print_table(["ID", "Script Name", "Size", "Description"], rows,
						widths=COLUMN_WIDTHS, truncate=False, cap=cap)
		print(tui.style("Total scripts found:", fg="fg", bold=True, cap=cap),
			  tui.style(len(records), fg="fg", cap=cap))
		print()
		return 0

	except UnicodeEncodeError:
		# Do not swallow this one: printing it and exiting 0 would make a
		# UTF-8 problem look like a successful, empty scan.
		raise
	except BrokenPipeError:
		# The reader went away (e.g. `| head`); not a scan failure.
		raise
	except Exception as e:
		print(tui.status("error", "Error scanning directory: {}".format(e),
						 cap=cap))
		return 1


def main(argv=None):
	tui.init_ansi()
	cap = tui.detect()
	args = list(sys.argv[1:] if argv is None else argv)
	shade = any(arg in ("-i", "--interactive") for arg in args)
	return render_list(cap=cap, shade=shade)


if __name__ == "__main__":
	try:
		status = main()
		sys.stdout.flush()
	except BrokenPipeError:
		# Downstream reader closed the pipe; exit quietly and point stdout at
		# devnull so the interpreter's shutdown flush cannot raise again.
		import os
		os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
		sys.exit(0)
	sys.exit(status)
