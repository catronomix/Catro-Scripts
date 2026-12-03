# Regression tests for the shared binary probes in utils/bins.py
"""
			BINARY PROBES
			=============
`utils/bins.filter_option` decides whether an ffmpeg build knows a filter
option by reading the free-text output of `ffmpeg -h filter=<name>`. The cases
below drive a stand-in binary that prints a fixed help page, so the parser is
tested without needing a real ffmpeg on the host.

Run with:
	python -m unittest tests.test_bins -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from utils import bins  # noqa: E402  (import after sys.path setup)

# A trimmed copy of `ffmpeg -h filter=fade`: real indentation, an option whose
# name is a prefix of another, and prose that repeats an option name.
HELP = """Filter fade
  Fade in/out input video.
    slice threading supported
fade AVOptions:
   type              <int>        ..FV....... set the fade direction (from 0 to 1) (default in)
   curve             <int>        ..F.A....T. set fade curve type (from -1 to 22) (default tri)
   curve_len         <int>        ..FV....... a longer name that starts with curve
   duration          <duration>   ..FV....... Duration of the effect in seconds (default 0)
This filter has support for timeline through the 'enable' option.
"""


class FilterOptionTest(unittest.TestCase):
	"""`filter_option` reads the help page, nothing else."""

	def setUp(self):
		self.tmp = tempfile.TemporaryDirectory()
		self.addCleanup(self.tmp.cleanup)
		self.root = Path(self.tmp.name)

	def stand_in(self, text=HELP):
		"""A binary whose `-h filter=<name>` prints `text`."""
		script = self.root / "help.txt"
		script.write_text(text, encoding="utf-8")
		if os.name == "nt":
			path = self.root / "ffmpeg.bat"
			path.write_text('@echo off\r\ntype "{}"\r\n'.format(script),
							encoding="utf-8")
		else:
			path = self.root / "ffmpeg.sh"
			path.write_text('#!/bin/sh\ncat "{}"\n'.format(script),
							encoding="utf-8")
			path.chmod(0o755)
		return str(path)

	def test_a_listed_option_is_found(self):
		binary = self.stand_in()
		self.assertTrue(bins.filter_option(binary, "fade", "curve"))
		self.assertTrue(bins.filter_option(binary, "fade", "duration"))

	def test_an_absent_option_is_false(self):
		binary = self.stand_in()
		self.assertFalse(bins.filter_option(binary, "fade", "alpha"))
		self.assertFalse(bins.filter_option(binary, "fade", "start_time"))

	def test_an_option_name_inside_prose_does_not_count(self):
		binary = self.stand_in()
		self.assertFalse(bins.filter_option(binary, "fade", "timeline"))

	def test_a_prefix_of_a_real_option_is_not_a_match(self):
		binary = self.stand_in()
		self.assertFalse(bins.filter_option(binary, "fade", "cur"))
		self.assertFalse(bins.filter_option(binary, "fade", "curve_l"))

	def test_a_missing_binary_is_false(self):
		self.assertFalse(bins.filter_option(str(self.root / "gone"),
											"fade", "curve"))

	def test_an_empty_help_page_is_false(self):
		binary = self.stand_in(text="")
		self.assertFalse(bins.filter_option(binary, "fade", "curve"))


if __name__ == "__main__":
	unittest.main()
