# List all catro-scripts
"""Delegate the `list` command to the shared inline list view."""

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
