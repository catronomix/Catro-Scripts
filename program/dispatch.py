# Route a command id to its script package
"""Name resolution and child-process execution for one script."""

import os
import subprocess
import sys

import utils.scan as scan
from utils.paths import REPO_ROOT


def entry_for(name):
	"""Return `(id, path)` for a command id, or None when it is unknown."""
	if name == ".":
		name = "action"
	return scan.find_script(name)


def _child_env():
	env = dict(os.environ)
	root = REPO_ROOT
	existing = env.get("PYTHONPATH")
	env["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
	return env


def command(name, args=None):
	"""The child argv for a command id, or None when it is unknown."""
	args = [] if args is None else list(args)
	if name == ".":
		name, args = "action", ["run"] + args
	found = entry_for(name)
	if found is None:
		return None
	_, path = found
	return [sys.executable, path, *args]


def run(name, args=None):
	"""Run `scripts/<name>` with `args`, returning its exit code."""
	argv = command(name, args)
	if argv is None:
		print('Error: Script "{}" not found in {}'.format(name, scan.SCRIPTS_DIR),
			  file=sys.stderr)
		return 1
	return subprocess.call(argv, env=_child_env())

