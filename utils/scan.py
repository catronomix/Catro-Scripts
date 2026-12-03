# Script discovery and record building
"""One source of truth for the commands under `scripts/<name>/`."""

import os

from .paths import REPO_ROOT

SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
DESCRIPTION_WIDTH = 47


def format_bytes(size):
	"""Convert bytes to a human-readable format."""
	for unit in ['B', 'KB', 'MB']:
		if size < 1024.0:
			return f"{size:3.1f} {unit}"
		size /= 1024.0
	return f"{size:3.1f} GB"


def get_description(filepath):
	"""Extract the first non-empty line from a script as its description."""
	try:
		with open(filepath, 'r', encoding='utf-8') as f:
			for line in f:
				line = line.strip()
				if line:
					clean = line.lstrip('"/#\'').strip()
					return (clean[:DESCRIPTION_WIDTH] + '..') if len(clean) > 50 else clean
	except Exception:
		pass
	return "No description found"


def script_path(name):
	"""Path to `scripts/<name>/__main__.py`, or None when it does not exist."""
	path = os.path.join(SCRIPTS_DIR, name, "__main__.py")
	return path if os.path.isfile(path) else None


def find_script(name):
	"""Resolve a command id to its file, matching case-insensitively.

	Returns `(name, path)`, or None. An ambiguous case match is reported by the
	caller; `matches` lists every candidate it found.
	"""
	direct = script_path(name)
	if direct:
		return name, direct
	return None


def case_matches(name):
	"""Every script id whose lower-case spelling equals `name`."""
	want = name.lower()
	hits = []
	if not os.path.isdir(SCRIPTS_DIR):
		return hits
	for entry in sorted(os.listdir(SCRIPTS_DIR)):
		if entry.lower() == want and os.path.isfile(
				os.path.join(SCRIPTS_DIR, entry, "__main__.py")):
			hits.append(entry)
	return hits


def script_records(exclude=("list",)):
	"""One record per script package, sorted by id."""
	records = []
	if not os.path.isdir(SCRIPTS_DIR):
		return records
	for entry in sorted(os.listdir(SCRIPTS_DIR)):
		if entry in exclude:
			continue
		path = os.path.join(SCRIPTS_DIR, entry, "__main__.py")
		if not os.path.isfile(path):
			continue
		records.append({
			"id": entry,
			"name": entry,
			"size": format_bytes(os.path.getsize(path)),
			"description": get_description(path),
		})
	return records
