# Help
"""Delegate the `help` command to the shared help view."""

import os
import sys

from program.views_help import main

if __name__ == "__main__":
	try:
		main()
		sys.stdout.flush()
	except BrokenPipeError:
		os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
		sys.exit(0)
