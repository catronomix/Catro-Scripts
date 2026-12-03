# Video tools: failing runs stop where the input check lives
"""
			VIDEO FAILURE PATHS
			===================
The video scripts exit before any encode when their input is missing, so a
missing file never reaches FFmpeg. The exit code alone cannot prove that:
`videoframes` exits at its optional-dependency guard when decord/pillow is
absent, long before it looks at the input. Pinning the own-check marker
(`File '<name>' not found.`) proves `extract_frames` ran, and the case skips on
a host without the dependencies, where the guard is the only path.

Run with:
	python -m unittest tests.test_video_failures -v
"""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import clean_env  # noqa: E402  (test helper, not production)


def script_path(name):
	"""Resolve a script id to its package `__main__.py` in the new layout."""
	return REPO / "scripts" / Path(name).stem / "__main__.py"


def installed(name):
	"""True when the child interpreter (`sys.executable`) can import it."""
	return importlib.util.find_spec(name) is not None


def run_script(name, args):
	env = clean_env()
	env["PYTHONPATH"] = str(REPO)
	return subprocess.run(
		[sys.executable, "-B", str(script_path(name)), *args],
		cwd=str(REPO),
		env=env,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		timeout=120,
	)


class VideoFramesFailureMarkerTest(unittest.TestCase):
	"""videoframes reports the missing input from its own frame extractor."""

	def test_missing_input_reports_the_extract_frames_marker(self):
		if not (installed("decord") and installed("PIL")):
			self.skipTest("decord/pillow not installed: videoframes exits at "
						  "the dependency guard, not extract_frames")
		proc = run_script("videoframes.py", ["missing-video.mp4", "first"])
		both = (proc.stdout + proc.stderr).decode("utf-8", "replace")
		self.assertIn(
			"File 'missing-video.mp4' not found.", both,
			"videoframes did not reach extract_frames:\n" + both)


if __name__ == "__main__":
	unittest.main()
