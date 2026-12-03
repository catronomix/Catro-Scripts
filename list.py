# List all catro-scripts (entrypoint)
"""
			CATRO-SCRIPTS LISTER ENTRYPOINT
			===============================
Thin root entrypoint for the inline list view. The page itself lives in
`program/views_list.py`; this file keeps `python list.py` and the project's
verify command working.

Usage:
	python list.py
"""
import os
import sys

from program.views_list import main

if __name__ == "__main__":
	try:
		status = main()
		sys.stdout.flush()
	except BrokenPipeError:
		os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
		sys.exit(0)
	sys.exit(status)
