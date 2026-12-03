# Bundled binary lookup (ffmpeg, ffprobe, ...)
"""Prefer a binary shipped in `utils/` over one found on PATH."""

import os
import platform
import re
import subprocess

from .paths import REPO_ROOT


def get_bin_path(name):
	"""Return the bundled binary path, or the bare name for PATH lookup."""
	candidate = os.path.join(REPO_ROOT, "utils", name)
	if platform.system().lower() == "windows" and not candidate.lower().endswith(".exe"):
		candidate += ".exe"
	if os.path.exists(candidate) and os.access(candidate, os.X_OK):
		return candidate
	return name


def filter_option(binary, filter_name, option):
	"""True when `<binary> -h filter=<filter_name>` lists `option`.

	FFmpeg drops and renames filter options across releases (e.g. `fade` lost
	`curve` in 9.x while `afade` kept it), so the build in front of us is asked
	directly instead of guessing from its version number.
	"""
	try:
		result = subprocess.run([binary, "-h", "filter=" + filter_name],
								capture_output=True, text=True)
	except OSError:
		return False
	return re.search(r"^\s+" + re.escape(option) + r"\s+<", result.stdout or "",
					 re.MULTILINE) is not None
