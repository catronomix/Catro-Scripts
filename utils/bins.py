# Bundled binary lookup (ffmpeg, ffprobe, ...)
"""Prefer a binary shipped in `utils/` over one found on PATH."""

import os
import platform

from .paths import REPO_ROOT


def get_bin_path(name):
	"""Return the bundled binary path, or the bare name for PATH lookup."""
	candidate = os.path.join(REPO_ROOT, "utils", name)
	if platform.system().lower() == "windows" and not candidate.lower().endswith(".exe"):
		candidate += ".exe"
	if os.path.exists(candidate) and os.access(candidate, os.X_OK):
		return candidate
	return name
