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


def _command(name, args):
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
	command = _command(name, args)
	if command is None:
		print('Error: Script "{}" not found in {}'.format(name, scan.SCRIPTS_DIR),
			  file=sys.stderr)
		return 1
	return subprocess.call(command, env=_child_env())


def capture(name, args=None):
	"""Run a command with stdout and stderr merged, returning `(code, text)`."""
	command = _command(name, args)
	if command is None:
		return 1, 'Error: Script "{}" not found in {}\n'.format(
			name, scan.SCRIPTS_DIR)
	done = subprocess.run(command, env=_child_env(),
						  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
	return done.returncode, done.stdout.decode("utf-8", "replace")

