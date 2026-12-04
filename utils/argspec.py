# argparse metadata introspection for the launcher
"""
			ARGUMENT SPECS
			==============
Reads a script's arguments for the launcher's args screen.

An introspectable script exposes `build_parser() -> argparse.ArgumentParser`.
That parser is imported in an isolated subprocess (captured output, 5s timeout,
never `main()`) and serialised to the versioned JSON spec below. Results are
cached by `(realpath, mtime_ns, size)`, in memory and in a file beside
`config.ini`, so a selection stays fast after the first resolution.

Any failure - timeout, non-zero exit, missing attribute, bad JSON - falls back
to the AST reader kept from #80: the script's source is parsed (never imported)
and literal `add_argument` calls become specs. Only literal calls are honoured;
a dynamic `add_argument(*names, **options)` is skipped rather than guessed at.
Scripts that parse argv by hand stay on the launcher's manual usage box.

Spec JSON (spec_version 1):
	{spec_version: 1, script, options: [{flags, takes_value, multiple,
	 default, hint, help, required}], positionals: [...], subparsers: {dest,
	 commands: {name: spec}} | None}
Options carry the whole flag list; the launcher emits `flags[0]`. `takes_value`
false means a check row; a valued option gets a hinted field. `multiple` folds
`nargs` `*`/`+` and append actions. `hint` is the metavar or the dest. Defaults
are reported but never auto-emitted; the launcher greys them in the empty field.
`required` is argparse's own `required` for options and "cannot be omitted"
(nargs other than `?`/`*`) for positionals; the AST fallback never guesses, so
it reports false there.

Each launcher row is a dict:
	name		display label, e.g. `-d/--dirs` or `outdir`
	flag		the token the argv uses, e.g. `-d`; empty for positional
	dest		argparse destination
	boolean		True for store_true/store_false/count (no value field)
	hint		metavar/dest for a value field, "" for boolean
	multi		True when the argument accepts several values
	default		the parser default, shown greyed and never emitted
	required		True when the run must supply a value (positionals too)
"""

import argparse
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

from .paths import REPO_ROOT

BOOLEAN_ACTIONS = ("store_true", "store_false", "count")
SPEC_VERSION = 1
TIMEOUT = 5
CACHE_FILE = "argspec-cache.json"
# Bumped when the serialiser changes, so an old cached spec is re-read.
CACHE_VERSION = 2

_MEMORY = {}
_DISK = None
_CHILD = """
import importlib, json, sys
from utils.argspec import serialize
module = importlib.import_module(sys.argv[1])
parser = module.build_parser()
print(json.dumps(serialize(parser, script=sys.argv[2])))
"""


# --- runtime spec -----------------------------------------------------------

def _plain(value):
	"""A JSON-safe default: scalars as-is, containers when encodable, else str."""
	if value is None or isinstance(value, (str, int, float, bool)):
		return value
	try:
		json.dumps(value)
	except (TypeError, ValueError):
		return str(value)
	return value


def _hint(action):
	"""Placeholder text for a value field: the metavar, then the dest."""
	metavar = action.metavar
	if isinstance(metavar, (list, tuple)):
		metavar = next((item for item in metavar if isinstance(item, str)), None)
	hint = metavar if isinstance(metavar, str) and metavar else action.dest
	return hint + ("..." if _multiple(action) else "")


def _multiple(action):
	"""True when the argument may collect several values."""
	nargs = action.nargs
	return (isinstance(nargs, int) and nargs > 0
			or nargs in ("*", "+")
			or isinstance(action, argparse._AppendAction))


def _required_positional(action):
	"""True when the positional cannot be omitted (`?`/`*` accept none)."""
	return action.nargs not in ("?", "*")


def _option(action):
	"""One optional argument as a contract option dict."""
	return {
		"flags": list(action.option_strings),
		"takes_value": action.nargs != 0,
		"multiple": _multiple(action),
		"default": _plain(action.default),
		"hint": _hint(action),
		"help": action.help if isinstance(action.help, str) else "",
		"required": bool(getattr(action, "required", False)),
	}


def _positional(action):
	"""One positional argument as a contract positional dict."""
	return {
		"dest": action.dest,
		"takes_value": True,
		"multiple": _multiple(action),
		"default": _plain(action.default),
		"hint": _hint(action),
		"help": action.help if isinstance(action.help, str) else "",
		"required": _required_positional(action),
	}


def _dropped(action):
	"""Help/version actions and SUPPRESS entries never reach the launcher."""
	return (isinstance(action, (argparse._HelpAction, argparse._VersionAction))
			or action.help == argparse.SUPPRESS
			or action.default == argparse.SUPPRESS)


def serialize(parser, script=None):
	"""The versioned JSON contract for one parser, subparsers included."""
	options, positionals, subparsers = [], [], None
	for action in parser._actions:
		if isinstance(action, argparse._SubParsersAction):
			subparsers = {
				"dest": action.dest,
				"commands": {name: serialize(sub, script=name)
							 for name, sub in action.choices.items()},
			}
		elif _dropped(action):
			continue
		elif action.option_strings:
			options.append(_option(action))
		else:
			positionals.append(_positional(action))
	return {
		"spec_version": SPEC_VERSION,
		"script": script or parser.prog,
		"options": options,
		"positionals": positionals,
		"subparsers": subparsers,
	}


def _valid(spec):
	"""Minimal shape check; anything else counts as a failed resolution."""
	return (isinstance(spec, dict) and spec.get("spec_version") == SPEC_VERSION
			and isinstance(spec.get("options"), list)
			and isinstance(spec.get("positionals"), list))


def _module_name(path):
	"""Dotted module for a script path inside the checkout, or None."""
	try:
		relative = Path(path).resolve().relative_to(Path(REPO_ROOT).resolve())
	except (OSError, ValueError):
		return None
	if not relative.parts or relative.suffix != ".py":
		return None
	return ".".join(relative.with_suffix("").parts)


def has_build_parser(path):
	"""True when the source visibly declares the introspection convention."""
	try:
		source = Path(path).read_text(encoding="utf-8")
	except (OSError, UnicodeDecodeError):
		return False
	return "def build_parser" in source


def _run(path):
	"""Import `build_parser` in a child interpreter; None on any failure."""
	module = _module_name(path)
	if not module:
		return None
	env = dict(os.environ)
	root = REPO_ROOT
	existing = env.get("PYTHONPATH")
	env["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
	env.pop("PYTHONSTARTUP", None)
	try:
		proc = subprocess.run(
			[sys.executable, "-c", _CHILD, module, Path(path).parent.name],
			cwd=root, env=env, capture_output=True, text=True, timeout=TIMEOUT,
			shell=False)
	except (OSError, subprocess.SubprocessError):
		return None
	if proc.returncode != 0:
		return None
	try:
		spec = json.loads(proc.stdout.strip().splitlines()[-1])
	except (IndexError, ValueError):
		return None
	return spec if _valid(spec) else None


def _cache_path():
	"""(Path, config.ini) beside the project config."""
	from tui import config
	return config.path().parent / CACHE_FILE


def _disk():
	"""The cache file as a dict; unreadable or malformed means empty."""
	global _DISK
	if _DISK is None:
		try:
			_DISK = json.loads(_cache_path().read_text(encoding="utf-8"))
		except (OSError, ValueError, UnicodeDecodeError):
			_DISK = {}
		if not isinstance(_DISK, dict):
			_DISK = {}
	return _DISK


def _save(path, info, spec):
	"""Record one resolved spec in memory and beside config.ini."""
	_disk()[path] = {"mtime_ns": info.st_mtime_ns, "size": info.st_size,
					 "format": CACHE_VERSION, "spec": spec}
	try:
		_cache_path().write_text(json.dumps(_DISK, indent=1), encoding="utf-8")
	except OSError:
		pass


def runtime_spec(path):
	"""The contract spec for `path`, or None when its parser cannot be read."""
	if not path or not has_build_parser(path):
		return None
	try:
		real = os.path.realpath(path)
		info = os.stat(real)
	except OSError:
		return None
	key = (real, info.st_mtime_ns, info.st_size)
	if key in _MEMORY:
		return _MEMORY[key]
	cached = _disk().get(real)
	if (isinstance(cached, dict)
			and cached.get("format") == CACHE_VERSION
			and cached.get("mtime_ns") == info.st_mtime_ns
			and cached.get("size") == info.st_size
			and _valid(cached.get("spec"))):
		_MEMORY[key] = cached["spec"]
		return cached["spec"]
	spec = _run(real)
	if spec is not None:
		_MEMORY[key] = spec
		_save(real, info, spec)
	return spec


def rows_from_spec(spec):
	"""Launcher rows for a contract spec, options first then positionals."""
	rows = []
	for option in spec.get("options") or []:
		flags = option.get("flags") or []
		# argparse's default dest is the first long flag, else the short one.
		long = next((flag for flag in flags if flag.startswith("--")),
					flags[0] if flags else "")
		dest = long.lstrip("-").replace("-", "_")
		rows.append({
			"name": "/".join(flags) or dest,
			"flag": flags[0] if flags else "",
			"dest": dest,
			"boolean": not option.get("takes_value", True),
			"hint": option.get("hint", ""),
			"multi": bool(option.get("multiple")),
			"default": option.get("default"),
			"required": bool(option.get("required")),
		})
	for positional in spec.get("positionals") or []:
		dest = positional.get("dest", "")
		rows.append({
			"name": dest, "flag": "", "dest": dest, "boolean": False,
			"hint": positional.get("hint", "") or dest,
			"multi": bool(positional.get("multiple")),
			"default": positional.get("default"),
			"required": bool(positional.get("required")),
		})
	return rows


# --- AST fallback -----------------------------------------------------------

def _literal(node):
	"""The literal value of an AST node, or None when it is computed."""
	try:
		return ast.literal_eval(node)
	except (ValueError, SyntaxError):
		return None


def _keywords(call):
	"""`add_argument` keyword literals, keyed by name; unreadable ones skipped."""
	found = {}
	for keyword in call.keywords:
		if keyword.arg is None:
			continue
		value = _literal(keyword.value)
		if value is not None or keyword.arg in ("action", "nargs", "metavar"):
			found[keyword.arg] = value
	return found


def _strings(call):
	"""Literal string positional arguments (the flags or the dest)."""
	return [value for value in (_literal(arg) for arg in call.args)
			if isinstance(value, str)]


def _ast_hint(metavar, choices, dest, multi):
	"""Placeholder text for a value field: metavar, then choices, then dest."""
	if isinstance(metavar, (list, tuple)):
		metavar = next((item for item in metavar if isinstance(item, str)), None)
	if not isinstance(metavar, str) or not metavar:
		if isinstance(choices, (list, tuple)) and choices:
			metavar = "|".join(str(choice) for choice in choices)
		else:
			metavar = dest
	return metavar + ("..." if multi else "")


def _spec(call):
	"""One `add_argument` call as a spec dict, or None when it has no literal."""
	names = _strings(call)
	if not names:
		return None
	options = _keywords(call)
	flags = [name for name in names if name.startswith("-")]
	dest = options.get("dest")
	if not isinstance(dest, str):
		dest = (flags[-1] if flags else names[0]).lstrip("-").replace("-", "_")
	nargs = options.get("nargs")
	multi = nargs in ("+", "*") or isinstance(nargs, int)
	action = options.get("action")
	boolean = action in BOOLEAN_ACTIONS
	return {
		"name": "/".join(flags) if flags else dest,
		"flag": flags[0] if flags else "",
		"dest": dest,
		"boolean": boolean,
		"hint": "" if boolean else _ast_hint(
			options.get("metavar"), options.get("choices"), dest, multi),
		"multi": multi,
		"default": None,
		"required": False,
	}


def specs_from_source(source):
	"""Argument specs declared in `source`, in source order; [] when none."""
	specs, seen = [], set()
	for node in ast.walk(ast.parse(source)):
		if not isinstance(node, ast.Call):
			continue
		func = node.func
		if not isinstance(func, ast.Attribute) or func.attr != "add_argument":
			continue
		spec = _spec(node)
		if spec is None or spec["dest"] in seen:
			continue
		seen.add(spec["dest"])
		specs.append(spec)
	return specs


def describe(path):
	"""Rows for the script at `path`: runtime spec first, AST last; [] on failure."""
	if not path:
		return []
	spec = runtime_spec(path)
	if spec is not None:
		return rows_from_spec(spec)
	try:
		source = Path(path).read_text(encoding="utf-8")
	except (OSError, UnicodeDecodeError):
		return []
	try:
		return specs_from_source(source)
	except SyntaxError:
		return []
